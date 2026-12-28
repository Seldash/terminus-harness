"""S6 tests: MemoryPlugin + memory write CLI (M2-SPEC §2.2, plan v1.1 §3.2)."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

from terminus.memory.plugin import MemOp, MemoryPlugin, WriteResult
from terminus.memory import write as write_cli
from terminus.plugins.skill import PluginCtx

ROOT = Path(__file__).resolve().parents[2]
PRE_MEMORY = "# MEMORY\n- fact one\n- fact two\n"
PRE_USER = "# USER\n- user likes plain text\n"


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    m = tmp_path / "plugins" / "memory"
    m.mkdir(parents=True)
    (m / "MEMORY.md").write_text(PRE_MEMORY, encoding="utf-8")
    (m / "USER.md").write_text(PRE_USER, encoding="utf-8")
    return tmp_path


def _mem_path(root: Path) -> Path:
    return root / "plugins" / "memory" / "MEMORY.md"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _plugin(root: Path) -> MemoryPlugin:
    p = MemoryPlugin()
    p.load(PluginCtx(root=root))
    return p


def _cli(root: Path, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    return subprocess.run(
        [sys.executable, "-m", "terminus.memory.write", "--root", str(root), *args],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_kind_budget_and_health(root):
    plugin = _plugin(root)
    assert plugin.kind == "memory"
    assert plugin.budget == 2200
    health = plugin.health()
    assert health["ok"] is True
    assert health["count"] == 2
    assert health["errors"] == []


def test_add_appends_and_updates_file(root):
    plugin = _plugin(root)
    res = plugin.write("MEMORY", [MemOp("add", content="- new fact")])
    expected = PRE_MEMORY + "- new fact\n"
    assert isinstance(res, WriteResult)
    assert res.ok is True
    assert res.limit == 2200
    assert res.chars == len(expected)
    assert res.current == expected
    assert res.error == ""
    assert _mem_path(root).read_text(encoding="utf-8") == expected
    assert (root / "plugins" / "memory" / "USER.md").read_text(encoding="utf-8") == PRE_USER


def test_patch_replaces(root):
    plugin = _plugin(root)
    res = plugin.write("MEMORY", [MemOp("patch", old_text="- fact one", content="- fact ONE")])
    assert res.ok is True
    assert _mem_path(root).read_text(encoding="utf-8") == "# MEMORY\n- fact ONE\n- fact two\n"


def test_remove(root):
    plugin = _plugin(root)
    res = plugin.write("MEMORY", [MemOp("remove", old_text="- fact two\n")])
    assert res.ok is True
    assert _mem_path(root).read_text(encoding="utf-8") == "# MEMORY\n- fact one\n"


def test_over_budget_rejects_whole_batch_sha_unchanged(root):
    plugin = _plugin(root)
    before = _sha(_mem_path(root))
    res = plugin.write("MEMORY", [MemOp("add", content="x" * 2300)])
    assert res.ok is False
    assert res.limit == 2200
    assert res.chars == len(PRE_MEMORY) + 2300 + 1
    assert res.error and "over budget" in res.error
    assert str(res.chars - 2200) in res.error
    assert res.current == PRE_MEMORY
    assert _sha(_mem_path(root)) == before
    assert not (root / "plugins" / "memory" / ".history").exists()


def test_multi_op_atomic_second_op_over_budget(root):
    plugin = _plugin(root)
    before = _sha(_mem_path(root))
    ops = [MemOp("add", content="- small"), MemOp("add", content="y" * 2300)]
    res = plugin.write("MEMORY", ops)
    assert res.ok is False
    assert "over budget" in res.error
    assert _sha(_mem_path(root)) == before
    assert "- small" not in _mem_path(root).read_text(encoding="utf-8")
    assert res.current == PRE_MEMORY


def test_snapshot_lands_in_history_with_prewrite_text(root):
    plugin = _plugin(root)
    res = plugin.write("MEMORY", [MemOp("add", content="- new fact")])
    assert res.ok is True
    hist = root / "plugins" / "memory" / ".history"
    snaps = sorted(hist.glob("*.md"))
    assert len(snaps) == 1
    assert snaps[0].read_text(encoding="utf-8") == PRE_MEMORY
    assert _mem_path(root).read_text(encoding="utf-8") != PRE_MEMORY
    # second successful write takes a fresh snapshot of the then-current state
    res2 = plugin.write("MEMORY", [MemOp("remove", old_text="- new fact\n")])
    assert res2.ok is True
    snaps2 = sorted(hist.glob("*.md"))
    assert len(snaps2) == 2
    assert {s.read_text(encoding="utf-8") for s in snaps2} == {
        PRE_MEMORY,
        PRE_MEMORY + "- new fact\n",
    }


def test_patch_missing_text_rejected(root):
    plugin = _plugin(root)
    before = _sha(_mem_path(root))
    res = plugin.write("MEMORY", [MemOp("patch", old_text="no such text", content="x")])
    assert res.ok is False
    assert "not found" in res.error
    assert _sha(_mem_path(root)) == before


def test_invalid_target_and_op_raise_value_error(root):
    plugin = _plugin(root)
    with pytest.raises(ValueError):
        plugin.write("OTHER", [MemOp("add", content="x")])
    with pytest.raises(ValueError):
        plugin.write("MEMORY", [MemOp("bogus", content="x")])
    with pytest.raises(ValueError):
        plugin.write("MEMORY", [MemOp("add", content="")])
    with pytest.raises(ValueError):
        plugin.write("MEMORY", [])


def test_cli_add_ok_exit0(root):
    proc = _cli(root, "--target", "MEMORY", "--add", "cli fact")
    assert proc.returncode == 0, proc.stderr
    assert "chars=" in proc.stdout and "/2200" in proc.stdout
    assert _mem_path(root).read_text(encoding="utf-8") == PRE_MEMORY + "cli fact\n"


def test_cli_over_budget_exit1_sha_unchanged(root):
    before = _sha(_mem_path(root))
    proc = _cli(root, "--target", "MEMORY", "--add", "x" * 2201)
    assert proc.returncode == 1
    assert "over budget" in proc.stderr
    assert "- fact one" in proc.stderr  # echoes current entries
    assert _sha(_mem_path(root)) == before


def test_cli_invalid_target_or_op_exit2(root):
    assert _cli(root, "--target", "OTHER", "--add", "x").returncode == 2
    assert _cli(root, "--target", "MEMORY", "--patch", "no-separator").returncode == 2
    assert _cli(root, "--target", "MEMORY").returncode == 2
    # in-process main() also returns 2 rather than raising
    assert write_cli.main(["--root", str(root), "--target", "OTHER", "--add", "x"]) == 2
