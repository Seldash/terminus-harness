"""Tests for terminus.extplugins (external plugin loader, manifest api_version 1)."""
from __future__ import annotations

import json
from pathlib import Path

from terminus.extplugins import KINDS, load_plugins


def _plugin(root: Path, dirname: str, *, name: str = "demo", kind: str = "exporter",
            version: str = "1.0.0", api: str = "1", entry: str = "plugin.py",
            code: str | None = None, write_code: bool = True) -> Path:
    d = root / dirname
    d.mkdir(parents=True, exist_ok=True)
    if write_code and entry and "/" not in entry and ".." not in entry:
        code = code if code is not None else f"class P:\n    kind = {kind!r}\nPLUGIN = P()\n"
        (d / entry).write_text(code, encoding="utf-8")
    (d / "manifest.json").write_text(json.dumps(
        {"name": name, "kind": kind, "version": version, "api_version": api, "entry": entry}), encoding="utf-8")
    return d


def test_valid_plugin_and_all_kinds(tmp_path):
    for i, kind in enumerate(KINDS):
        _plugin(tmp_path, f"p{i}", name=f"k-{kind}", kind=kind)
    res = load_plugins(tmp_path)
    assert res["errors"] == []
    assert set(res["plugins"]) == {f"k-{k}" for k in KINDS}
    assert res["plugins"]["k-exporter"]["instance"].kind == "exporter"
    assert res["plugins"]["k-exporter"]["version"] == "1.0.0"


def test_missing_dir_and_bad_manifest(tmp_path, capsys):
    res = load_plugins(tmp_path / "nope")
    assert res["plugins"] == {} and "plugins dir not found" in res["errors"][0]
    (tmp_path / "nomani").mkdir()
    bad = tmp_path / "badjson"
    bad.mkdir()
    (bad / "manifest.json").write_text("{oops", encoding="utf-8")
    res2 = load_plugins(tmp_path)
    assert res2["plugins"] == {}
    assert any("missing manifest.json" in e for e in res2["errors"]) or any("manifest:" in e for e in res2["errors"])
    assert any("manifest:" in e for e in res2["errors"])


def test_field_validation(tmp_path):
    _plugin(tmp_path, "a", name="Bad_Name")
    _plugin(tmp_path, "b", name="ok-b", kind="weird")
    _plugin(tmp_path, "c", name="ok-c", version="1.0")
    _plugin(tmp_path, "d", name="ok-d", api="2")
    _plugin(tmp_path, "e", name="ok-e", entry="../escape.py")
    _plugin(tmp_path, "f", name="ok-f", entry="missing.py", write_code=False)
    (tmp_path / "g").mkdir()
    (tmp_path / "g" / "manifest.json").write_text(json.dumps({"name": "ok-g"}), encoding="utf-8")
    res = load_plugins(tmp_path)
    assert res["plugins"] == {}
    errs = "\n".join(res["errors"])
    for needle in ("invalid name", "unknown kind", "invalid version", "unsupported api_version",
                   "invalid entry", "entry not found", "bad field"):
        assert needle in errs, needle


def test_import_errors_and_plugin_object_checks(tmp_path):
    _plugin(tmp_path, "boom", name="boom-1", code="raise RuntimeError('bad init')\n")
    _plugin(tmp_path, "none", name="no-plugin", code="X = 1\n")
    _plugin(tmp_path, "mis", name="mis-1", kind="tool", code="class P:\n    kind = 'exporter'\nPLUGIN = P()\n")
    res = load_plugins(tmp_path)
    assert res["plugins"] == {}
    errs = "\n".join(res["errors"])
    assert "import error: RuntimeError: bad init" in errs
    assert "no PLUGIN object" in errs and "PLUGIN.kind mismatch" in errs


def test_duplicate_name_first_wins(tmp_path):
    _plugin(tmp_path, "a-first", name="same-name")
    _plugin(tmp_path, "b-second", name="same-name")
    res = load_plugins(tmp_path)
    assert list(res["plugins"]) == ["same-name"]
    assert res["plugins"]["same-name"]["dir"] == "a-first"
    assert any("duplicate plugin 'same-name'" in e for e in res["errors"])


# ---------------------------------------------------------------- guard / host (B-41)

from terminus.extplugins import (  # noqa: E402
    CORE, FORBIDDEN_MODULES, PluginHost, guard_plugin_dir, load_plugins as _load, resolve_plugins_dir,
)


def test_guard_clean_and_core_import_variants(tmp_path):
    _plugin(tmp_path, "clean", name="clean-1", code="import json\nclass P:\n    kind='exporter'\nPLUGIN=P()\n")
    assert guard_plugin_dir(tmp_path / "clean") == []
    code = "\n".join([
        "import terminus.agent", "from terminus.guardrail import gate",
        "import terminus.trace.sub as t", "from terminus.library import parse_scope", "import json",
    ]) + "\n"
    d = _plugin(tmp_path, "bad", name="bad-1", code=code)
    (d / "sub").mkdir()
    (d / "sub" / "h.py").write_text("from terminus.session import Session\n", encoding="utf-8")
    hits = guard_plugin_dir(d)
    details = {(h["file"], h["detail"]) for h in hits}
    assert ("plugin.py", "terminus.agent") in details and ("plugin.py", "terminus.guardrail") in details
    assert ("plugin.py", "terminus.trace.sub") in details and ("sub/h.py", "terminus.session") in details
    assert len(hits) == 4  # terminus.library and json allowed
    (d / "rel.py").write_text("from .agent import thing\n", encoding="utf-8")
    assert any(h["detail"] == ".agent" for h in guard_plugin_dir(d))
    (d / "broken.py").write_text("def (:\n", encoding="utf-8")
    assert any(h["code"] == "PARSE_ERROR" for h in guard_plugin_dir(d))
    assert set(CORE) == {"agent", "guardrail", "session", "tool", "trace", "handoff"}
    assert FORBIDDEN_MODULES[0] == "terminus.agent"


def test_guard_runs_before_import_and_blocks_execution(tmp_path):
    marker = tmp_path / "executed.marker"
    code = (
        "from pathlib import Path\n"
        f"Path({str(marker)!r}).write_text('ran')\n"
        "import terminus.agent\n"
        "class P:\n    kind='exporter'\nPLUGIN=P()\n"
    )
    _plugin(tmp_path, "danger", name="danger-1", code=code)
    _plugin(tmp_path, "ok", name="ok-1", kind="tool")
    res = _load(tmp_path)
    assert list(res["plugins"]) == ["ok-1"]
    assert not marker.exists()
    errs = "\n".join(res["errors"])
    assert "CORE_IMPORT" in errs and "terminus.agent" in errs


def test_host_registry_and_path_resolution(tmp_path):
    _plugin(tmp_path, "a", name="clean-1", kind="exporter")
    _plugin(tmp_path, "b", name="bad-1", code="import terminus.agent\nclass P:\n    kind='exporter'\nPLUGIN=P()\n")
    host = PluginHost(tmp_path)
    assert list(host.plugins) == ["clean-1"]
    assert host.get("clean-1")["kind"] == "exporter" and host.get("nope") is None
    assert [m["name"] for m in host.by_kind("exporter")] == ["clean-1"]
    assert host.by_kind("tool") == []
    assert any("CORE_IMPORT" in e for e in host.errors)
    s = host.summary()
    assert s["plugins"] == [{"name": "clean-1", "kind": "exporter", "version": "1.0.0",
                             "api_version": "1", "dir": "a"}]
    assert resolve_plugins_dir(env={"TERMINUS_PLUGINS_PATH": "/x/y"}) == Path("/x/y")
    assert resolve_plugins_dir(root=tmp_path / "h", env={}) == tmp_path / "h" / "plugins_ext"
    assert resolve_plugins_dir(env={"TERMINUS_HOME": str(tmp_path / "h2")}) == tmp_path / "h2" / "plugins_ext"
