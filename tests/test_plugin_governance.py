"""Tests for plugin governance: version rollback, audit log, symlink containment (B-41)."""
from __future__ import annotations

import json
from pathlib import Path

from terminus.extplugins import PluginHost, guard_plugin_dir, load_plugins


def _plugin(root: Path, dirname: str, name: str, version: str = "1.0.0", code: str | None = None) -> Path:
    d = root / dirname
    d.mkdir(parents=True, exist_ok=True)
    (d / "manifest.json").write_text(json.dumps(
        {"name": name, "kind": "exporter", "version": version, "api_version": "1", "entry": "plugin.py"}), encoding="utf-8")
    (d / "plugin.py").write_text(code or "class P:\n    kind='exporter'\nPLUGIN=P()\n", encoding="utf-8")
    return d


def test_version_rollback_rejected_and_upgrade_allowed(tmp_path):
    d = _plugin(tmp_path, "p", "demo", "1.1.0")
    h1 = PluginHost(tmp_path)
    assert list(h1.plugins) == ["demo"] and h1.errors == []
    state = json.loads((tmp_path / ".state.json").read_text(encoding="utf-8"))
    assert state == {"demo": "1.1.0"}

    (d / "manifest.json").write_text(json.dumps(
        {"name": "demo", "kind": "exporter", "version": "1.0.9", "api_version": "1", "entry": "plugin.py"}), encoding="utf-8")
    h2 = PluginHost(tmp_path)
    assert h2.plugins == {} and any("VERSION_ROLLBACK 1.0.9 < 1.1.0" in e for e in h2.errors)

    (d / "manifest.json").write_text(json.dumps(
        {"name": "demo", "kind": "exporter", "version": "1.2.0", "api_version": "1", "entry": "plugin.py"}), encoding="utf-8")
    h3 = PluginHost(tmp_path)
    assert list(h3.plugins) == ["demo"]
    assert json.loads((tmp_path / ".state.json").read_text(encoding="utf-8")) == {"demo": "1.2.0"}


def test_audit_log_records_load_and_reject(tmp_path):
    _plugin(tmp_path, "good", "good-one")
    _plugin(tmp_path, "bad", "bad-one", code="import terminus.agent\nclass P:\n    kind='exporter'\nPLUGIN=P()\n")
    audit = tmp_path / "logs" / "plugins-audit.jsonl"
    host = PluginHost(tmp_path, audit_path=audit)
    assert list(host.plugins) == ["good-one"]
    lines = [json.loads(x) for x in audit.read_text(encoding="utf-8").splitlines()]
    events = {e["event"] for e in lines}
    assert events == {"load", "reject"}
    assert any(e.get("name") == "good-one" and e["version"] == "1.0.0" for e in lines)
    assert any(e["event"] == "reject" and "CORE_IMPORT" in e["error"] for e in lines)


def test_symlink_inside_plugin_dir_rejected(tmp_path):
    d = _plugin(tmp_path, "p", "demo")
    (d / "link.py").symlink_to("/etc/hostname")
    hits = guard_plugin_dir(d)
    assert any(h["code"] == "SYMLINK" and h["file"] == "link.py" for h in hits)
    res = load_plugins(tmp_path)
    assert res["plugins"] == {}
    assert any("SYMLINK" in e for e in res["errors"])


def test_invalid_version_string_cannot_downgrade_guard(tmp_path):
    _plugin(tmp_path, "p", "demo", "1.0.0")
    assert list(PluginHost(tmp_path).plugins) == ["demo"]
    from terminus.extplugins import _ver_tuple
    assert _ver_tuple("bad") == (0, 0, 0)
    assert _ver_tuple("1.2.3") < _ver_tuple("1.10.0")
