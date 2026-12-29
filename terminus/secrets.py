"""Terminus 自己的 secret 文件加载（G1 隔离：不读取 hermes 的任何凭据）。

Full notes: docs/modules/secrets.md
"""

from __future__ import annotations

import os
import stat
from pathlib import Path


class SecretFileError(Exception):
    """Secret file exists but is unsafe/unreadable (never echoes secret values)."""


def default_secret_file() -> Path:
    raw = os.environ.get("TERMINUS_SECRETS_FILE")
    if raw and raw.strip():
        return Path(raw.strip()).expanduser()
    return Path.home() / ".config" / "terminus" / "secrets.env"


def parse_env_text(text: str) -> dict:
    out: dict = {}
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        key, val = s.split("=", 1)
        key = key.strip()
        if not key.startswith("TERMINUS_"):
            continue
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        out[key] = val
    return out


def load_terminus_env(path=None, env=None) -> dict:
    """Load TERMINUS_* keys from the secret file into env (setdefault)."""
    target = env if env is not None else os.environ
    p = Path(path) if path is not None else default_secret_file()
    if not p.exists():
        return {}
    try:
        mode = stat.S_IMODE(p.stat().st_mode)
    except OSError as exc:
        raise SecretFileError(f"cannot stat secret file {p}: {exc}") from None
    if mode & 0o077:
        raise SecretFileError(f"secret file {p} is too open ({oct(mode)}); chmod 600 first")
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as exc:
        raise SecretFileError(f"cannot read secret file {p}: {exc}") from None
    values = parse_env_text(text)
    for k, v in values.items():
        target.setdefault(k, v)
    return values
