"""Audit export for Terminus: build / verify / prune (stdlib only).

Productised from the B0 prototype (``research/audit_export_proto.py``): an audit
pack is a directory with

  ``manifest.json``
      schema ``terminus-audit-pack/1``; source path/sha256/bytes; ``files[]``
      (path/role/sha256/bytes); ``chain[]`` (seq/action/payload_sha256/prev_hash/
      hash, ``GENESIS`` root); ``seal`` {payload_sha256, chain_head,
      (+ ``hmac_sha256`` when a key was supplied)}; ``retention``
      (R0 raw 90d / R1 ledger 400d / R2 acceptance pack permanent); ``summary``
      extracted from the source report.
  ``files/``
      byte copies of the report plus any existing ``pack_path`` /
      ``acceptance_pack`` JSON refs found in the report.

Seal:
  ``payload_sha256 = sha256(canonical(manifest_without_seal))`` where the chain
  in that body is the chain *before* the trailing ``manifest_sealed`` event.
  With a key, ``hmac_sha256 = HMAC-SHA256(key, canonical({"payload_sha256":
  ..., "chain_head": ...}))``.

Verify rules:
  * every listed file must exist, match sha256 and byte size;
  * chain seq/prev/hash must recompute; seal.chain_head must equal chain head;
    seal.payload_sha256 must equal the recomputed body hash;
  * seal has ``hmac_sha256`` and a key is given -> must match (HMAC compare,
    wrong key fails);
  * seal has ``hmac_sha256`` and no key is given -> structural/integrity checks
    still apply and verification succeeds (authenticity is simply not checked);
  * seal has no ``hmac_sha256`` -> unsigned; a key given is ignored (no problem
    recorded), per Gate B PR-B3 spec.

Prune:
  * ``root/raw/**`` older than 90 days and ``root/ledger/**`` older than 400
    days (file mtime) are candidates; ``root/packs/**`` and everything else is
    never touched; symlinks are never followed or deleted;
  * dry-run by default; ``apply=True`` (CLI ``--apply``) is required to unlink.

The HMAC key is read from env ``TERMINUS_AUDIT_HMAC_KEY`` only by the CLI; it is
never printed or logged. ``build``/``verify`` take it as an explicit argument.

CLI:
  python -m terminus.audit_export build  --report X --out DIR
  python -m terminus.audit_export verify --pack DIR
  python -m terminus.audit_export prune  --root DIR [--now ISO] [--apply]
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA = "terminus-audit-pack/1"
HMAC_ENV = "TERMINUS_AUDIT_HMAC_KEY"
RETENTION = {
    "R0_raw_trace": {"days": 90, "note": "raw trace / jsonl"},
    "R1_daily_ledger": {"days": 400, "note": "daily ledger"},
    "R2_acceptance_pack": {"days": None, "note": "acceptance/audit pack, permanent"},
}
# prune(): directory under root -> retention class + max age in days.
PRUNE_RULES = (
    ("raw", "R0_raw_trace", 90),
    ("ledger", "R1_daily_ledger", 400),
)
PRUNE_PROTECTED = ("packs",)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_file(p: Path) -> str:
    return sha256_bytes(p.read_bytes())


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def chain_hash(prev, seq, action, payload_sha) -> str:
    return sha256_bytes(f"{prev}|{seq}|{action}|{payload_sha}".encode("utf-8"))


def add_event(chain: list, action: str, payload_sha: str) -> None:
    prev = chain[-1]["hash"] if chain else "GENESIS"
    seq = len(chain) + 1
    chain.append(
        {
            "seq": seq,
            "action": action,
            "payload_sha256": payload_sha,
            "prev_hash": prev,
            "hash": chain_hash(prev, seq, action, payload_sha),
        }
    )


def seal_hmac(key: bytes, payload_sha256: str, chain_head: str) -> str:
    """HMAC-SHA256 over the canonical {payload_sha256, chain_head} pair."""
    msg = canonical({"payload_sha256": payload_sha256, "chain_head": chain_head})
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def _extract_refs(report: dict) -> list[Path]:
    """Existing evidence refs in a report (acceptance packs / pack_path)."""
    refs: list[Path] = []

    def walk(x):
        if isinstance(x, dict):
            for k, v in x.items():
                if k in ("pack_path", "acceptance_pack") and isinstance(v, str) and v.endswith(".json"):
                    refs.append(Path(v))
                else:
                    walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(report)
    return refs


def _prepare_out_dir(report_path: Path, out_dir: Path) -> None:
    out_r = out_dir.resolve()
    if out_r == report_path or out_r in report_path.parents:
        raise ValueError("out_dir must not be the source report or one of its parents")
    if out_dir.exists():
        if not out_dir.is_dir():
            raise ValueError(f"out_dir exists and is not a directory: {out_dir}")
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)


def build(report_path: Path, out_dir: Path, hmac_key: bytes | None = None) -> dict:
    """Build an audit pack for ``report_path`` into ``out_dir`` (replaced if present)."""
    report_path = Path(report_path).resolve()
    out_dir = Path(out_dir)
    if not report_path.is_file():
        raise FileNotFoundError(f"report not found: {report_path}")
    src_bytes = report_path.read_bytes()
    report = json.loads(src_bytes.decode("utf-8"))

    _prepare_out_dir(report_path, out_dir)
    files_dir = out_dir / "files"
    files_dir.mkdir()
    chain: list[dict] = []

    src_sha = sha256_bytes(src_bytes)
    add_event(chain, "source_report", src_sha)

    entries = []
    (files_dir / report_path.name).write_bytes(src_bytes)
    entries.append(
        {"path": f"files/{report_path.name}", "role": "report", "sha256": src_sha, "bytes": len(src_bytes)}
    )
    add_event(chain, "file:" + report_path.name, src_sha)

    seen = {str(report_path)}
    for ref in _extract_refs(report):
        ref = ref if ref.is_absolute() else (report_path.parent / ref)
        ref = ref.resolve()
        if str(ref) in seen or not ref.is_file():
            continue
        seen.add(str(ref))
        data = ref.read_bytes()
        h = sha256_bytes(data)
        name = ref.name
        if name == "acceptance_pack.json":
            name = ref.parent.name + "__acceptance_pack.json"
        target = files_dir / name
        n = 1
        while target.exists():
            n += 1
            target = files_dir / f"{name}.{n}"
        target.write_bytes(data)
        entries.append({"path": f"files/{target.name}", "role": "evidence", "sha256": h, "bytes": len(data)})
        add_event(chain, "file:" + target.name, h)

    summary = {}
    for key in ("arms", "criteria_observations", "summary", "budget", "complete", "incomplete", "incomplete_reason"):
        if isinstance(report, dict) and key in report:
            summary[key] = report[key]

    manifest = {
        "schema": SCHEMA,
        "generated_at": _now(),
        "source": {"path": str(report_path), "sha256": src_sha, "bytes": len(src_bytes)},
        "files": entries,
        "chain": chain,
        "retention": {"class": "R2_acceptance_pack", **RETENTION["R2_acceptance_pack"], "policy": RETENTION},
        "summary": summary,
    }
    # Seal: hash of the manifest body (chain as it stands, before manifest_sealed).
    payload_sha = sha256_bytes(canonical(manifest))
    add_event(chain, "manifest_sealed", payload_sha)
    seal = {"algorithm": "sha256", "payload_sha256": payload_sha, "chain_head": chain[-1]["hash"]}
    if hmac_key:
        seal["hmac_sha256"] = seal_hmac(hmac_key, payload_sha, chain[-1]["hash"])
    manifest["seal"] = seal
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, sort_keys=True, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return {
        "ok": True,
        "pack": str(out_dir),
        "files": len(entries),
        "chain_events": len(chain),
        "seal": seal,
        "signed": "hmac_sha256" in seal,
    }


def verify(pack_dir: Path, hmac_key: bytes | None = None) -> tuple[bool, list[str]]:
    """Verify an audit pack's file hashes, chain and seal (optionally its HMAC)."""
    pack_dir = Path(pack_dir)
    problems: list[str] = []
    man_path = pack_dir / "manifest.json"
    if not man_path.is_file():
        return False, ["manifest.json missing"]
    try:
        manifest = json.loads(man_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:  # json.JSONDecodeError is a ValueError
        return False, [f"manifest.json unreadable: {type(exc).__name__}"]
    if not isinstance(manifest, dict):
        return False, ["manifest.json is not an object"]
    if manifest.get("schema") != SCHEMA:
        problems.append(f"schema mismatch: {manifest.get('schema')!r} != {SCHEMA!r}")

    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        problems.append("manifest has no files[]")
        files = []
    for f in files:
        if not isinstance(f, dict) or not isinstance(f.get("path"), str):
            problems.append("malformed file entry")
            continue
        rel = f["path"]
        if Path(rel).is_absolute() or ".." in Path(rel).parts:
            problems.append(f"unsafe file path: {rel}")
            continue
        p = pack_dir / rel
        if not p.is_file():
            problems.append(f"missing file: {rel}")
            continue
        if sha256_file(p) != f.get("sha256"):
            problems.append(f"sha mismatch: {rel}")
        if p.stat().st_size != f.get("bytes"):
            problems.append(f"size mismatch: {rel}")

    chain = manifest.get("chain")
    if not isinstance(chain, list) or not chain:
        problems.append("manifest has no chain[]")
        chain = []
    prev = "GENESIS"
    for i, ev in enumerate(chain, 1):
        if not isinstance(ev, dict):
            problems.append(f"malformed chain entry at {i}")
            break
        if ev.get("seq") != i:
            problems.append(f"chain seq mismatch at {i}")
        if ev.get("prev_hash") != prev:
            problems.append(f"chain prev mismatch at {i}")
        want = chain_hash(prev, ev.get("seq"), ev.get("action"), ev.get("payload_sha256"))
        if ev.get("hash") != want:
            problems.append(f"chain hash mismatch at {i}")
        prev = str(ev.get("hash") or "")

    seal = manifest.get("seal")
    if not isinstance(seal, dict):
        problems.append("seal missing")
        seal = {}
    if chain and seal.get("chain_head") != chain[-1].get("hash"):
        problems.append("seal.chain_head != chain head")

    body = {k: v for k, v in manifest.items() if k != "seal"}
    body_chain = body.get("chain")
    if isinstance(body_chain, list) and body_chain and isinstance(body_chain[-1], dict):
        if body_chain[-1].get("action") == "manifest_sealed":
            body["chain"] = body_chain[:-1]
    if seal.get("payload_sha256") != sha256_bytes(canonical(body)):
        problems.append("seal payload mismatch")

    recorded = seal.get("hmac_sha256")
    if recorded is not None:
        if hmac_key:
            want_hmac = seal_hmac(hmac_key, seal.get("payload_sha256") or "", seal.get("chain_head") or "")
            if not isinstance(recorded, str) or not hmac.compare_digest(recorded, want_hmac):
                problems.append("seal hmac mismatch (wrong key or tampered seal)")
        # No key supplied: authenticity unchecked, integrity checks above stand.
    # No recorded hmac: unsigned pack; a supplied key is ignored (no problem).

    return (len(problems) == 0), problems


def _utcnow(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def prune(root: Path, now: datetime | None = None, apply: bool = False) -> dict:
    """Report (and with ``apply=True`` delete) expired raw/ledger files under ``root``.

    ``root/raw`` (>90d) and ``root/ledger`` (>400d) are candidates by file mtime;
    ``root/packs`` and anything else under ``root`` is never deleted.
    """
    root = Path(root)
    now_dt = _utcnow(now)
    would_delete: list[str] = []
    items: list[dict] = []
    deleted: list[str] = []
    freed = 0
    packs_files = 0

    packs_dir = root / "packs"
    if packs_dir.is_dir():
        packs_files = sum(1 for p in packs_dir.rglob("*") if p.is_file() and not p.is_symlink())

    for subdir, klass, days in PRUNE_RULES:
        base = root / subdir
        if not base.is_dir():
            continue
        cutoff = now_dt.timestamp() - days * 86400
        for p in sorted(base.rglob("*")):
            if p.is_symlink() or not p.is_file():
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            if st.st_mtime >= cutoff:  # exactly `days` old stays
                continue
            rel = p.relative_to(root).as_posix()
            would_delete.append(rel)
            items.append(
                {
                    "path": rel,
                    "class": klass,
                    "age_days": round((now_dt.timestamp() - st.st_mtime) / 86400.0, 2),
                    "bytes": st.st_size,
                }
            )
            if apply:
                try:
                    p.unlink()
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    items[-1]["error"] = f"{type(exc).__name__}: {exc}"
                    continue
                deleted.append(rel)
                freed += st.st_size

    return {
        "ok": True,
        "apply": bool(apply),
        "now": now_dt.isoformat(),
        "would_delete": would_delete,
        "deleted": deleted,
        "freed_bytes": freed,
        "items": items,
        "packs_files": packs_files,
    }


def _key_from_env() -> bytes | None:
    raw = os.environ.get(HMAC_ENV)
    if not raw:
        return None
    return raw.encode("utf-8")


def _parse_iso(s: str) -> datetime:
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="terminus.audit_export", description="Terminus audit pack export (build/verify/prune)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="build an audit pack from a report JSON")
    b.add_argument("--report", required=True)
    b.add_argument("--out", required=True)
    v = sub.add_parser("verify", help="verify an audit pack")
    v.add_argument("--pack", required=True)
    p = sub.add_parser("prune", help="prune expired raw/ledger files (dry-run unless --apply)")
    p.add_argument("--root", required=True)
    p.add_argument("--now", default=None, help="ISO-8601 timestamp to evaluate ages against")
    p.add_argument("--apply", action="store_true", help="actually delete (default: dry-run)")
    ns = ap.parse_args(argv)

    try:
        if ns.cmd == "build":
            res = build(Path(ns.report), Path(ns.out), hmac_key=_key_from_env())
            print(json.dumps(res, ensure_ascii=False))
            return 0
        if ns.cmd == "verify":
            ok, probs = verify(Path(ns.pack), hmac_key=_key_from_env())
            print(json.dumps({"ok": ok, "problems": probs}, ensure_ascii=False))
            return 0 if ok else 1
        res = prune(
            Path(ns.root),
            now=_parse_iso(ns.now) if ns.now else None,
            apply=bool(ns.apply),
        )
        print(json.dumps(res, ensure_ascii=False))
        return 0
    except (OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
