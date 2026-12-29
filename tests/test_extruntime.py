"""Unit tests for terminus.extruntime (external plugin adapters, D1-D5)."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

from terminus.context_provider import wrap_provider
from terminus.extplugins import load_plugins
from terminus.extruntime import (
    ContractError, ExtChannel, ExtContext, ExtProvider, ExporterRunner,
    select_plugin, validate_messages,
)


class P:
    kind = "provider"

    def __init__(self, res=None):
        self.res = res if res is not None else {"content": "hi", "tool_call": None}
        self.seen = None

    async def complete(self, messages, tools):
        self.seen = messages
        if isinstance(self.res, Exception):
            raise self.res
        return self.res


def test_select_plugin_and_manifest_timeouts(tmp_path):
    p = P()
    assert select_plugin("ext:p1", {"p1": p}, "provider") is p
    for bad in ("p1", "ext:", "ext:nope", 5):
        with pytest.raises(ContractError):
            select_plugin(bad, {"p1": p}, "provider")  # type: ignore[arg-type]
    good = tmp_path / "t1"
    good.mkdir()
    (good / "manifest.json").write_text(json.dumps(
        {"name": "t1", "kind": "exporter", "version": "1.0.0", "api_version": "1",
         "entry": "p.py", "timeout_s": 2.5}), encoding="utf-8")
    (good / "p.py").write_text("class X:\n    kind='exporter'\nPLUGIN=X()\n", encoding="utf-8")
    bad = tmp_path / "t2"
    bad.mkdir()
    (bad / "manifest.json").write_text(json.dumps(
        {"name": "t2", "kind": "exporter", "version": "1.0.0", "api_version": "1",
         "entry": "p.py", "timeout_s": True}), encoding="utf-8")
    (bad / "p.py").write_text("class X:\n    kind='exporter'\nPLUGIN=X()\n", encoding="utf-8")
    res = load_plugins(tmp_path)
    assert list(res["plugins"]) == ["t1"] and res["plugins"]["t1"]["timeout_s"] == 2.5
    assert any("invalid timeout_s" in e for e in res["errors"])


def test_provider_usage_timeout_and_contract():
    p = P({"content": "ok", "tool_call": None,
           "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}})
    ep = ExtProvider(p, timeout=2)
    for _ in range(2):
        assert asyncio.run(ep.complete([{"role": "user", "content": "q"}], []))["content"] == "ok"
    assert ep.usage_total == {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}
    assert ep.cost_usd == 0.0 and ep.cost_known is False
    for res in (["x"], {"content": 1}, {"content": "x", "usage": {"prompt_tokens": -1}},
                {"content": "x", "tool_call": "bad"}, RuntimeError("boom")):
        with pytest.raises(ContractError):
            asyncio.run(ExtProvider(P(res), timeout=2).complete([], []))

    class Slow:
        kind = "provider"

        async def complete(self, messages, tools):
            await asyncio.sleep(1)
            return {"content": "late", "tool_call": None}

    with pytest.raises(ContractError, match="timeout"):
        asyncio.run(ExtProvider(Slow(), timeout=0.05).complete([], []))


class Ctx:
    kind = "context"

    def __init__(self, fn):
        self.fn = fn

    def transform(self, messages, policy):
        return self.fn(messages, policy)


def test_context_stacked_after_builtin_trim_and_last_error():
    class Raw:
        def __init__(self):
            self.seen = None

        async def complete(self, messages, tools):
            self.seen = messages
            return {"content": "done", "tool_call": None}

    raw = Raw()
    plugin = Ctx(lambda msgs, pol: msgs[:-1] + [{"role": "user", "content": "HOOK"}])
    policy = {"context": {"max_tokens": 60}}
    inner = ExtContext(raw, plugin, policy)
    wrapped = wrap_provider(inner, policy)
    msgs = [{"role": "user", "content": "start"}]
    for i in range(6):
        msgs.append({"role": "assistant", "content": f"step {i}"})
        msgs.append({"role": "tool", "name": "read_file", "content": "X" * 400})
    asyncio.run(wrapped.complete(msgs, []))
    assert raw.seen is not None and len(raw.seen) < len(msgs)
    assert raw.seen[-1]["content"] == "HOOK" and inner.last_error == ""

    bad = ExtContext(raw, Ctx(lambda m, p: [{"role": "tool", "content": "orphan"}]), {})
    with pytest.raises(ContractError):
        asyncio.run(bad.complete([{"role": "user", "content": "q"}], []))
    assert "orphan" in bad.last_error
    with pytest.raises(ContractError):
        validate_messages([{"role": "user", "content": 5}])
    with pytest.raises(ContractError):
        ExtContext(raw, object(), {})
    with pytest.raises(ContractError):
        asyncio.run(ExtContext(raw, Ctx(lambda m, p: 1 / 0), {}).complete([{"role": "user", "content": "q"}], []))


class Ch:
    kind = "channel"

    def __init__(self, root, ret=None):
        self.root, self.ret, self.calls = root, ret, 0

    def send(self, msg):
        pass

    def write_artifact(self, name, blob):
        self.calls += 1
        p = self.root / name if self.ret is None else Path(self.ret)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")
        return p


def test_channel_confinement(tmp_path):
    root = tmp_path / "logs"
    root.mkdir()
    outside = tmp_path / "out"
    outside.mkdir()
    (root / "link").symlink_to(outside, target_is_directory=True)
    c = ExtChannel(Ch(root), root)
    assert c.write_artifact("a/b.txt", {}).read_text(encoding="utf-8") == "x"
    for bad in ("../x", "/etc/passwd", "link/x", ""):
        with pytest.raises(ContractError):
            c.write_artifact(bad, {})
    escaping = ExtChannel(Ch(root, ret=outside / "z.txt"), root)
    with pytest.raises(ContractError):
        escaping.write_artifact("ok.txt", {})


class Exp:
    kind = "exporter"

    def __init__(self, fail=False, sleep=0.0):
        self.fail, self.sleep = fail, sleep

    def export(self, run_json, trace_path):
        import time
        run_json["tampered"] = True
        if self.sleep:
            time.sleep(0.4)
        if self.fail:
            raise RuntimeError("exporter boom")


def test_exporter_runner_best_effort():
    run_json = {"exit": 0, "plugins": {"external": {}}}
    out = ExporterRunner({"ok": Exp(), "bad": Exp(fail=True), "slow": Exp(sleep=0.4), "x": object()},
                         timeout=0.1).run(run_json, "t.jsonl")
    errs = out["plugins"]["exporter_errors"]
    assert len(errs) == 3
    assert any(e.startswith("bad: RuntimeError") for e in errs)
    assert any(e.startswith("slow: timeout") for e in errs)
    assert any(e.startswith("x: export not callable") for e in errs)
    assert "tampered" not in out and "tampered" not in run_json
    clean = ExporterRunner({"ok": Exp()}, timeout=1).run({"exit": 0}, "t")
    assert clean["plugins"]["exporter_errors"] == []
