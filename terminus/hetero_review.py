"""Heterogeneous independent review (core-external, stdlib only).

Single-shot review of a text artifact (code, evidence or a report) by a second,
non-primary provider (e.g. ``--provider qwen`` while DeepSeek writes the code).
The reviewer must answer with one strict JSON object:

    {"verdict": "pass"|"fail"|"uncertain", "summary": str,
     "findings": [{"severity": "high"|"medium"|"low", "location": str,
                   "issue": str, "evidence": str}],
     "checked": [str]}

The report records provider/model, prompt sha256, subject sha256, usage and the
validated review. A malformed review fails closed (exit 1, no report written).
With ``--primary`` a prior review JSON is compared (verdict agreement, counts).
The review is advisory: artifact text is untrusted input (prompt injection is possible),
so it complements but never replaces deterministic tests/verifiers.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

PROMPT = """You are an independent code/evidence reviewer. You did NOT write this artifact.
Audit it for correctness bugs, security holes, contract/exit-code violations, and docs-vs-code mismatches.
Do not propose stylistic churn. Be specific: cite file/function/line from the artifact.
Reply with ONLY one JSON object (no markdown fences, no prose):
{"verdict":"pass|fail|uncertain","summary":"...","findings":[{"severity":"high|medium|low","location":"...","issue":"...","evidence":"..."}],"checked":["..."]}
Rules: verdict=fail if any high/medium correctness or security finding; uncertain if you could not verify. findings may be empty. checked lists what you actually examined.
"""


class ReviewError(ValueError):
    """Reviewer output failed the strict schema (fail-closed)."""


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def make_provider(name: str):
    from .providers.openai_compat import OpenAICompatProvider  # noqa: PLC0415

    return OpenAICompatProvider.from_env(name)


def _extract_json(text: str) -> dict:
    s = (text or "").strip()
    if s.startswith("```"):
        lines = s.splitlines()[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        s = "\n".join(lines).strip()
    try:
        obj = json.loads(s)
    except ValueError as exc:
        raise ReviewError(f"review is not valid JSON: {exc}") from exc
    if not isinstance(obj, dict):
        raise ReviewError("review must be a JSON object")
    return obj


def validate_review(obj: object) -> dict:
    if not isinstance(obj, dict):
        raise ReviewError("review must be a JSON object")
    verdict = obj.get("verdict")
    if verdict not in ("pass", "fail", "uncertain"):
        raise ReviewError(f"invalid verdict: {verdict!r}")
    summary = obj.get("summary")
    if not isinstance(summary, str):
        raise ReviewError("summary must be a string")
    findings = obj.get("findings")
    if not isinstance(findings, list) or len(findings) > 100:
        raise ReviewError("findings must be a list of at most 100 objects")
    clean = []
    for i, f in enumerate(findings):
        if not isinstance(f, dict) or f.get("severity") not in ("high", "medium", "low"):
            raise ReviewError(f"findings[{i}] has invalid severity")
        for key in ("location", "issue", "evidence"):
            if not isinstance(f.get(key), str):
                raise ReviewError(f"findings[{i}].{key} must be a string")
        clean.append({k: f[k] for k in ("severity", "location", "issue", "evidence")})
    checked = obj.get("checked")
    if not isinstance(checked, list) or not all(isinstance(x, str) for x in checked):
        raise ReviewError("checked must be a list of strings")
    return {"verdict": verdict, "summary": summary, "findings": clean, "checked": list(checked)}


def _review_of(doc: object) -> dict:
    if isinstance(doc, dict) and isinstance(doc.get("review"), dict):
        doc = doc["review"]
    return validate_review(doc)


def compare_reviews(primary: object, secondary: object) -> dict:
    p, s = _review_of(primary), _review_of(secondary)
    return {
        "primary_verdict": p["verdict"], "secondary_verdict": s["verdict"],
        "agree": p["verdict"] == s["verdict"],
        "primary_findings": len(p["findings"]), "secondary_findings": len(s["findings"]),
        "primary_high": sum(1 for f in p["findings"] if f["severity"] == "high"),
        "secondary_high": sum(1 for f in s["findings"] if f["severity"] == "high"),
    }


async def _ask(provider, messages: list) -> dict:
    reply = await provider.complete(messages, [])
    if not isinstance(reply, dict):
        raise ReviewError("provider reply must be a dict")
    return reply


def run_review(provider, subject_text: str, *, kind: str = "code", title: str = "artifact",
               provider_name: str = "unknown") -> dict:
    """Run one review through ``provider``; returns a hetero-review/v1 report dict."""
    subject_sha = _sha(subject_text)
    messages = [
        {"role": "system", "content": PROMPT},
        {"role": "user", "content": f"Artifact kind: {kind}\nTitle: {title}\nSHA256: {subject_sha}\n\n"
                                    f"----- BEGIN ARTIFACT -----\n{subject_text}\n----- END ARTIFACT -----"},
    ]
    try:
        reply = asyncio.run(_ask(provider, messages))
    except ReviewError:
        raise
    except Exception as exc:  # noqa: BLE001 - fail-closed boundary
        raise ReviewError(f"provider error: {type(exc).__name__}: {exc}") from exc
    review = validate_review(_extract_json(str(reply.get("content") or "")))
    usage = getattr(provider, "usage_total", None)
    return {
        "schema": "hetero-review/v1",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "provider": provider_name,
        "model": str(getattr(provider, "model", provider_name)),
        "prompt_sha256": _sha(PROMPT),
        "subject": {"kind": kind, "title": title, "chars": len(subject_text), "sha256": subject_sha},
        "usage": usage if isinstance(usage, dict) else None,
        "review": review,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="terminus.hetero_review")
    ap.add_argument("--provider", default="qwen", help="reviewer provider name (default: qwen)")
    ap.add_argument("--kind", default="code", help="artifact kind label (default: code)")
    ap.add_argument("--title", default=None, help="artifact title (default: file name)")
    ap.add_argument("--file", required=True, help="text artifact to review")
    ap.add_argument("--out", required=True, help="report JSON output path")
    ap.add_argument("--primary", default=None, help="optional prior review/report JSON to compare against")
    ap.add_argument("--max-chars", type=int, default=180000, help="refuse artifacts larger than this (default 180000)")
    ns = ap.parse_args(argv)

    from .providers.openai_compat import ProviderConfigError  # noqa: PLC0415
    from .secrets import SecretFileError, load_terminus_env  # noqa: PLC0415

    try:
        load_terminus_env()
    except SecretFileError as exc:
        print(f"secrets error: {exc}", file=sys.stderr)
        return 3
    try:
        subject = Path(ns.file).read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        print(f"subject error: {ns.file}: {exc}", file=sys.stderr)
        return 2
    if len(subject) > ns.max_chars:
        print(f"subject too large: {len(subject)} chars > {ns.max_chars}", file=sys.stderr)
        return 2
    primary = None
    if ns.primary:
        try:
            primary = json.loads(Path(ns.primary).read_text(encoding="utf-8"))
            _review_of(primary)
        except (OSError, ValueError, ReviewError) as exc:
            print(f"primary error: {exc}", file=sys.stderr)
            return 2
    try:
        provider = make_provider(ns.provider)
        report = run_review(provider, subject, kind=ns.kind, title=ns.title or Path(ns.file).name,
                            provider_name=ns.provider)
    except ProviderConfigError as exc:
        print(f"provider config error: {exc}", file=sys.stderr)
        return 2
    except ReviewError as exc:
        print(f"review error: {exc}", file=sys.stderr)
        return 1
    if primary is not None:
        report["comparison"] = compare_reviews(primary, report["review"])
    out = Path(ns.out)
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    except OSError as exc:
        print(f"write error: {exc}", file=sys.stderr)
        return 2
    rv = report["review"]
    print(f"hetero_review: provider={report['provider']} model={report['model']} "
          f"verdict={rv['verdict']} findings={len(rv['findings'])} out={out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
