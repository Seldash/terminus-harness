"""Bench: compare the terminus arm against the mainline arm on one shared suite.

Usage (M2-SPEC §2.4):
  python -m terminus.bench --suite tasks/suite_v1.json --arms terminus,mainline \
      --n 10 --repeat 1 [--provider mock] [--mainline-profile default] \
      [--hermes-bin PATH] [--dry-run] [--out reports/m2-compare.json]

Fence: the bench writes only inside the current work directory
(runs/<task_id>/, logs/, reports/, plugins/skills/skill_index.json).

Arms:
  * terminus -- in-process harness: terminus.run tools + Agent/Trace/Session +
    MockProvider (provider=mock until a real provider exists; the meter then
    records source="mock" and null token counts, never 0).
  * mainline -- builds only: <hermes-bin> -p <profile> -z "<prompt>" --usage-file <path>.
    --dry-run prints the commands for both arms and touches nothing else.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import hashlib
import json
import math
import re
import shlex
import shutil
import statistics
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from .agent import Agent
from .channels.file import FileChannel
from .guardrail import PolicyGuardrail
from .plugins.skill import PluginCtx, SkillPlugin
from .providers.mock import MockProvider
from .providers.openai_compat import OpenAICompatProvider, provider_names
from .run import DeliverTool, ReadFileTool, WriteFileTool
from .session import Session
from .trace import Trace

LAYERS = ("L1", "L2", "L3")
SUITE_LAYOUT = {"L1": 3, "L2": 4, "L3": 3}
SUITE_TOTAL = 10
CHECK_TYPES = ("contains", "regex", "file")
ARM_NAMES = ("terminus", "mainline")
METER_KEYS = ("source", "model", "prompt_tokens", "completion_tokens", "counted_at", "script_sha256")
BENCH_POLICY = {
    "version": 1,
    "deny_by_default": True,
    "allow": {"write": ["logs/", "runs/"], "net": [], "deliver": ["logs/"]},
}
MOCK_NOTE = "terminus arm provider=mock: token counts unavailable -> null (not 0)"


class SuiteError(ValueError):
    """Invalid or unreadable suite file."""


class BenchError(RuntimeError):
    """Missing runtime prerequisite (e.g. hermes binary)."""


def sha256_file(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _script_sha256() -> str:
    """sha256 of the grading script (this file); carried into the meter."""
    return sha256_file(Path(__file__))


# --------------------------------------------------------------------------- suite


def _validate_check(task: dict) -> None:
    tid = str(task.get("id"))
    layer = task.get("layer")
    check = task.get("check")
    if not isinstance(check, dict):
        raise SuiteError(f"task {tid}: 'check' must be an object")
    ctype = check.get("type")
    if ctype not in CHECK_TYPES:
        raise SuiteError(f"task {tid}: unknown check type {ctype!r}; allowed: {list(CHECK_TYPES)}")
    if ctype == "contains":
        text = check.get("text")
        if not isinstance(text, str) or not text:
            raise SuiteError(f"task {tid}: contains check needs non-empty 'text'")
    elif ctype == "regex":
        pattern = check.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise SuiteError(f"task {tid}: regex check needs non-empty 'pattern'")
        try:
            re.compile(pattern)
        except re.error as exc:
            raise SuiteError(f"task {tid}: invalid regex {pattern!r}: {exc}") from exc
    else:  # file
        path = check.get("path")
        contains = check.get("contains")
        pattern = check.get("pattern")
        if not isinstance(path, str) or not path.strip():
            raise SuiteError(f"task {tid}: file check needs a relative 'path'")
        if path.startswith("/") or ".." in Path(path).parts:
            raise SuiteError(f"task {tid}: file check path must stay inside the workspace: {path!r}")
        if pattern is not None:
            if not isinstance(pattern, str) or not pattern:
                raise SuiteError(f"task {tid}: file check 'pattern' must be a non-empty regex")
            try:
                re.compile(pattern)
            except re.error as exc:
                raise SuiteError(f"task {tid}: invalid file regex {pattern!r}: {exc}") from exc
        elif not isinstance(contains, str) or not contains:
            raise SuiteError(f"task {tid}: file check needs non-empty 'contains' or 'pattern'")
    if layer == "L3" and ctype != "file":
        raise SuiteError(f"task {tid}: L3 check must be type 'file'")
    if layer in ("L1", "L2") and ctype == "file":
        raise SuiteError(f"task {tid}: {layer} check must be contains/regex, not 'file'")
    if layer == "L3":
        want = f"runs/{tid}/"
        if not str(check.get("path", "")).startswith(want):
            raise SuiteError(f"task {tid}: L3 artifact path must start with {want!r}")


def validate_suite(tasks: list) -> None:
    """Enforce the M2-SPEC suite_v1 shape: 10 tasks, L1 3 / L2 4 / L3 3, judgeable checks."""
    if not isinstance(tasks, list) or not tasks:
        raise SuiteError("suite needs a non-empty 'tasks' list")
    if len(tasks) != SUITE_TOTAL:
        raise SuiteError(f"suite needs exactly {SUITE_TOTAL} tasks, got {len(tasks)}")
    seen_ids: set[str] = set()
    counts = {layer: 0 for layer in LAYERS}
    l2_skills: list[str] = []
    for task in tasks:
        if not isinstance(task, dict):
            raise SuiteError("each task must be a JSON object")
        for key in ("id", "layer", "prompt", "check"):
            if key not in task:
                raise SuiteError(f"task missing required field {key!r}: {task!r}")
        tid = task["id"]
        if not isinstance(tid, str) or not tid.strip():
            raise SuiteError(f"task id must be a non-empty string: {tid!r}")
        if tid in seen_ids:
            raise SuiteError(f"duplicate task id: {tid!r}")
        seen_ids.add(tid)
        layer = task["layer"]
        if layer not in LAYERS:
            raise SuiteError(f"task {tid}: unknown layer {layer!r}; allowed: {list(LAYERS)}")
        counts[layer] += 1
        if not isinstance(task["prompt"], str) or not task["prompt"].strip():
            raise SuiteError(f"task {tid}: prompt must be a non-empty string")
        _validate_check(task)
        skill = task.get("skill")
        if layer == "L2":
            if not isinstance(skill, str) or not skill.strip():
                raise SuiteError(f"task {tid}: L2 task needs a 'skill' name")
            l2_skills.append(skill)
        elif skill is not None and not isinstance(skill, str):
            raise SuiteError(f"task {tid}: 'skill' must be a string when present")
    for layer, want in SUITE_LAYOUT.items():
        if counts[layer] != want:
            raise SuiteError(f"suite layer layout mismatch: {layer} needs {want}, got {counts[layer]}")
    if len(set(l2_skills)) != len(l2_skills):
        raise SuiteError(f"L2 tasks must each use a distinct skill, got {l2_skills}")


def load_suite(path: str | Path) -> list[dict]:
    p = Path(path)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except OSError as exc:
        raise SuiteError(f"suite unreadable: {p}: {exc}") from exc
    except ValueError as exc:
        raise SuiteError(f"suite is not valid JSON: {p}: {exc}") from exc
    tasks = raw.get("tasks") if isinstance(raw, dict) else raw
    if not isinstance(tasks, list):
        raise SuiteError(f"suite needs a 'tasks' list: {p}")
    validate_suite(tasks)
    return tasks


# --------------------------------------------------------------------------- grading


def grade_check(check: dict, root: str | Path, answer: str) -> bool:
    """Judge one task result: contains/regex on the answer, file on disk."""
    ctype = check.get("type")
    text = answer or ""
    if ctype == "contains":
        return str(check.get("text")) in text
    if ctype == "regex":
        try:
            return re.search(str(check.get("pattern")), text.strip()) is not None
        except re.error:
            return False
    if ctype == "file":
        p = Path(root) / str(check.get("path"))
        if not p.is_file():
            return False
        try:
            body = p.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return False
        pattern = check.get("pattern")
        if pattern is not None:
            return re.search(str(pattern), body.strip()) is not None
        return str(check.get("contains")) in body
    return False


# --------------------------------------------------------------------------- mock scripts


def _solve_l1(prompt: str) -> str:
    """Deterministic mock solver for L1 prompts (pure text, no tools)."""
    m = re.search(r"把字符串\s+(\S+?)\s*逐字符反转", prompt)
    if m:
        return m.group(1)[::-1]
    m = re.search(r"统计子串\s+'([^']+)'\s*在字符串\s+'([^']+)'\s*中出现的次数", prompt)
    if m:
        return str(m.group(2).count(m.group(1)))
    m = re.search(r"统计字符串\s+'([^']+)'\s*的字符数", prompt)
    if m:
        return str(len(m.group(1)))
    return ""


def _solve_l2(skill: str, body: str) -> str:
    """Deterministic mock solver for L2: answer is extracted from the skill body."""
    if skill == "memory-drill":
        m = re.search(r"(\d+)\s+characters per block", body)
        return m.group(1) if m else ""
    if skill == "trace-inspect":
        return "skill.load" if re.search(r"skill\.load", body) else ""
    if skill == "sandbox-audit":
        line = next((ln for ln in body.splitlines() if "gitignored" in ln), "")
        names = sorted({t.rstrip("/") for t in re.findall(r"`([A-Za-z0-9_-]+/)`", line)})
        return ",".join(names)
    if skill == "skill-authoring-guide":
        m = re.search(r"under\s+(\d+)\s+characters", body)
        return m.group(1) if m else ""
    return ""


# L3 mock plans: >=2 tool calls (write / read-back) then a final answer.
_L3_PLANS: dict[str, list[dict]] = {
    "l3-write-readback-01": [
        {"content": "writing notes.txt", "tool_call": {"name": "write_file", "args": {
            "path": "runs/l3-write-readback-01/notes.txt", "content": "layer=L3\nchecks=2\n"}}},
        {"content": "reading notes.txt back", "tool_call": {"name": "read_file", "args": {
            "path": "runs/l3-write-readback-01/notes.txt"}}},
        {"content": "writing line count", "tool_call": {"name": "write_file", "args": {
            "path": "runs/l3-write-readback-01/lines.txt", "content": "2"}}},
        {"content": "done"},
    ],
    "l3-multi-artifact-02": [
        {"content": "writing a.txt", "tool_call": {"name": "write_file", "args": {
            "path": "runs/l3-multi-artifact-02/a.txt", "content": "alpha"}}},
        {"content": "writing b.txt", "tool_call": {"name": "write_file", "args": {
            "path": "runs/l3-multi-artifact-02/b.txt", "content": "beta"}}},
        {"content": "reading a.txt", "tool_call": {"name": "read_file", "args": {
            "path": "runs/l3-multi-artifact-02/a.txt"}}},
        {"content": "reading b.txt", "tool_call": {"name": "read_file", "args": {
            "path": "runs/l3-multi-artifact-02/b.txt"}}},
        {"content": "writing joined.txt", "tool_call": {"name": "write_file", "args": {
            "path": "runs/l3-multi-artifact-02/joined.txt", "content": "alpha|beta"}}},
        {"content": "done"},
    ],
    "l3-copy-count-03": [
        {"content": "writing src.txt", "tool_call": {"name": "write_file", "args": {
            "path": "runs/l3-copy-count-03/src.txt", "content": "one\ntwo\nthree\n"}}},
        {"content": "reading src.txt", "tool_call": {"name": "read_file", "args": {
            "path": "runs/l3-copy-count-03/src.txt"}}},
        {"content": "writing count.txt", "tool_call": {"name": "write_file", "args": {
            "path": "runs/l3-copy-count-03/count.txt", "content": "lines=3"}}},
        {"content": "done"},
    ],
}


def mock_steps(task: dict, body: str = "") -> list[dict]:
    layer = task.get("layer")
    if layer == "L1":
        return [{"content": _solve_l1(str(task.get("prompt") or ""))}]
    if layer == "L2":
        return [{"content": _solve_l2(str(task.get("skill") or ""), body)}]
    plan = _L3_PLANS.get(str(task.get("id")))
    return copy.deepcopy(plan) if plan else [{"content": ""}]


# --------------------------------------------------------------------------- terminus arm


def _final_answer(session: Session) -> str:
    for turn in reversed(session.turns):
        if turn.role == "assistant":
            return str(turn.content or "")
    return ""


def run_terminus_task(task: dict, root: str | Path, repeat: int = 1, provider: str = "mock") -> tuple[dict, dict]:
    """Run one task in-process through terminus.run tools + Agent, graded by its check."""
    if provider not in ("mock", *provider_names()):
        raise BenchError(f"unknown provider: {provider!r} (allowed: mock, {', '.join(provider_names())})")
    if Path(root).resolve() != Path.cwd().resolve():
        raise BenchError("terminus arm resolves relative paths from cwd; run with root == cwd")
    root = Path(root)
    task_dir = root / "runs" / task["id"]
    task_dir.mkdir(parents=True, exist_ok=True)
    trace = Trace()
    session = Session(id=f"bench-{task['id']}-r{repeat}")
    body = ""
    if task["layer"] == "L2":
        plugin = SkillPlugin()
        ctx = PluginCtx(root=root, session=session, trace=trace)
        plugin.load(ctx)
        name = str(task.get("skill") or "")
        if name not in {e["name"] for e in plugin.index()}:
            raise SuiteError(f"task {task['id']}: skill {name!r} not found under plugins/skills")
        body = plugin.read_body(name, ctx)  # records exactly 1 skill.load event
    steps = mock_steps(task, body)
    (task_dir / f"task-r{repeat}.json").write_text(
        json.dumps({"name": task["id"], "prompt": task["prompt"], "steps": steps}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    model_obj = MockProvider(steps=steps) if provider == "mock" else OpenAICompatProvider.from_env(provider)
    agent = Agent(
        name="terminus-bench",
        instructions=(
            "Terminus bench sandbox agent. If the task asks only for an answer (no file creation), "
            "reply with the answer text directly and DO NOT call any tool. "
            "Follow the requested output format exactly."
        ),
        model=model_obj,
        tools=[ReadFileTool(), WriteFileTool(), DeliverTool(FileChannel(root=root / "logs"))],
        guardrails=[PolicyGuardrail(policy=copy.deepcopy(BENCH_POLICY))],
        handoffs=[],
    )
    user_input = str(task["prompt"])
    if provider != "mock" and task.get("layer") == "L2" and body:
        user_input = f"{user_input}\n\n[skill:{task.get('skill')}]\n{body}"
    result = asyncio.run(agent.run(user_input, session, trace))

    trace_path = task_dir / f"trace-r{repeat}.jsonl"
    trace.flush(trace_path)
    answer = _final_answer(session)
    (task_dir / f"answer-r{repeat}.txt").write_text(answer, encoding="utf-8")

    skill_loads = len(trace.find(kind="skill.load"))
    check_ok = grade_check(task["check"], root, answer)
    skill_ok = True if task["layer"] != "L2" else skill_loads == 1
    passed = bool(result.exit == 0 and check_ok and skill_ok)
    (task_dir / f"result-r{repeat}.json").write_text(
        json.dumps(
            {
                "task_id": task["id"],
                "repeat": repeat,
                "layer": task["layer"],
                "exit": int(result.exit),
                "check_ok": bool(check_ok),
                "skill_loads": skill_loads,
                "passed": 1 if passed else 0,
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    entry = {
        "task_id": task["id"],
        "repeat": repeat,
        "passed": 1 if passed else 0,
        "tokens": None,  # mock provider: unknown, never 0
        "human_interventions": 0,
    }
    if provider != "mock":
        ut = getattr(model_obj, "usage_total", None) or {}
        pt, ct = int(ut.get("prompt_tokens") or 0), int(ut.get("completion_tokens") or 0)
        entry["tokens"] = (pt + ct) if (pt or ct) else None
        return entry, {"prompt_tokens": pt or None, "completion_tokens": ct or None}
    return entry, {"prompt_tokens": None, "completion_tokens": None}


# --------------------------------------------------------------------------- mainline arm


def resolve_hermes_bin(explicit: str | None = None, *, dry_run: bool = False) -> str:
    if explicit:
        return str(explicit)
    found = shutil.which("hermes")
    if found:
        return found
    if dry_run:
        return "hermes"
    raise BenchError("hermes binary not found on PATH; pass --hermes-bin PATH")


def usage_file_path(root: str | Path, task_id: str, repeat: int = 1) -> Path:
    return Path(root) / "runs" / task_id / f"usage-r{repeat}.json"


def build_mainline_cmd(hermes_bin: str, profile: str, prompt: str, usage_file: str | Path) -> list[str]:
    """Exact mainline invocation: <hermes-bin> -p <profile> -z "<prompt>" --usage-file <path>."""
    return [str(hermes_bin), "-p", str(profile), "-z", str(prompt), "--usage-file", str(usage_file)]


def build_terminus_cmd(task: dict, root: str | Path, repeat: int, provider: str) -> list[str]:
    """Display form of the terminus arm (bench executes the same task in-process)."""
    task_file = Path(root) / "runs" / task["id"] / f"task-r{repeat}.json"
    return [sys.executable, "-m", "terminus.run", "--task", task_file.as_posix(), "--provider", provider, "--channel", "file"]


def run_mainline_task(
    task: dict, root: str | Path, repeat: int, hermes_bin: str, profile: str, timeout: int = 600
) -> tuple[dict, dict]:
    """Execute the mainline one-shot command and grade it (only called when not --dry-run)."""
    root = Path(root)
    usage = usage_file_path(root, task["id"], repeat)
    usage.parent.mkdir(parents=True, exist_ok=True)
    if usage.exists():
        usage.unlink()  # stale usage file must not be read as this run's meter
    cmd = build_mainline_cmd(hermes_bin, profile, str(task["prompt"]), usage)
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    answer = proc.stdout or ""
    prompt_tokens = completion_tokens = tokens = None
    if usage.is_file():
        try:
            data = json.loads(usage.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        pin, pout = data.get("input_tokens"), data.get("output_tokens")
        if isinstance(pin, int) and isinstance(pout, int):
            prompt_tokens, completion_tokens = pin, pout
            tokens = pin + pout
    check_ok = grade_check(task["check"], root, answer)
    passed = bool(proc.returncode == 0 and check_ok)
    entry = {
        "task_id": task["id"],
        "repeat": repeat,
        "passed": 1 if passed else 0,
        "tokens": tokens,
        "human_interventions": 0 if proc.returncode == 0 else 1,
    }
    return entry, {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens}


# --------------------------------------------------------------------------- report


def wilson_ci95(successes: int, n: int):
    """Wilson score 95% CI for a binomial proportion (n=0 -> None)."""
    if n <= 0:
        return None
    z = 1.959963984540054
    p = successes / n
    denom = 1.0 + z * z / n
    centre = (p + z * z / (2.0 * n)) / denom
    half = z * math.sqrt((p * (1.0 - p) + z * z / (4.0 * n)) / n) / denom
    return [round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4)]


def summarize(entries: list[dict]) -> dict:
    """Arm summary: success_rate + Wilson ci95, tokens_median, human_interventions,
    n / repeat / 离散度（task pass rate 的 range 与 stdev，repeat 级成功率）。"""
    if not entries:
        return {"n": 0, "repeat": 0, "success_rate": None, "tokens_median": None,
                "human_interventions": None, "ci95": None, "dispersion": None, "repeat_success_rates": {}}
    n = len(entries)
    successes = sum(int(e.get("passed") or 0) for e in entries)
    success_rate = round(successes / n, 4)
    toks = [e["tokens"] for e in entries if isinstance(e.get("tokens"), (int, float)) and not isinstance(e.get("tokens"), bool)]
    median = statistics.median(toks) if toks else None
    if isinstance(median, float) and median.is_integer():
        median = int(median)
    interventions = sum(int(e.get("human_interventions") or 0) for e in entries)
    repeats = sorted({e["repeat"] for e in entries if isinstance(e.get("repeat"), int)})
    by_task: dict = {}
    per_rep: dict = {}
    for e in entries:
        by_task.setdefault(e.get("task_id"), []).append(int(e.get("passed") or 0))
        if isinstance(e.get("repeat"), int):
            per_rep.setdefault(e["repeat"], []).append(int(e.get("passed") or 0))
    task_rates = [sum(v) / len(v) for v in by_task.values() if v]
    disp = {
        "range": round(max(task_rates) - min(task_rates), 4) if task_rates else None,
        "stdev": round(statistics.pstdev(task_rates), 4) if len(task_rates) > 1 else 0.0,
        "note": "dispersion is across-task pass-rate range/stdev",
    }
    repeat_rates = {str(k): round(sum(v) / len(v), 4) for k, v in sorted(per_rep.items())}
    return {
        "n": n,
        "repeat": max(repeats) if repeats else 0,
        "n_success": successes,
        "success_rate": success_rate,
        "ci95": wilson_ci95(successes, n),
        "tokens_median": median,
        "human_interventions": interventions,
        "dispersion": disp,
        "repeat_success_rates": repeat_rates,
    }


def build_meter(
    suite_path: str | Path,
    provider: str,
    prompt_tokens: int | None = None,
    completion_tokens: int | None = None,
    note: str = "",
) -> dict:
    """Meter with the six fixed keys; token counts are null (never 0) when unavailable."""
    notes = [note] if note else []
    if prompt_tokens is None and completion_tokens is None:
        source = "mock" if provider == "mock" else provider
        model = "mock" if provider == "mock" else "unknown"
        notes.append(MOCK_NOTE if provider == "mock" else "token counts unavailable -> null (not 0)")
    else:
        source = "usage-file" + ("+mock" if provider == "mock" else "")
        model = "per-usage-file"
        if provider == "mock":
            notes.append(MOCK_NOTE)
    meter = {
        "source": source,
        "model": model,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "counted_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "script_sha256": _script_sha256(),
        "suite_sha256": sha256_file(suite_path),
    }
    if notes:
        meter["note"] = "; ".join(notes)
    return meter


# --------------------------------------------------------------------------- CLI


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="terminus.bench")
    ap.add_argument("--suite", default="tasks/suite_v1.json")
    ap.add_argument("--arms", default="terminus,mainline")
    ap.add_argument("--n", type=int, default=10)
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--provider", default="mock")
    ap.add_argument("--mainline-profile", default="default")
    ap.add_argument("--hermes-bin", default=None)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--out", default="reports/m2-compare.json")
    ns = ap.parse_args(argv)

    arms = [a.strip() for a in ns.arms.split(",") if a.strip()]
    if not arms or any(a not in ARM_NAMES for a in arms):
        print(f"unknown arm(s) in --arms {ns.arms!r}; choose from {', '.join(ARM_NAMES)}", file=sys.stderr)
        return 2
    if ns.n < 1:
        print(f"--n must be >= 1, got {ns.n}", file=sys.stderr)
        return 2
    if ns.repeat < 1:
        print(f"--repeat must be >= 1, got {ns.repeat}", file=sys.stderr)
        return 2
    if ns.provider not in ("mock", *provider_names()):
        print(f"unknown provider: {ns.provider!r} (allowed: mock, {', '.join(provider_names())})", file=sys.stderr)
        return 2
    try:
        tasks = load_suite(ns.suite)
    except SuiteError as exc:
        print(f"suite error: {exc}", file=sys.stderr)
        return 2
    if len(tasks) > ns.n:
        tasks = tasks[: ns.n]
    root = Path.cwd()
    try:
        hermes_bin = resolve_hermes_bin(ns.hermes_bin, dry_run=ns.dry_run) if "mainline" in arms else None
    except BenchError as exc:
        print(f"mainline error: {exc}", file=sys.stderr)
        return 2

    if ns.dry_run:
        for arm in arms:
            for task in tasks:
                for rep in range(1, ns.repeat + 1):
                    if arm == "terminus":
                        cmd = build_terminus_cmd(task, root, rep, ns.provider)
                    else:
                        cmd = build_mainline_cmd(
                            str(hermes_bin), ns.mainline_profile, str(task["prompt"]), usage_file_path(root, task["id"], rep)
                        )
                    print(f"{arm}: {shlex.join(cmd)}")
        return 0

    report: dict = {"meter": {}, "arms": {arm: [] for arm in arms}, "summary": {}}
    totals = {"prompt_tokens": 0, "completion_tokens": 0, "have": False}
    for arm in arms:
        for task in tasks:
            for rep in range(1, ns.repeat + 1):
                try:
                    if arm == "terminus":
                        entry, usage = run_terminus_task(task, root, rep, provider=ns.provider)
                    else:
                        entry, usage = run_mainline_task(task, root, rep, str(hermes_bin), ns.mainline_profile)
                except (SuiteError, BenchError) as exc:
                    print(f"{arm} error: {exc}", file=sys.stderr)
                    return 2
                report["arms"][arm].append(entry)
                if isinstance(usage.get("prompt_tokens"), int) and isinstance(usage.get("completion_tokens"), int):
                    totals["prompt_tokens"] += usage["prompt_tokens"]
                    totals["completion_tokens"] += usage["completion_tokens"]
                    totals["have"] = True
        report["summary"][arm] = summarize(report["arms"][arm])

    report["meter"] = build_meter(
        ns.suite,
        ns.provider,
        prompt_tokens=totals["prompt_tokens"] if totals["have"] else None,
        completion_tokens=totals["completion_tokens"] if totals["have"] else None,
    )
    out = Path(ns.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"report: {out} arms={','.join(arms)} tasks={len(tasks)} repeat={ns.repeat}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
