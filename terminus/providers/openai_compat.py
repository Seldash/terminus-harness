"""OpenAI-compatible chat provider adapter (core-external, stdlib only).

职责：把端点星内部 provider 接口（``complete(messages, tools) -> dict``）
适配到 OpenAI 兼容的 ``/chat/completions`` 端点（DeepSeek 等）。

凭据纪律（总纲 A3 / G-B1 同源）：
  * API key 只从环境变量读取（``TERMINUS_PROVIDER_API_KEY``，或 provider 对应
    的环境变量如 ``DEEPSEEK_API_KEY``），**不落盘、不进 trace、不进异常信息**；
  * 本模块的 ``__repr__`` 与错误文案都不输出 key；
  * base_url / model 可用 ``TERMINUS_PROVIDER_BASE_URL`` / ``TERMINUS_PROVIDER_MODEL`` 覆盖。

价格：可选 ``TERMINUS_PRICE_IN_PER_M`` / ``TERMINUS_PRICE_OUT_PER_M``（USD / 1M tokens）。
未设时 ``cost_usd`` 为 0.0 且 ``cost_known=False``（不编造价格）。
"""

from __future__ import annotations

import asyncio
import json
import os
import urllib.error
import urllib.request

from ..model_profiles import load_model_profile, load_provider_table

PROVIDER_DEFAULTS = {
    "deepseek": {
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "key_env": "DEEPSEEK_API_KEY",
    },
}

_PROVIDER_FIELDS = ("base_url", "model", "key_env", "timeout_s", "price_in_per_m", "price_out_per_m", "source", "verified_at")


def provider_names() -> list:
    """Known provider names: built-in defaults plus model_windows.json ``providers``."""
    return sorted(set(PROVIDER_DEFAULTS) | set(load_provider_table()))


def provider_spec(name: str) -> dict:
    """Resolve one provider: ``providers[name]`` in the table overlaid on built-in defaults."""
    key = str(name or "").strip().lower()
    defaults = PROVIDER_DEFAULTS.get(key)
    table = load_provider_table()
    entry = table.get(key)
    if entry is None:
        entry = next((v for k, v in table.items() if str(k).strip().lower() == key), None)
    if entry is None and defaults is None:
        raise ProviderConfigError(f"unknown provider {name!r} (known: {provider_names()})")
    entry = {} if entry is None else entry
    if not isinstance(entry, dict):
        raise ProviderConfigError(f"provider {name!r}: table entry must be an object")
    unknown = sorted(set(entry) - set(_PROVIDER_FIELDS))
    if unknown:
        raise ProviderConfigError(f"provider {name!r}: unknown field(s) {unknown}")
    for field in ("base_url", "model", "key_env"):
        val = entry.get(field)
        if val is not None and (not isinstance(val, str) or not val.strip()):
            raise ProviderConfigError(f"provider {name!r}: {field} must be a non-empty string")
    spec = dict(defaults or {})
    spec.update(entry)
    spec["name"] = key
    return spec


class ProviderConfigError(Exception):
    """Missing/invalid provider configuration (never includes the key value)."""


class ProviderError(Exception):
    """Upstream/provider failure (never includes the API key)."""


def _type_of(spec) -> str:
    s = str(spec).strip().lower()
    if s in ("int", "integer"):
        return "integer"
    if s in ("float", "number"):
        return "number"
    if s in ("bool", "boolean"):
        return "boolean"
    if s in ("list", "array"):
        return "array"
    if s in ("dict", "object"):
        return "object"
    return "string"


def tool_to_openai(tool) -> dict:
    """Convert a terminus Tool (name/schema/read_only/risk) to an OpenAI tool entry.

    terminus schema shape: ``{"args": {"path": "str", "content": "str"}}``.
    """
    schema = getattr(tool, "schema", None) or {}
    args = schema.get("args") if isinstance(schema, dict) else {}
    props: dict = {}
    if isinstance(args, dict):
        for key, spec in args.items():
            props[str(key)] = {"type": _type_of(spec)}
    desc = f"risk={getattr(tool, 'risk', '')}; read_only={bool(getattr(tool, 'read_only', False))}"
    params: dict = {"type": "object", "properties": props, "additionalProperties": False}
    if props:
        params["required"] = list(props)
    return {
        "type": "function",
        "function": {
            "name": str(getattr(tool, "name", "tool")),
            "description": desc,
            "parameters": params,
        },
    }


def messages_to_openai(messages, issued_calls, reasoning_history=None, reasoning_field: bool = False) -> list[dict]:
    """Convert internal messages to OpenAI chat messages.

    Internal: system/user/assistant(text) + tool(name, content) — no tool_call_id.
    We pair each tool message with the tool_call the provider itself issued
    (``issued_calls`` kept in order) so OpenAI-compatible endpoints accept it.

    ``reasoning_history`` (optional): one entry per previous assistant reply.
    DeepSeek thinking mode requires the chain-of-thought (``reasoning_content``)
    of all previous turns to be passed back when the request carries ``tools``
    (api-docs.deepseek.com/guides/thinking_mode). Non-thinking replies have an
    empty entry and the field is omitted.
    """
    out: list[dict] = []
    issued = list(issued_calls or [])
    # 445649: when context trimming dropped whole (assistant, tool) pairs from the front, the
    # remaining tool messages must map onto the *most recent* issued calls, not from call_0;
    # otherwise an assistant's tool_calls (name/args) would be paired with a later tool result.
    n_tool = sum(1 for m in (messages or []) if isinstance(m, dict) and m.get("role") == "tool")
    if 0 < n_tool < len(issued):
        issued = issued[-n_tool:]
    reasoning = list(reasoning_history or [])
    call_i = 0
    asst_i = 0
    for idx, m in enumerate(messages or []):
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "")
        content = m.get("content")
        content = "" if content is None else str(content)
        if role == "system":
            out.append({"role": "system", "content": content})
        elif role == "user":
            out.append({"role": "user", "content": content})
        elif role == "assistant":
            rc = reasoning[asst_i] if asst_i < len(reasoning) else ""
            asst_i += 1
            nxt = messages[idx + 1] if idx + 1 < len(messages) else None
            if isinstance(nxt, dict) and nxt.get("role") == "tool":
                if call_i >= len(issued):
                    raise ProviderError("tool message without a matching issued tool_call")
                call = issued[call_i]
                msg = {
                    "role": "assistant",
                    "content": content or "",
                    "tool_calls": [{
                        "id": f"call_{call_i}",
                        "type": "function",
                        "function": {
                            "name": str(call["name"]),
                            "arguments": json.dumps(call.get("args") or {}, ensure_ascii=False),
                        },
                    }],
                }
            else:
                msg = {"role": "assistant", "content": content}
            if rc or reasoning_field:
                msg["reasoning_content"] = rc
            out.append(msg)
        elif role == "tool":
            if call_i >= len(issued):
                raise ProviderError("tool message without a matching issued tool_call")
            entry = {"role": "tool", "content": content, "tool_call_id": f"call_{call_i}"}
            if m.get("name"):
                entry["name"] = str(m.get("name"))
            out.append(entry)
            call_i += 1
        else:
            out.append({"role": "user", "content": content})
    return out


def parse_response(payload: dict) -> tuple[str, "dict | None", dict, str]:
    """Return (content, tool_call|None, usage, finish_reason) from an OpenAI-compatible response."""
    if not isinstance(payload, dict):
        raise ProviderError("provider response is not a JSON object")
    choices = payload.get("choices") or []
    if not choices:
        raise ProviderError("provider response has no choices")
    msg = choices[0].get("message") or {}
    content = msg.get("content") or ""
    tool_call = None
    tcs = msg.get("tool_calls") or []
    if tcs:
        fn = tcs[0].get("function") or {}
        name = fn.get("name")
        raw = fn.get("arguments") or "{}"
        if not isinstance(name, str) or not name.strip():
            raise ProviderError("tool_call without a function name")
        try:
            args = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            raise ProviderError("tool_call arguments are not valid JSON") from None
        if not isinstance(args, dict):
            raise ProviderError("tool_call arguments must be an object")
        tool_call = {"name": name, "args": args}
    u = payload.get("usage") or {}
    usage = {k: int(u.get(k) or 0) for k in ("prompt_tokens", "completion_tokens", "total_tokens")}
    finish_reason = str(choices[0].get("finish_reason") or "")
    return str(content), tool_call, usage, finish_reason


class OpenAICompatProvider:
    """Minimal async client for OpenAI-compatible /chat/completions."""

    def __init__(self, *, base_url: str, model: str, api_key: str, timeout: float = 60.0,
                 price_in_per_m=None, price_out_per_m=None, name: str = "openai-compatible"):
        if not base_url or not str(base_url).strip():
            raise ProviderConfigError("missing base_url (TERMINUS_PROVIDER_BASE_URL)")
        if not model or not str(model).strip():
            raise ProviderConfigError("missing model (TERMINUS_PROVIDER_MODEL)")
        if not api_key:
            raise ProviderConfigError("missing API key env (TERMINUS_PROVIDER_API_KEY)")
        self.base_url = str(base_url).rstrip("/")
        self.model = str(model)
        self._api_key = str(api_key)
        self.timeout = float(timeout)
        self.name = name
        self._price_in = price_in_per_m
        self._price_out = price_out_per_m
        self._issued: list[dict] = []
        self._reasoning_history: list[str] = []
        self.thinking: str | None = None  # "enabled" | "disabled" (per-model profile)
        self.reasoning_effort: str | None = None  # "low" | "high" | "max" (per-model profile)
        # DeepSeek thinking mode requires reasoning_content (even empty) on previous
        # assistant turns whenever `tools` are sent; enabled by default unless disabled.
        self.include_reasoning_field: bool = False
        self.last_usage: dict = {}
        self.usage_total = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        self.calls = 0

    def __repr__(self) -> str:  # never include the key
        return f"OpenAICompatProvider(model={self.model!r}, base_url={self.base_url!r})"

    @property
    def cost_known(self) -> bool:
        return self._price_in is not None or self._price_out is not None

    @property
    def cost_usd(self) -> float:
        if not self.cost_known:
            return 0.0
        pin = float(self._price_in or 0.0) / 1_000_000
        pout = float(self._price_out or 0.0) / 1_000_000
        return round(self.usage_total["prompt_tokens"] * pin + self.usage_total["completion_tokens"] * pout, 6)

    @classmethod
    def from_env(cls, provider: str = "deepseek", env=None):
        """Resolve provider config: env > per-model profile > ``providers[name]`` table > built-ins."""
        env = env or os.environ
        spec = provider_spec(provider)
        key = spec["name"]
        model = env.get("TERMINUS_PROVIDER_MODEL") or spec.get("model")
        if not isinstance(model, str) or not model.strip():
            raise ProviderConfigError(
                f"provider {provider!r}: missing model (providers.{key}.model or TERMINUS_PROVIDER_MODEL)"
            )
        prof = load_model_profile(model)

        prof_base = prof.get("base_url")
        if prof_base is not None and (not isinstance(prof_base, str) or not prof_base.strip()):
            raise ProviderConfigError(f"model profile {model!r}: base_url must be a non-empty string")
        base_url = env.get("TERMINUS_PROVIDER_BASE_URL") or (prof_base or "").strip() or (spec.get("base_url") or "").strip()
        if not base_url:
            raise ProviderConfigError(f"provider {key!r}: missing base_url (providers.{key}.base_url)")

        prof_key_env = prof.get("key_env")
        if isinstance(prof_key_env, str) and prof_key_env.strip():
            key_env = prof_key_env
        elif isinstance(spec.get("key_env"), str) and spec["key_env"].strip():
            key_env = spec["key_env"]
        else:
            key_env = f"TERMINUS_PROVIDER_KEY_{key.upper()}"
        api_key = env.get(key_env) or env.get("TERMINUS_PROVIDER_API_KEY") or ""
        if not api_key:
            raise ProviderConfigError(
                f"missing API key: set TERMINUS_PROVIDER_API_KEY or {key_env} in the environment"
            )

        def _num(name, prof_key=None):
            raw = env.get(name)
            if raw is not None and raw != "":
                try:
                    return float(raw)
                except ValueError:
                    raise ProviderConfigError(f"{name} must be a number") from None
            for label, source in ((f"model profile {model!r}", prof), (f"provider {key!r}", spec)):
                if prof_key and source.get(prof_key) is not None:
                    pv = source.get(prof_key)
                    if isinstance(pv, bool) or not isinstance(pv, (int, float)) or pv < 0:
                        raise ProviderConfigError(f"{label}: {prof_key} must be a non-negative number")
                    return float(pv)
            return None

        prof_timeout = prof.get("timeout_s")
        raw_timeout = env.get("TERMINUS_PROVIDER_TIMEOUT")
        if raw_timeout:
            timeout = float(raw_timeout)
        elif prof_timeout is not None:
            if isinstance(prof_timeout, bool) or not isinstance(prof_timeout, (int, float)) or prof_timeout <= 0:
                raise ProviderConfigError(f"model profile {model!r}: timeout_s must be a positive number")
            timeout = float(prof_timeout)
        elif spec.get("timeout_s") is not None:
            st = spec["timeout_s"]
            if isinstance(st, bool) or not isinstance(st, (int, float)) or st <= 0:
                raise ProviderConfigError(f"provider {key!r}: timeout_s must be a positive number")
            timeout = float(st)
        else:
            timeout = 60.0

        prov = cls(
            base_url=base_url, model=model, api_key=api_key,
            timeout=timeout,
            price_in_per_m=_num("TERMINUS_PRICE_IN_PER_M", "price_in_per_m"),
            price_out_per_m=_num("TERMINUS_PRICE_OUT_PER_M", "price_out_per_m"),
            name=key,
        )
        thinking = env.get("TERMINUS_THINKING") or prof.get("thinking")
        if thinking:
            t = str(thinking).strip().lower()
            if t not in ("enabled", "disabled"):
                raise ProviderConfigError("thinking must be 'enabled' or 'disabled'")
            prov.thinking = t
        effort = env.get("TERMINUS_REASONING_EFFORT") or prof.get("reasoning_effort")
        if effort:
            e = str(effort).strip().lower()
            if e not in ("low", "high", "max"):
                raise ProviderConfigError("reasoning_effort must be 'low', 'high' or 'max'")
            prov.reasoning_effort = e
        if prov.thinking == "disabled":
            prov.include_reasoning_field = False
        elif prov.thinking == "enabled":
            prov.include_reasoning_field = True
        else:
            # DeepSeek models default to thinking mode (api-docs.deepseek.com/guides/thinking_mode)
            prov.include_reasoning_field = key == "deepseek"
        return prov

    def _request(self, payload: dict) -> dict:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.base_url + "/chat/completions",
            data=data,
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", errors="replace")[:300]
            except Exception:  # noqa: BLE001
                pass
            raise ProviderError(f"HTTP {exc.code}: {detail}") from None
        except Exception as exc:  # noqa: BLE001 - transport error; never echo headers
            raise ProviderError(f"transport error: {type(exc).__name__}: {str(exc)[:200]}") from None
        try:
            return json.loads(body)
        except ValueError:
            raise ProviderError("provider response is not JSON") from None

    async def complete(self, messages: list, tools: list) -> dict:
        tools_oai = [tool_to_openai(t) for t in (tools or [])]
        payload: dict = {
            "model": self.model,
            "messages": messages_to_openai(
                messages,
                self._issued,
                self._reasoning_history,
                reasoning_field=bool(tools_oai) and self.include_reasoning_field,
            ),
            "stream": False,
        }
        if tools_oai:
            payload["tools"] = tools_oai
        if self.thinking:
            payload["thinking"] = {"type": self.thinking}
        if self.reasoning_effort:
            payload["reasoning_effort"] = self.reasoning_effort
        data = await asyncio.to_thread(self._request, payload)
        content, tool_call, usage, finish_reason = parse_response(data)
        reasoning = ""
        choices = data.get("choices") if isinstance(data, dict) else None
        if isinstance(choices, list) and choices:
            msg0 = choices[0].get("message") if isinstance(choices[0], dict) else None
            if isinstance(msg0, dict):
                reasoning = str(msg0.get("reasoning_content") or "")
        self._reasoning_history.append(reasoning)
        if tool_call is not None:
            self._issued.append(tool_call)
        self.calls += 1
        self.last_usage = usage
        for k in self.usage_total:
            self.usage_total[k] += int(usage.get(k) or 0)
        reply = {"content": content, "tool_call": tool_call, "usage": usage,
                 "finish_reason": finish_reason or None}
        if reasoning:
            reply["reasoning_content"] = reasoning
        return reply
