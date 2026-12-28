"""飞书通道（Terminus 自己的独立交互通道，初期以飞书为主）。

隔离纪律：
  * 凭据只读 ``TERMINUS_FEISHU_APP_ID`` / ``TERMINUS_FEISHU_APP_SECRET`` /
    ``TERMINUS_FEISHU_CHAT_ID``；**绝不读取 hermes 的 ``FEISHU_*``**（无 fallback）；
  * token 仅内存缓存（过期 ~7200s，预留 60s 余量），不落盘、不写 trace；
  * 通道是适配器层（core 外），不进五原语。

范围（C1 骨架）：仅 outbound（``send`` / ``write_artifact``）；inbound 事件与
chat↔Session 映射在 C2/C3。默认不联网——单测里 ``_post_json`` 被替换。
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

DEFAULT_BASE_URL = "https://open.feishu.cn/open-apis"


class ChannelConfigError(Exception):
    """Missing channel credentials (never echoes the secret)."""


class FeishuError(Exception):
    """飞书 API 返回非 0 code / 网络错误。"""


class FeishuChannel:
    def __init__(self, app_id: str, app_secret: str, chat_id: str,
                 base_url: str = DEFAULT_BASE_URL, timeout: float = 10.0):
        if not app_id or not app_secret or not chat_id:
            raise ChannelConfigError(
                "missing TERMINUS_FEISHU_APP_ID / TERMINUS_FEISHU_APP_SECRET / TERMINUS_FEISHU_CHAT_ID"
            )
        self.app_id = str(app_id)
        self._app_secret = str(app_secret)
        self.chat_id = str(chat_id)
        self.base_url = str(base_url).rstrip("/")
        self.timeout = float(timeout)
        self._token: str | None = None
        self._token_expires: float = 0.0

    @classmethod
    def from_env(cls, env=None) -> "FeishuChannel":
        env = env or os.environ
        return cls(
            env.get("TERMINUS_FEISHU_APP_ID", ""),
            env.get("TERMINUS_FEISHU_APP_SECRET", ""),
            env.get("TERMINUS_FEISHU_CHAT_ID", ""),
            base_url=env.get("TERMINUS_FEISHU_BASE_URL") or DEFAULT_BASE_URL,
        )

    def __repr__(self) -> str:  # never include the secret
        return f"FeishuChannel(chat_id={self.chat_id!r}, base_url={self.base_url!r})"

    def _post_json(self, url: str, payload: dict, headers: dict | None = None) -> dict:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        hdrs = {"Content-Type": "application/json; charset=utf-8"}
        if headers:
            hdrs.update(headers)
        req = urllib.request.Request(url, data=data, headers=hdrs, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", errors="replace")[:200]
            except Exception:  # noqa: BLE001
                pass
            raise FeishuError(f"HTTP {exc.code}: {detail}") from None
        except Exception as exc:  # noqa: BLE001
            raise FeishuError(f"transport error: {type(exc).__name__}: {str(exc)[:200]}") from None
        try:
            return json.loads(body)
        except ValueError:
            raise FeishuError("feishu response is not JSON") from None

    def tenant_access_token(self) -> str:
        if self._token and time.time() < self._token_expires - 60:
            return self._token
        data = self._post_json(
            f"{self.base_url}/auth/v3/tenant_access_token/internal",
            {"app_id": self.app_id, "app_secret": self._app_secret},
        )
        tok = data.get("tenant_access_token")
        if not tok:
            raise FeishuError(f"token request failed: code={data.get('code')} msg={data.get('msg')}")
        self._token = str(tok)
        self._token_expires = time.time() + float(data.get("expire") or 7200)
        return self._token

    def send(self, msg: str) -> None:
        token = self.tenant_access_token()
        data = self._post_json(
            f"{self.base_url}/im/v1/messages?receive_id_type=chat_id",
            {
                "receive_id": self.chat_id,
                "msg_type": "text",
                "content": json.dumps({"text": str(msg)}, ensure_ascii=False),
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        if int(data.get("code") or 0) != 0:
            raise FeishuError(f"send failed: code={data.get('code')} msg={data.get('msg')}")

    def write_artifact(self, name: str, blob: dict) -> str:
        self.send(f"[{name}] {json.dumps(blob, ensure_ascii=False)}")
        return f"feishu:{self.chat_id}/{name}"
