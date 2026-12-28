"""FileChannel: sends messages and artifacts into logs/ only.

No directory is created at construction time; paths are resolved and confined
under ``root`` on every write, and parents are created lazily.
"""

from __future__ import annotations

import json
from pathlib import Path


class FileChannel:
    def __init__(self, root: str | Path = "logs"):
        self.root = Path(root)

    def _resolve(self, rel: str) -> Path:
        base = self.root.resolve()
        p = (base / str(rel)).resolve()
        if p != base and base not in p.parents:
            raise ValueError(f"path escapes channel root: {rel!r}")
        return p

    def send(self, msg: str) -> None:
        p = self._resolve("m1/send.log")
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as fh:
            fh.write(str(msg).rstrip("\n") + "\n")

    def write_artifact(self, name: str, blob: dict) -> Path:
        p = self._resolve(name)
        p.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(blob, sort_keys=True, ensure_ascii=False, indent=2)
        p.write_text(text + "\n", encoding="utf-8")
        return p
