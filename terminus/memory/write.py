"""CLI: python -m terminus.memory.write --target MEMORY|USER --add "..." [--patch "old::new"] [--remove "..."]

Same-batch multiple ops = repeat the flags; ops apply in command-line order.
Exit codes: 0 written, 1 rejected (over budget / no target text / op semantics),
2 bad usage (invalid target or op syntax).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ..plugins.skill import PluginCtx
from .plugin import TARGETS, MemOp, MemoryPlugin


class _OpAction(argparse.Action):
    """Collect --add/--patch/--remove into a single ordered ops list."""

    def __call__(self, parser, namespace, values, option_string=None):
        ops = getattr(namespace, "ops", None)
        if ops is None:
            ops = []
            setattr(namespace, "ops", ops)
        dest = self.dest
        if dest == "add":
            if not values:
                parser.error("--add expects non-empty text")
            ops.append(MemOp("add", content=values))
        elif dest == "patch":
            if "::" not in values:
                parser.error(f"--patch expects 'old::new', got {values!r}")
            old, new = values.split("::", 1)
            if not old:
                parser.error("--patch 'old::new' requires non-empty old text")
            ops.append(MemOp("patch", old_text=old, content=new))
        elif dest == "remove":
            if not values:
                parser.error("--remove expects non-empty text")
            ops.append(MemOp("remove", old_text=values))
        else:  # pragma: no cover - defensive
            parser.error(f"unknown op flag: {option_string}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m terminus.memory.write",
        description="Write memory blocks under a hard 2200-char budget (whole batch is atomic).",
    )
    p.add_argument("--target", required=True, help="MEMORY or USER")
    p.add_argument("--root", default=".", help="workspace root containing plugins/memory/ (default: cwd)")
    p.add_argument("--add", dest="add", action=_OpAction, metavar="TEXT", help="append text (repeatable)")
    p.add_argument("--patch", dest="patch", action=_OpAction, metavar="OLD::NEW", help="replace old with new (repeatable)")
    p.add_argument("--remove", dest="remove", action=_OpAction, metavar="TEXT", help="remove text (repeatable)")
    return p


def main(argv=None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse error -> 2, --help -> 0
        return int(exc.code or 0)
    target = args.target
    if target not in TARGETS:
        print(f"error: invalid target {target!r}; expected one of {', '.join(TARGETS)}", file=sys.stderr)
        return 2
    ops: list[MemOp] = getattr(args, "ops", None) or []
    if not ops:
        print("error: no operations given; use --add / --patch / --remove", file=sys.stderr)
        return 2

    plugin = MemoryPlugin()
    plugin.load(PluginCtx(root=Path(args.root)))
    try:
        res = plugin.write(target, ops)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if not res.ok:
        print(f"error: {res.error}", file=sys.stderr)
        print(f"current entries ({target}, chars={len(res.current)}/{res.limit}):", file=sys.stderr)
        print(res.current, file=sys.stderr)
        return 1
    print(f"{target}: ok chars={res.chars}/{res.limit}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
