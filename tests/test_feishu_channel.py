"""Tests for the independent Feishu channel stub (offline; no network)."""
from __future__ import annotations

import pytest

from terminus.channels.feishu import ChannelConfigError, FeishuChannel, FeishuError


def test_from_env_requires_independent_credentials(monkeypatch):
    for k in ("TERMINUS_FEISHU_APP_ID", "TERMINUS_FEISHU_APP_SECRET", "TERMINUS_FEISHU_CHAT_ID"):
        monkeypatch.delenv(k, raising=False)
    # 即使 hermes 的 FEISHU_* 存在也不得 fallback
    monkeypatch.setenv("FEISHU_APP_ID", "cli_hermes_only")
    monkeypatch.setenv("FEISHU_APP_SECRET", "hermes_secret")
    with pytest.raises(ChannelConfigError):
        FeishuChannel.from_env()


def test_repr_has_no_secret():
    ch = FeishuChannel("app-1", "super-secret-value", "oc_chat")
    assert "super-secret" not in repr(ch)


def test_send_caches_token_and_posts_message(monkeypatch):
    ch = FeishuChannel("app-1", "secret", "oc_chat")
    calls = []

    def fake_post(url, payload, headers=None):
        calls.append((url, payload, headers or {}))
        if url.endswith("/auth/v3/tenant_access_token/internal"):
            return {"code": 0, "tenant_access_token": "t-1", "expire": 7200}
        return {"code": 0, "data": {"message_id": "om_1"}}

    monkeypatch.setattr(ch, "_post_json", fake_post)
    ch.send("hello")
    ch.send("again")
    token_calls = [c for c in calls if c[0].endswith("/tenant_access_token/internal")]
    msg_calls = [c for c in calls if "/im/v1/messages" in c[0]]
    assert len(token_calls) == 1, "token 应缓存复用"
    assert len(msg_calls) == 2
    url, payload, headers = msg_calls[0]
    assert url.endswith("/im/v1/messages?receive_id_type=chat_id")
    assert payload["receive_id"] == "oc_chat" and payload["msg_type"] == "text"
    assert '"text": "hello"' in payload["content"]
    assert headers["Authorization"] == "Bearer t-1"


def test_send_error_code_raises(monkeypatch):
    ch = FeishuChannel("app-1", "secret", "oc_chat")
    monkeypatch.setattr(ch, "_post_json", lambda url, payload, headers=None: (
        {"code": 0, "tenant_access_token": "t", "expire": 7200}
        if "tenant_access_token" in url else {"code": 99991663, "msg": "bad"}
    ))
    with pytest.raises(FeishuError):
        ch.send("x")


def test_write_artifact_formats(monkeypatch):
    ch = FeishuChannel("a", "b", "oc_chat")
    sent = []
    monkeypatch.setattr(ch, "send", lambda m: sent.append(m))
    out = ch.write_artifact("x.json", {"k": 1})
    assert out == "feishu:oc_chat/x.json"
    assert "x.json" in sent[0] and '"k": 1' in sent[0]
