"""状态目录解析（隔离产品状态；默认保持沙箱行为）。

Full notes: docs/modules/paths.md
"""

from __future__ import annotations

import os
from pathlib import Path


def state_root() -> Path:
    raw = os.environ.get("TERMINUS_HOME")
    if raw and raw.strip():
        return Path(raw.strip()).expanduser()
    return Path.cwd()


def default_xdg_state_dir() -> Path:
    """推荐给产品部署 / init 用的 XDG 状态目录（不自动生效，需显式设 TERMINUS_HOME）。"""
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base).expanduser() / "terminus"


def logs_dir(root: Path | None = None) -> Path:
    return (root or state_root()) / "logs"


def traces_dir(root: Path | None = None) -> Path:
    return (root or state_root()) / "traces"
