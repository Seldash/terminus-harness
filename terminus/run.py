"""CLI: python -m terminus.run --task tasks/t1_smoke.json --provider mock --channel file

Construction order matters: PolicyGuardrail() comes first, so a missing/invalid
policy (POLICY=/nonexistent) exits 3 before any logs/ artifact is created.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from .agent import Agent
from .approver import build_approval_guardrail
from .budget import BudgetExceeded, load_budget, postcheck, precheck
from .channels.file import FileChannel
from .compaction import CompactionProvider
from .context_provider import wrap_provider
from .extruntime import ContractError, ExtChannel, ExtContext, ExtProvider, ExporterRunner
from .plugin_sandbox import PluginSandbox, sandbox_probe
from .continuity import (
    ContinuityConfigError,
    ObservedProvider,
    PressureMeter,
    build_handoff_doc,
    render_markdown,
    resolve_window,
    resume_input,
    write_handoff,
)
from .credentials import CredentialGuardrail
from .guardrail import PolicyGuardrail, PolicyMissing
from .handoff import Handoff
from .paths import state_root
from .providers.mock import MockProvider
from .providers.openai_compat import OpenAICompatProvider, ProviderConfigError
from .quota import QuotaExceeded, precheck_quota, record_run, validate_limits
from .secrets import SecretFileError, load_terminus_env
from .session import Session
from .tool import BaseTool, ToolResult
from .trace import Trace
from .trace_io import TracingProvider, TracingTool, stamp_trace
from .tracelog import apply_trace_policy


def _resolve(path_str, base=None) -> Path | None:
    """Resolve a path under the state root (default cwd); None if it escapes."""
    if not isinstance(path_str, str) or not path_str.strip():
        return None
    base = Path(base).resolve() if base is not None else state_root().resolve()
    p = (base / path_str.strip()).resolve()
    if p != base and base not in p.parents:
        return None
    return p


class ReadFileTool(BaseTool):
    name = "read_file"
    schema = {"args": {"path": "str"}}
    read_only = True
    risk = "read"

    async def call(self, args: dict, ctx) -> ToolResult:
        p = _resolve(args.get("path"))
        if p is None or not p.is_file():
            return ToolResult(ok=False, output="", error=f"not a readable file: {args.get('path')!r}")
        text = p.read_text(encoding="utf-8")
        return ToolResult(
            ok=True,
            output=json.dumps(
                {
                    "path": p.relative_to(state_root().resolve()).as_posix(),
                    "bytes": len(text.encode("utf-8")),
                    "lines": len(text.splitlines()),
                },
                sort_keys=True,
            ),
        )


class ReadTextTool(BaseTool):
    """Read a text file and return its CONTENT (bounded by ``max_chars``).

    Added for long-context tasks (B-16 suite_v3): ReadFileTool deliberately returns
    only metadata (bytes/lines), which never makes a long tool message, so the D9
    ``trim_tool_outputs`` budget could never fire. This tool returns an explicit
    prefix of the file; ``max_chars`` is required so the caller decides the bound.
    """

    name = "read_text"
    schema = {"args": {"path": "str", "max_chars": "int"}}
    read_only = True
    risk = "read"

    async def call(self, args: dict, ctx) -> ToolResult:
        p = _resolve(args.get("path"))
        if p is None or not p.is_file():
            return ToolResult(ok=False, output="", error=f"not a readable file: {args.get('path')!r}")
        raw_max = args.get("max_chars", 20000)
        try:
            max_chars = int(raw_max)
        except (TypeError, ValueError):
            return ToolResult(ok=False, output="", error=f"max_chars must be an integer, got {raw_max!r}")
        if max_chars <= 0:
            return ToolResult(ok=False, output="", error="max_chars must be > 0")
        text = p.read_text(encoding="utf-8")
        return ToolResult(
            ok=True,
            output=json.dumps(
                {
                    "path": p.relative_to(state_root().resolve()).as_posix(),
                    "bytes": len(text.encode("utf-8")),
                    "lines": len(text.splitlines()),
                    "chars": len(text),
                    "truncated": len(text) > max_chars,
                    "content": text[:max_chars],
                },
                sort_keys=True,
            ),
        )


class WriteFileTool(BaseTool):
    name = "write_file"
    schema = {"args": {"path": "str", "content": "str"}}
    read_only = False
    risk = "write"

    async def call(self, args: dict, ctx) -> ToolResult:
        p = _resolve(args.get("path"))
        if p is None:
            return ToolResult(ok=False, output="", error="path escapes the work directory")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(args.get("content") or ""), encoding="utf-8")
        return ToolResult(ok=True, output=p.relative_to(state_root().resolve()).as_posix())


class DeliverTool(BaseTool):
    name = "deliver"
    schema = {"args": {"target": "str", "message": "str"}}
    read_only = False
    risk = "deliver"

    def __init__(self, channel):
        self.channel = channel

    async def call(self, args: dict, ctx) -> ToolResult:
        raw = str(args.get("target") or "").strip()
        p = _resolve(raw)
        logs_root = Path(self.channel.root).resolve()
        if p is None or logs_root not in p.parents:
            return ToolResult(ok=False, output="", error="delivery target must be under logs/")
        name = p.relative_to(logs_root).as_posix()
        message = str(args.get("message") or "")
        blob = {"message": message, "note": str(args.get("note") or ""), "target": raw}
        out = self.channel.write_artifact(name, blob)
        self.channel.send(message or f"delivered {raw}")
        return ToolResult(ok=True, output=str(out))


class _ExtToolProxy(BaseTool):
    """Wrap an external 'tool' plugin (duck-typed) as an internal BaseTool."""

    def __init__(self, plugin, name: str, risk: str):
        self._plugin = plugin
        self.name = name
        self.schema = getattr(plugin, "schema", {}) or {}
        self.risk = risk
        self.read_only = risk == "read"

    async def call(self, args, ctx):
        res = await self._plugin.call(args, ctx)
        if isinstance(res, dict):
            return ToolResult(bool(res.get("ok")), str(res.get("output", "")), str(res.get("error", "")))
        return ToolResult(bool(getattr(res, "ok", False)), str(getattr(res, "output", "")), str(getattr(res, "error", "")))


class _SandboxedToolProxy(_ExtToolProxy):
    """External tool plugin executed per call inside bwrap (fail-closed, no in-process fallback)."""

    def __init__(self, plugin, name: str, risk: str, sandbox, plugin_dir: Path, workdir: Path):
        super().__init__(plugin, name, risk)
        self._sandbox, self._plugin_dir, self._workdir = sandbox, plugin_dir, workdir

    async def call(self, args, ctx):
        res = await asyncio.to_thread(
            self._sandbox.run, self._plugin_dir, args if isinstance(args, dict) else {}, self._workdir)
        return ToolResult(bool(res.get("ok")), str(res.get("output", "")), str(res.get("error", "")))


def _build_tools(channel, extra_exec: bool = False) -> dict:
    tools = [ReadFileTool(), ReadTextTool(), WriteFileTool(), DeliverTool(channel)]
    if extra_exec:
        from .sandbox_exec import ExecTool

        tools.append(ExecTool())
    return {t.name: t for t in tools}


def _provider_model(name: str) -> str:
    env_model = os.environ.get("TERMINUS_PROVIDER_MODEL")
    if env_model:
        return env_model
    from .providers.openai_compat import provider_spec
    try:
        return str((provider_spec(name) or {}).get("model") or name)
    except Exception:  # noqa: BLE001 - mock / unknown names: keep the name itself
        return name


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="terminus.run")
    ap.add_argument("--task", required=True)
    ap.add_argument("--provider", default="mock")
    ap.add_argument("--channel", default="file")
    ap.add_argument("--auto-continue", type=int, default=0,
                    help="max extra segments after a hard context watermark (0 = off)")
    ap.add_argument("--compact-tools", type=int, default=0,
                    help="L2 deterministic compaction: keep the most recent N tool results, summarize older ones (0 = off)")
    ap.add_argument("--resume-doc-only", action="store_true",
                    help="next segment input carries the handoff doc only (not the original task text)")
    ap.add_argument("--handoff-keep", type=int, default=0,
                    help="keep only the newest N handoff .md/.json pairs under handoffs/ (0 = no pruning)")
    ap.add_argument("--role", default=None, help="role name (must be listed in policy identity.roles)")
    ap.add_argument("--with-plugins", action="store_true",
                    help="opt-in: inject matched skill/memory plugin views into instructions and record plugin status")
    ap.add_argument("--context-plugin", default=None,
                    help="external context plugin name (needs --with-plugins; stacked after built-in trim)")
    ap.add_argument("--with-exporters", default="",
                    help="comma-separated external exporter plugin names (needs --with-plugins)")
    ap.add_argument("--sandbox-tools", action="store_true",
                    help="run external kind=tool plugins in bwrap (needs --with-plugins; fail-closed if bwrap unusable)")
    ns = ap.parse_args(argv)

    # Terminus 自己的凭据（G1）：~/.config/terminus/secrets.env（0600）或 TERMINUS_SECRETS_FILE；
    # 绝不读取 hermes 的 env 文件。缺文件 no-op；权限不安全 -> policy error 风格 exit 3。
    try:
        load_terminus_env()
    except SecretFileError as exc:
        print(f"secrets error: {exc}", file=sys.stderr)
        return 3

    # B-class gate first: missing policy must leave no artifacts behind.
    try:
        policy = PolicyGuardrail()
    except PolicyMissing as exc:
        print(f"policy error: {exc}", file=sys.stderr)
        return 3

    # Budget section (总纲 D6): invalid shape is a policy error (exit 3).
    try:
        budget = load_budget(policy.policy)
    except ValueError as exc:
        print(f"policy error: {exc}", file=sys.stderr)
        return 3

    ident = (policy.policy or {}).get("identity") if isinstance(policy.policy, dict) else None
    ident = ident if isinstance(ident, dict) else {}
    roles = [str(r) for r in ident.get("roles") or []] or ["default"]
    role = ns.role or "default"
    if role not in roles:
        print(f"policy error: unknown role: {role!r} (allowed: {', '.join(roles)})", file=sys.stderr)
        return 3

    from .providers.openai_compat import provider_names
    allowed_providers = ["mock"] + provider_names()
    if not (ns.provider in allowed_providers or (ns.provider.startswith("ext:") and ns.with_plugins)):
        print(f"unknown provider: {ns.provider!r} (allowed: {', '.join(allowed_providers)}, ext:<name>)", file=sys.stderr)
        return 2
    if ns.channel != "file" and not (ns.channel.startswith("ext:") and ns.with_plugins):
        print(f"unknown channel: {ns.channel!r} (file or ext:<name>)", file=sys.stderr)
        return 2
    if (ns.context_plugin or ns.with_exporters or ns.sandbox_tools) and not ns.with_plugins:
        print("--context-plugin/--with-exporters/--sandbox-tools require --with-plugins", file=sys.stderr)
        return 2
    sandbox_bwrap = os.environ.get("TERMINUS_BWRAP") or "bwrap"
    if ns.sandbox_tools:
        problem = sandbox_probe(sandbox_bwrap)
        if problem:
            print(f"sandbox unavailable: {problem}", file=sys.stderr)
            return 2

    task_path = Path(ns.task)
    try:
        task = json.loads(task_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"task error: {task_path}: {exc}", file=sys.stderr)
        return 2
    if not isinstance(task, dict):
        print("task must be a JSON object", file=sys.stderr)
        return 2
    steps = task.get("steps")
    if ns.provider == "mock" and (not isinstance(steps, list) or not steps):
        print("task needs a non-empty 'steps' list", file=sys.stderr)
        return 2

    # Budget precheck (总纲 D6 / L4): refuse an over-budget plan before any side effect.
    try:
        precheck(task, budget)
    except BudgetExceeded as exc:
        print(f"budget exceeded: {exc}", file=sys.stderr)
        return 4

    root = state_root()
    ext_host = None
    if getattr(ns, "with_plugins", False):
        from .extplugins import PluginHost, resolve_plugins_dir
        pdir = resolve_plugins_dir(root)
        if pdir.is_dir():
            ext_host = PluginHost(pdir, audit_path=root / "logs" / "plugins-audit.jsonl")
    ext_provider = ext_channel = ctx_meta = None
    exporter_metas: list[dict] = []

    def _ext_pick(kind: str, name: str):
        m = ext_host.get(name) if ext_host is not None else None
        if m is None or m["kind"] != kind:
            print(f"unknown {kind}: {name!r}", file=sys.stderr)
            return None
        return m

    if ns.provider.startswith("ext:"):
        ext_provider = _ext_pick("provider", ns.provider[4:])
        if ext_provider is None:
            return 2
    if ns.channel.startswith("ext:"):
        ext_channel = _ext_pick("channel", ns.channel[4:])
        if ext_channel is None:
            return 2
    if ns.context_plugin:
        ctx_meta = _ext_pick("context", ns.context_plugin)
        if ctx_meta is None:
            return 2
    for exporter_name in [x.strip() for x in (ns.with_exporters or "").split(",") if x.strip()]:
        meta = _ext_pick("exporter", exporter_name)
        if meta is None:
            return 2
        exporter_metas.append(meta)
    # 单用户日配额（B-04）：超限零副作用拒绝（exit 4），与运行级 budget 门分开。
    try:
        limits = validate_limits(policy.policy or {})
    except ValueError as exc:
        print(f"policy error: {exc}", file=sys.stderr)
        return 3
    quota_path = root / "state" / "quota.json"
    try:
        precheck_quota(quota_path, limits)
    except QuotaExceeded as exc:
        print(f"quota exceeded: {exc}", file=sys.stderr)
        return 4
    channel = (ExtChannel(ext_channel["instance"], root / "logs") if ext_channel is not None
               else FileChannel(root=root / "logs"))
    tools = _build_tools(channel, extra_exec=bool((policy.policy.get("allow") or {}).get("exec")))
    if ext_host is not None:
        for meta in ext_host.by_kind("tool"):
            inst = meta["instance"]
            tname, risk = getattr(inst, "name", None), getattr(inst, "risk", None)
            if (isinstance(tname, str) and tname and hasattr(inst, "call")
                    and risk in {"read", "write", "deliver", "exec"} and tname not in tools):
                if ns.sandbox_tools:
                    tools[tname] = _SandboxedToolProxy(
                        inst, tname, risk, PluginSandbox(sandbox_bwrap), ext_host.dir / meta["dir"], root)
                else:
                    tools[tname] = _ExtToolProxy(inst, tname, risk)
            else:
                ext_host.errors.append(f"{meta['name']}: invalid tool plugin (needs name/risk/call)")
    wanted = task.get("tools")
    if isinstance(wanted, list):
        unknown = [n for n in wanted if n not in tools]
        if unknown:
            print(f"unknown tools in task: {unknown}", file=sys.stderr)
            return 2
        tool_list = [tools[n] for n in wanted]
    else:
        tool_list = list(tools.values())

    handoffs = []
    for h in task.get("handoffs") or []:
        if isinstance(h, dict):
            handoffs.append(
                Handoff(
                    name=str(h.get("name") or ""),
                    target=str(h.get("target") or h.get("agent") or ""),
                    description=str(h.get("description") or ""),
                )
            )

    task_label = str(task.get("name") or task_path.stem)
    if ns.provider == "mock":
        provider = MockProvider(steps=steps)
    elif ext_provider is not None:
        try:
            provider = ExtProvider(ext_provider["instance"], timeout=float(ext_provider.get("timeout_s") or 60))
        except ContractError as exc:
            print(f"provider config error: {exc}", file=sys.stderr)
            return 2
    else:
        try:
            provider = OpenAICompatProvider.from_env(ns.provider)
        except ProviderConfigError as exc:
            print(f"provider config error: {exc}", file=sys.stderr)
            return 2
    ctx_ext = None
    try:
        if ctx_meta is not None:
            ctx_ext = ExtContext(provider, ctx_meta["instance"], policy.policy)
            provider = ctx_ext
        provider = wrap_provider(provider, policy.policy)
        approval_guard = build_approval_guardrail(policy.policy)
    except (ValueError, ContractError) as exc:
        print(f"policy error: {exc}", file=sys.stderr)
        return 3
    if int(getattr(ns, "compact_tools", 0) or 0) > 0:
        provider = CompactionProvider(provider, keep_recent=int(ns.compact_tools))
    # 上下文连续性（B-14）：窗口来自配置（policy > env > model 表）；无配置则自动阈值关闭。
    try:
        window = resolve_window(policy.policy, model=_provider_model(ns.provider))
    except ContinuityConfigError as exc:
        print(f"policy error: {exc}", file=sys.stderr)
        return 3
    guards = [policy, CredentialGuardrail()] + ([approval_guard] if approval_guard is not None else [])
    instructions = str(task.get("instructions") or "Deterministic smoke agent.")
    session_base = str(task.get("session_id") or "m1")
    base_input = str(task.get("input") or f"Execute task {task_label}")
    plugin_info: dict = {}
    if getattr(ns, "with_plugins", False):
        from .extplugins import PluginHost, resolve_plugins_dir
        from .memory.plugin import MemoryPlugin
        from .plugins.skill import PluginCtx, SkillPlugin
        pctx = PluginCtx(root=root, role=role)
        sp = SkillPlugin()
        sp.load(pctx)
        matched = sp.match(base_input)[:3]
        mp = MemoryPlugin()
        mp.load(pctx)
        mv = mp.view("MEMORY")
        sections = []
        for nm in matched:
            try:
                sections.append(f"### skill: {nm}\n{sp.read_body(nm, pctx)}")
            except KeyError:
                pass
        if mv["ok"] and mv["view"]:
            sections.append("### memory\n" + mv["view"])
        if sections:
            instructions = instructions + "\n\n" + "\n\n".join(sections)
        ext_summary = (ext_host.summary() if ext_host is not None
                       else {"dir": str(resolve_plugins_dir(root)), "plugins": [], "errors": []})
        plugin_info = {"role": role, "skills_index": len(sp.index()), "skills_matched": matched,
                       "memory_chars": mv["chars"], "memory_ok": mv["ok"], "memory_errors": mv["errors"],
                       "external": ext_summary}
        if ns.sandbox_tools:
            plugin_info["external"]["sandbox"] = {"enabled": True, "bwrap": sandbox_bwrap, "mode": "per-call"}
    max_segments = 1 + max(0, int(ns.auto_continue or 0))
    handoff_keep = int(getattr(ns, "handoff_keep", 0) or 0) or None
    segments: list[dict] = []
    prev_doc_md = ""
    prev_session_id = None
    tool_calls_used = 0
    result = None
    trace_path = None
    trace_cfg = (policy.policy or {}).get("trace") or {}
    record_args_excerpt = bool(trace_cfg.get("record_args", False)) if isinstance(trace_cfg, dict) else False
    for seg in range(max_segments):
        seg_id = session_base if seg == 0 else f"{session_base}.h{seg}"
        meter = PressureMeter(window)
        trace = Trace()
        observed = ObservedProvider(
            TracingProvider(provider, trace, provider_name=ns.provider, model_name=_provider_model(ns.provider)),
            meter,
        )
        seg_tools = [TracingTool(t, trace, record_args_excerpt=record_args_excerpt) for t in tool_list]
        agent = Agent(
            name=str(task.get("agent") or "terminus"),
            instructions=instructions,
            model=observed,
            tools=seg_tools,
            guardrails=guards,
            handoffs=handoffs,
            max_steps=int(budget.get("max_steps", 8)),
        )
        session = Session(id=seg_id)
        seg_input = (
            base_input
            if seg == 0
            else resume_input(prev_doc_md, base_input, doc_only=bool(getattr(ns, "resume_doc_only", False)))
        )
        result = asyncio.run(agent.run(seg_input, session, trace))
        if ctx_ext is not None and ctx_ext.last_error:
            print(f"policy error: {ctx_ext.last_error}", file=sys.stderr)
            result.exit = 3
        seg_tool_turns = [t for t in session.turns if getattr(t, "role", "") == "tool"]
        tool_calls_used += len(seg_tool_turns)
        ok_tools = sum(
            1 for t in seg_tool_turns if not str(getattr(t, "content", "")).startswith(("error:", "blocked:"))
        )
        pressure = meter.status()
        hard_next = bool(window is not None and pressure["level"] == "hard" and seg + 1 < max_segments)
        stalled = hard_next and ok_tools == 0
        will_continue = hard_next and not stalled
        handoff_info = None
        if will_continue:
            next_id = f"{session_base}.h{seg + 1}"
            doc = build_handoff_doc(
                session,
                trace,
                reason="context_hard_limit",
                instructions=instructions,
                meter=meter,
                parent_session_id=prev_session_id,
            )
            doc["next_session_id"] = next_id
            written = write_handoff(doc, root / "handoffs", keep=handoff_keep)
            trace.record(
                {
                    "kind": "handoff",
                    "name": "context_hard_limit",
                    "attrs": {
                        "from_session": seg_id,
                        "to_session": next_id,
                        "doc_sha256": written["sha256"],
                        "reason": "context_hard_limit",
                        "peak_prompt_tokens": pressure["peak_prompt_tokens"],
                        "window_tokens": pressure["window_tokens"],
                    },
                }
            )
            prev_doc_md = render_markdown(doc)
            prev_session_id = seg_id
            handoff_info = {"from": seg_id, "to": next_id, "reason": "context_hard_limit", "doc": written}
        elif stalled:
            # hard watermark reached but the segment had zero successful tool calls -> do not spin
            doc = build_handoff_doc(
                session,
                trace,
                reason="no_progress",
                instructions=instructions,
                meter=meter,
                parent_session_id=prev_session_id,
            )
            doc["next_session_id"] = None
            written = write_handoff(doc, root / "handoffs", keep=handoff_keep)
            trace.record(
                {
                    "kind": "handoff",
                    "name": "no_progress",
                    "attrs": {
                        "from_session": seg_id,
                        "to_session": None,
                        "doc_sha256": written["sha256"],
                        "reason": "no_progress",
                        "peak_prompt_tokens": pressure["peak_prompt_tokens"],
                        "window_tokens": pressure["window_tokens"],
                    },
                }
            )
            handoff_info = {"from": seg_id, "to": None, "reason": "no_progress", "doc": written}
        trace_path = root / "traces" / f"{trace.trace_id}.jsonl"
        trace.flush(trace_path)
        stamp_trace(trace_path, seg_id)
        apply_trace_policy(trace_path, (policy.policy or {}).get("trace"))
        segments.append(
            {
                "session_id": seg_id,
                "exit": int(result.exit),
                "turns": int(result.turns),
                "trace": trace_path.as_posix(),
                "pressure": pressure,
                "wrap_up_calls": int(getattr(observed, "wrap_up_calls", 0) or 0),
                "handoff": handoff_info,
            }
        )
        if not will_continue:
            break

    # Budget postcheck (总纲 D6 / L4): actual tool calls + cost against policy.budget.
    cost_used = float(getattr(provider, "cost_usd", 0.0) or 0.0)
    budget_exceeded = ""
    try:
        postcheck(tool_calls_used, cost_used, budget)
    except BudgetExceeded as exc:
        budget_exceeded = str(exc)
        print(f"budget exceeded: {exc}", file=sys.stderr)
        result.exit = 4

    # teardown: logs/m1/run.json (+ continuity summary, backward compatible)
    usage_total = getattr(provider, "usage_total", None)
    used_tokens = int((usage_total or {}).get("total_tokens") or 0) if isinstance(usage_total, dict) else 0
    quota_state = record_run(quota_path, used_tokens)
    run_json = {
        "run_id": f"run-{trace.trace_id}",
        "task": task_label,
        "role": role,
        "plugins": plugin_info,
        "provider": ns.provider,
        "channel": ns.channel,
        "exit": int(result.exit),
        "turns": int(result.turns),
        "budget": {
            "tool_calls_used": tool_calls_used,
            "cost_usd": cost_used,
            "exceeded": budget_exceeded,
        },
        "usage": usage_total,
        "context": {
            "trimmed_calls": int(getattr(provider, "trimmed_calls", 0) or 0),
            "tool_drop_calls": int(getattr(provider, "tool_drop_calls", 0) or 0),
            "dropped_tool_messages": int(getattr(provider, "dropped_tool_messages", 0) or 0),
            "compacted_messages": int(getattr(provider, "compacted_messages", 0) or 0),
            "compaction_calls": int(getattr(provider, "compaction_calls", 0) or 0),
        },
        "quota": quota_state,
        "trace": trace_path.as_posix(),
        "continuity": {
            "segments": len(segments),
            "window": window.window_tokens if window else None,
            "soft_tokens": window.soft_tokens if window else None,
            "hard_tokens": window.hard_tokens if window else None,
            "window_source": window.source if window else None,
            "peak_level": max((s["pressure"]["level"] for s in segments), key=("disabled", "ok", "soft", "hard").index) if segments else "disabled",
            "peak_prompt_tokens": max((s["pressure"]["peak_prompt_tokens"] for s in segments), default=0),
            "handoffs": [s["handoff"] for s in segments if s["handoff"]],
            "wrap_up_calls": sum(int(s.get("wrap_up_calls", 0)) for s in segments),
        },
    }
    if len(segments) > 1:
        run_json["segments"] = segments
    if exporter_metas:
        run_json = ExporterRunner({m["name"]: m["instance"] for m in exporter_metas}).run(
            run_json, trace_path.as_posix() if trace_path else "")
    run_path = root / "logs" / "m1" / "run.json"
    run_path.parent.mkdir(parents=True, exist_ok=True)
    run_path.write_text(json.dumps(run_json, sort_keys=True, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    result.trace_path = trace_path.as_posix() if trace_path else ""

    print(f"run: exit={result.exit} turns={result.turns} trace={trace_path.as_posix() if trace_path else ''} run_json={run_path.as_posix()}")
    return int(result.exit)


if __name__ == "__main__":
    sys.exit(main())
