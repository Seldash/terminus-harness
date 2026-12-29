"""Regression tests for findings from the independent Qwen hetero review (2026-12-30)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from terminus.extplugins import PluginHost, load_plugins, resolve_plugins_dir
from terminus.plugins.context import ContextBudget, fit_messages
from terminus.extruntime import ContractError, select_plugin, validate_messages


class P:
    kind = "provider"


def _mk(root: Path, name: str, code: str, **man) -> Path:
    d = root / name
    d.mkdir(parents=True)
    m = {"name": name, "kind": "tool", "version": "1.0.0", "api_version": "1", "entry": "plugin.py"}
    m.update(man)
    (d / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
    (d / "plugin.py").write_text(code, encoding="utf-8")
    return d


def test_select_plugin_accepts_registry_meta_dict():
    p = P()
    meta = {"name": "p1", "kind": "provider", "instance": p}
    assert select_plugin("ext:p1", {"p1": meta}, "provider") is p
    assert select_plugin("ext:p1", {"p1": p}, "provider") is p
    with pytest.raises(ContractError):
        select_plugin("ext:p1", {"p1": {"name": "p1", "kind": "channel", "instance": p}}, "provider")


def test_validate_messages_allows_multi_tool_round_but_rejects_orphans():
    msgs = [{"role": "assistant", "content": "calls", "tool_call": {"name": "a", "args": {}}},
            {"role": "tool", "name": "a", "content": "1"},
            {"role": "tool", "name": "b", "content": "2"},
            {"role": "user", "content": "next"}]
    assert validate_messages(msgs) is msgs
    for bad in ([{"role": "tool", "content": "x"}],
                [{"role": "user", "content": "q"}, {"role": "tool", "content": "x"}]):
        with pytest.raises(ContractError):
            validate_messages(bad)


def test_resolve_plugins_dir_reads_env_by_default(tmp_path, monkeypatch):
    target = tmp_path / "custom-plugins"
    monkeypatch.setenv("TERMINUS_PLUGINS_PATH", str(target))
    assert resolve_plugins_dir(tmp_path) == target
    monkeypatch.delenv("TERMINUS_PLUGINS_PATH")
    assert resolve_plugins_dir(tmp_path) == tmp_path / "plugins_ext"


def test_non_utf8_and_symlink_dir_and_nan_timeout_do_not_crash(tmp_path):
    root = tmp_path / "plugins_ext"
    root.mkdir()
    d = _mk(root, "badbytes", "x=1\n")
    (d / "plugin.py").write_bytes(b"\xff\xfe\x00bad")
    real = _mk(tmp_path / "elsewhere", "real", "class T:\n    kind='tool'\nPLUGIN=T()\n")
    link = root / "linked"
    link.symlink_to(real, target_is_directory=True)
    n = _mk(root, "nanplug", "class T:\n    kind='tool'\nPLUGIN=T()\n")
    (n / "manifest.json").write_text(
        '{"name":"nanplug","kind":"tool","version":"1.0.0","api_version":"1","entry":"plugin.py","timeout_s":NaN}',
        encoding="utf-8")
    res = load_plugins(root)
    assert sorted(res["plugins"]) == []
    errs = " ".join(res["errors"])
    assert "PARSE_ERROR" in errs and "SYMLINK" in errs and "invalid timeout_s" in errs
    host = PluginHost(root)
    assert host.plugins == {} and host.errors


def test_core_import_guard_blocks_from_terminus_and_relative_forms(tmp_path):
    root = tmp_path / "plugins_ext"
    root.mkdir()
    _mk(root, "aa", "from terminus import agent\nclass T:\n    kind='tool'\nPLUGIN=T()\n")
    _mk(root, "bb", "from . import guardrail\nclass T:\n    kind='tool'\nPLUGIN=T()\n")
    res = load_plugins(root)
    assert res["plugins"] == {} and res["errors"]
    assert sum("CORE_IMPORT" in e for e in res["errors"]) == 2


def test_audit_write_failure_is_recorded_not_raised(tmp_path):
    root = tmp_path / "plugins_ext"
    root.mkdir()
    _mk(root, "ok", "class T:\n    kind='tool'\nPLUGIN=T()\n")
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    host = PluginHost(root, audit_path=blocker / "audit.jsonl")
    assert list(host.plugins) == ["ok"]
    assert any("audit write error" in e for e in host.errors)


def test_trim_tool_outputs_keep_recent_tools_zero_trims_candidates():
    msgs = [{"role": "user", "content": "q"}]
    for i in range(3):
        msgs.append({"role": "assistant", "content": f"call {i}"})
        msgs.append({"role": "tool", "name": "t", "content": "WORD " * 120})
    res = ContextBudget(budget_tokens=220, strategy="trim_tool_outputs",
                        keep_recent_tools=0, tool_excerpt_tokens=40).plan(msgs)
    assert res.after_tokens <= 220
    assert res.trimmed_indices  # the keep_recent_tools=0 slice bug skipped this entirely
    assert any(m.get("role") == "tool" and len(m.get("content", "")) < 300 for m in res.messages)
    out = fit_messages(msgs, 220, keep_recent_tools=0, tool_excerpt_tokens=40)
    assert isinstance(out, list) and len(out) >= 1


def test_no_orphan_mandatory_tool_without_user_message(tmp_path):
    from terminus.plugin_sandbox import PluginSandbox
    msgs = [{"role": "assistant", "content": "x" * 200}, {"role": "tool", "name": "t", "content": "Y" * 200}]
    for strategy in ("drop_oldest", "head_tail", "trim_tool_outputs"):
        plan = ContextBudget(budget_tokens=5, strategy=strategy).plan(msgs)
        for pos, idx in enumerate(plan.kept_indices):
            if msgs[idx]["role"] == "tool":
                assert pos > 0 and msgs[plan.kept_indices[pos - 1]]["role"] == "assistant"
    d = tmp_path / "p"
    d.mkdir()
    fake = tmp_path / "fake"
    fake.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake.chmod(0o755)
    r = PluginSandbox(bwrap=str(fake)).run(d, {"bad": object()}, tmp_path / "w")
    assert r["ok"] is False and "TypeError" in r["error"]
