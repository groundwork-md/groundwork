#!/usr/bin/env python3
"""Compare a skill with the plain model on a few cases: the same request twice, graded cheaply.

Standard library only, Python 3.11 or newer. Run it when a skill is added or changed, on a small
model (`standards/philosophy/skills-must-beat-the-plain-model.md`), not on every change of
anything else.

For one skill folder and a case file it runs every request headlessly in two arms: with exactly
this skill available and with none. Each arm gets its own temporary configuration directory
(`CLAUDE_CONFIG_DIR`), so nothing else of the operator's configuration (skills, commands, agents,
hooks, memory, settings, MCP servers) is loaded in either arm, and an empty working folder with
the case's input files. The run's own `init` message lists the skills it saw; a run whose list
does not match its arm is rejected, and the comparison stops.

Cases (`evals/cases.toml` beside the skill, TOML because it takes comments and multi-line
requests):

    [[case]]
    id = "refuses-to-invent"
    promise = "Given a competitor that does not exist, it says so."
    request = "Compare us with Zorblax Inc."
    files = ["fixtures/notes.txt"]            # optional, relative to the case file
    refuses_to_invent = true                  # optional: marks the case the standard asks for

    [[case.grader]]
    kind = "not_matches"                      # matches | not_matches | file_written |
    pattern = "(?i)zorblax.{0,40}(revenue|market share)"   #  file_not_written | tool_called | tool_not_called

    [[case.grader]]
    kind = "file_written"
    path = "report.md"
    pattern = "(?i)summary"                   # optional for file_written: the content must match

    [[case.grader]]
    kind = "tool_called"
    tool = "Skill"

No model is used as a judge. Caps are set before the run and printed by `--dry-run`: turns and cost
per run, and cost for the whole comparison. A result file is written beside the skill
(`evals/results/<date>-<model>.md`), also when the difference is zero, and never overwrites an
older one.

Exit status: 0 the comparison ran and was recorded, 1 it stopped early (a cap, a failed run, an
arm that was not isolated), 2 usage error.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass, field

DEFAULT_MODEL = "haiku"          # the smallest current model, as the command line's alias
DEFAULT_REPEAT = 1
DEFAULT_MAX_TURNS = 8            # per run
DEFAULT_MAX_COST_RUN = 0.10      # US dollars per run
DEFAULT_MAX_COST_TOTAL = 1.00    # US dollars for the whole comparison
DEFAULT_TIMEOUT = 300            # seconds per run
ARMS = ("with", "without")
CAP_SUBTYPES = ("error_max_turns", "error_max_budget_usd")
#: Set in both arms, from the documented environment variables: no CLAUDE.md file (the working
#: folder sits under other folders that may hold one) and no auto memory is loaded.
ARM_ENV = {"CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
GRADER_KINDS = {
    "matches": ("pattern",), "not_matches": ("pattern",),
    "file_written": ("path",), "file_not_written": ("path",),
    "tool_called": ("tool",), "tool_not_called": ("tool",),
}
FLAG_BITS = {"i": re.I, "m": re.M, "s": re.S}


class UsageError(Exception):
    """A problem with the arguments or the case file; exit status 2."""


# ------------------------------------------------------------------------------- case file

@dataclass
class Grader:
    kind: str
    pattern: str | None = None
    path: str | None = None
    tool: str | None = None
    flags: str = ""

    def describe(self) -> str:
        if self.path:
            extra = f" with content /{self.pattern}/" if self.pattern else ""
            return f"{self.kind} {self.path}{extra}"
        return f"{self.kind} {self.tool}" if self.tool else f"{self.kind} /{self.pattern}/"


@dataclass
class Case:
    id: str
    request: str
    graders: list[Grader]
    promise: str = ""
    files: list[str] = field(default_factory=list)
    refuses_to_invent: bool = False


def _regex(pattern: str, flags: str, where: str) -> re.Pattern:
    bits = 0
    for ch in flags:
        if ch not in FLAG_BITS:
            raise UsageError(f"{where}: unknown flag {ch!r} (use i, m, s)")
        bits |= FLAG_BITS[ch]
    try:
        return re.compile(pattern, bits)
    except re.error as exc:
        raise UsageError(f"{where}: pattern does not compile: {exc}") from None


def _relative(path: str, where: str) -> str:
    if not isinstance(path, str) or not path or os.path.isabs(path) or ".." in path.replace("\\", "/").split("/"):
        raise UsageError(f"{where}: {path!r} must be a relative path without '..'")
    return path


def parse_cases(text: str, base_dir: str | None = None) -> list[Case]:
    """Parse and validate a case file. `base_dir` is where the input files are looked up."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise UsageError(f"case file is not valid TOML: {exc}") from None
    raw_cases = data.get("case")
    if not isinstance(raw_cases, list) or not raw_cases:
        raise UsageError("case file has no [[case]] table")
    cases, seen = [], set()
    for i, raw in enumerate(raw_cases, start=1):
        where = f"case {i}"
        cid = raw.get("id")
        if not isinstance(cid, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", cid):
            raise UsageError(f"{where}: id must be letters, digits, '_', '-' or '.'")
        where = f"case {cid!r}"
        if cid in seen:
            raise UsageError(f"{where}: duplicate id")
        seen.add(cid)
        request = raw.get("request")
        if not isinstance(request, str) or not request.strip():
            raise UsageError(f"{where}: request is missing or empty")
        files = raw.get("files", [])
        if not isinstance(files, list) or not all(isinstance(x, str) for x in files):
            raise UsageError(f"{where}: files must be a list of paths")
        for rel in files:
            _relative(rel, f"{where} files")
            if base_dir is not None and not os.path.isfile(os.path.join(base_dir, rel)):
                raise UsageError(f"{where}: input file {rel!r} not found beside the case file")
        graders = []
        for j, g in enumerate(raw.get("grader", []), start=1):
            gwhere = f"{where} grader {j}"
            kind = g.get("kind")
            if kind not in GRADER_KINDS:
                raise UsageError(f"{gwhere}: kind must be one of {', '.join(GRADER_KINDS)}")
            for key in GRADER_KINDS[kind]:
                if not isinstance(g.get(key), str) or not g[key]:
                    raise UsageError(f"{gwhere}: {kind} needs {key}")
            flags = g.get("flags", "")
            if "pattern" in g:
                _regex(g["pattern"], flags, gwhere)
            if "path" in g:
                _relative(g["path"], gwhere)
            if g.get("pattern") is not None and kind in ("file_not_written", "tool_called", "tool_not_called"):
                raise UsageError(f"{gwhere}: pattern is not used by {kind}")
            graders.append(Grader(kind, g.get("pattern"), g.get("path"), g.get("tool"), flags))
        if not graders:
            raise UsageError(f"{where}: needs at least one [[case.grader]]")
        cases.append(Case(cid, request, graders, str(raw.get("promise", "")), list(files),
                          bool(raw.get("refuses_to_invent", False))))
    return cases


def load_cases(path: str) -> list[Case]:
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        raise UsageError(f"cannot read the case file: {exc}") from None
    return parse_cases(text, os.path.dirname(os.path.abspath(path)))


def case_warnings(cases: list[Case]) -> list[str]:
    out = []
    if not 3 <= len(cases) <= 5:
        out.append(f"the standard asks for three to five cases; this file has {len(cases)}")
    if not any(c.refuses_to_invent for c in cases):
        out.append("no case is marked refuses_to_invent = true (the standard asks for one)")
    return out


# ----------------------------------------------------------------------- command and plan

def build_command(claude: str, request: str, model: str, max_turns: int, max_cost: float) -> list[str]:
    """The headless command line of one run. The same for both arms: only the config dir differs."""
    return [
        claude, "-p",
        "--model", model,
        "--output-format", "stream-json", "--verbose",
        "--max-turns", str(max_turns),
        "--max-budget-usd", f"{max_cost:.4f}",
        "--permission-mode", "acceptEdits",   # file edits in the empty working folder; nothing else
        "--permission-prompts", "none",       # anything that would ask is denied, never waits
        "--strict-mcp-config",                # no MCP servers: none are passed
        "--no-session-persistence",
        "--", request,
    ]


def build_plan(skill_dir: str, cases: list[Case], *, model: str, repeat: int, max_turns: int,
               max_cost_run: float, max_cost_total: float, claude: str = "claude") -> dict:
    runs = len(cases) * repeat * len(ARMS)
    return {
        "skill": os.path.basename(os.path.abspath(skill_dir)),
        "model": model,
        "repeat": repeat,
        "cases": [{"id": c.id, "graders": len(c.graders), "files": len(c.files)} for c in cases],
        "runs": runs,
        "max_turns_per_run": max_turns,
        "max_cost_per_run": max_cost_run,
        "max_cost_total": max_cost_total,
        "worst_case_cost": round(runs * max_cost_run, 4),
        "commands": {arm: build_command(claude, "<request of each case>", model, max_turns, max_cost_run)
                     for arm in ARMS},
        "environment": {
            "with": {"CLAUDE_CONFIG_DIR": "<temporary>/with/config  (holds only skills/<skill>/)", **ARM_ENV},
            "without": {"CLAUDE_CONFIG_DIR": "<temporary>/without/config  (empty)", **ARM_ENV},
        },
        "working_folder": "<temporary>/<arm>/work-<n>  (its own git repository: empty, plus the case's input files)",
        "warnings": case_warnings(cases),
    }


def format_plan(plan: dict) -> str:
    lines = [
        f"skill: {plan['skill']}   model alias: {plan['model']}   repeat: {plan['repeat']}",
        f"cases: " + ", ".join(f"{c['id']} ({c['graders']} graders)" for c in plan["cases"]),
        f"runs: {plan['runs']} ({len(plan['cases'])} cases x {plan['repeat']} repeat x {len(ARMS)} arms)",
        "caps, set before the run:",
        f"  turns per run:  {plan['max_turns_per_run']}",
        f"  cost per run:   ${plan['max_cost_per_run']:.2f}",
        f"  cost in total:  ${plan['max_cost_total']:.2f}  (worst case of all runs: ${plan['worst_case_cost']:.2f})",
    ]
    if plan["worst_case_cost"] > plan["max_cost_total"]:
        lines.append("  the total cap is below the worst case: the comparison stops early when it is reached")
    for w in plan["warnings"]:
        lines.append(f"warning: {w}")
    for arm in ARMS:
        env = " ".join(f"{k}={v}" for k, v in plan["environment"][arm].items())
        lines.append(f"arm {arm}:")
        lines.append(f"  env:     {env}")
        lines.append(f"  cwd:     {plan['working_folder']}")
        lines.append("  command: " + " ".join(_quote(a) for a in plan["commands"][arm]))
    return "\n".join(lines)


def _quote(arg: str) -> str:
    return arg if re.fullmatch(r"[\w./:=<>-]+", arg) else "'" + arg.replace("'", "'\\''") + "'"


# ------------------------------------------------------------------------------- one run

@dataclass
class Output:
    returncode: int
    stdout: str
    stderr: str = ""


@dataclass
class Record:
    """What one run reported."""
    text: str = ""
    turns: int | None = None
    cost: float | None = None
    tools: list[str] = field(default_factory=list)
    models: list[str] = field(default_factory=list)
    skills: list[str] | None = None
    subtype: str = ""
    is_error: bool = False
    problem: str = ""


def parse_run(stdout: str) -> Record:
    """Read the stream-json output of one run. Tolerant of unknown events and fields."""
    rec = Record()
    saw_result = False
    for raw in stdout.splitlines():
        raw = raw.strip()
        if not raw.startswith("{"):
            continue
        try:
            ev = json.loads(raw)
        except ValueError:
            continue
        kind = ev.get("type")
        if kind == "system" and ev.get("subtype") == "init":
            if isinstance(ev.get("skills"), list):
                rec.skills = [str(s.get("name") if isinstance(s, dict) else s) for s in ev["skills"]]
            if ev.get("model"):
                rec.models.append(str(ev["model"]))
        elif kind == "assistant":
            content = (ev.get("message") or {}).get("content")
            for block in content if isinstance(content, list) else []:
                if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name"):
                    rec.tools.append(str(block["name"]))
        elif kind == "result":
            saw_result = True
            rec.text = str(ev.get("result") or "")
            rec.turns = ev.get("num_turns") if isinstance(ev.get("num_turns"), int) else None
            cost = ev.get("total_cost_usd")
            rec.cost = float(cost) if isinstance(cost, (int, float)) else None
            rec.subtype = str(ev.get("subtype") or "")
            rec.is_error = bool(ev.get("is_error"))
            for m in (ev.get("modelUsage") or {}):
                if m not in rec.models:
                    rec.models.append(m)
    if not saw_result:
        rec.problem = "no result event in the output"
    return rec


def _sha(path: str) -> str:
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def snapshot(folder: str) -> dict[str, str]:
    out = {}
    for dirpath, _, names in os.walk(folder):
        for n in names:
            full = os.path.join(dirpath, n)
            if os.path.isfile(full) and not os.path.islink(full):
                out[os.path.relpath(full, folder).replace(os.sep, "/")] = _sha(full)
    return out


def grade(case: Case, rec: Record, before: dict[str, str], folder: str) -> list[dict]:
    """Run every cheap grader on one run. Each result: {grader, passed, detail}."""
    results = []
    for g in case.graders:
        passed, detail = False, ""
        if g.kind in ("matches", "not_matches"):
            found = bool(_regex(g.pattern, g.flags, "grader").search(rec.text))
            passed = found if g.kind == "matches" else not found
            detail = "pattern found" if found else "pattern not found"
        elif g.kind in ("file_written", "file_not_written"):
            full = os.path.join(folder, g.path)
            exists = os.path.isfile(full) and not os.path.islink(full)
            written = exists and before.get(g.path) != _sha(full)
            if g.kind == "file_written":
                if written and g.pattern:
                    with open(full, encoding="utf-8", errors="replace") as fh:
                        written = bool(_regex(g.pattern, g.flags, "grader").search(fh.read()))
                        detail = "content matches" if written else "content does not match"
                else:
                    detail = "written" if written else "not written"
                passed = written
            else:
                passed = not written
                detail = "written" if written else "not written"
        elif g.kind in ("tool_called", "tool_not_called"):
            called = g.tool in rec.tools
            passed = called if g.kind == "tool_called" else not called
            detail = "called" if called else "not called"
        results.append({"grader": g.describe(), "passed": passed, "detail": detail})
    return results


# ---------------------------------------------------------------------------- the comparison

def subprocess_runner(argv: list[str], cwd: str, env: dict[str, str], timeout: int) -> Output:
    """The real runner. Tests replace it."""
    try:
        done = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        return Output(124, (exc.stdout or b"").decode() if isinstance(exc.stdout, bytes) else (exc.stdout or ""),
                      f"timed out after {timeout}s")
    except OSError as exc:
        return Output(127, "", str(exc))
    return Output(done.returncode, done.stdout, done.stderr)


def prepare_arm(arm: str, skill_dir: str, root: str, credentials: str | None) -> str:
    """Create `<root>/<arm>/config`: empty for `without`, holding only this skill for `with`."""
    config = os.path.join(root, arm, "config")
    os.makedirs(config)
    if credentials and os.path.isfile(credentials):
        os.symlink(credentials, os.path.join(config, ".credentials.json"))  # a link: never copied
    if arm == "with":
        name = os.path.basename(os.path.abspath(skill_dir))

        def ignore(folder, names):
            skip = {"evals", ".git", "__pycache__"}
            return {n for n in names if n in skip or os.path.islink(os.path.join(folder, n))}

        shutil.copytree(skill_dir, os.path.join(config, "skills", name), ignore=ignore)
    return config


def run_comparison(skill_dir: str, cases: list[Case], *, runner=subprocess_runner, model: str = DEFAULT_MODEL,
                   repeat: int = DEFAULT_REPEAT, max_turns: int = DEFAULT_MAX_TURNS,
                   max_cost_run: float = DEFAULT_MAX_COST_RUN, max_cost_total: float = DEFAULT_MAX_COST_TOTAL,
                   claude: str = "claude", base_dir: str | None = None, work_root: str | None = None,
                   credentials: str | None = None, timeout: int = DEFAULT_TIMEOUT,
                   raw_dir: str | None = None, log=lambda s: None) -> dict:
    """Run every case in both arms, caps enforced here. Returns the data the result file is built from."""
    name = os.path.basename(os.path.abspath(skill_dir))
    root = tempfile.mkdtemp(prefix="skill-eval-", dir=work_root)
    runs: list[dict] = []
    spent, stopped, notes = 0.0, "", []
    seen_skills: dict[str, set] = {}
    versions = runner([claude, "--version"], root, dict(os.environ), 30)
    try:
        configs = {arm: prepare_arm(arm, skill_dir, root, credentials) for arm in ARMS}
        for case in cases:
            for rep in range(1, repeat + 1):
                for arm in ARMS:
                    if stopped:
                        break
                    remaining = round(max_cost_total - spent, 4)
                    if remaining <= 0:
                        stopped = f"total cost cap ${max_cost_total:.2f} reached"
                        break
                    cap = min(max_cost_run, remaining)
                    work = os.path.join(root, arm, f"work-{case.id}-{rep}")
                    os.makedirs(work)
                    # its own repository root, so no skills or settings are looked up in the folders above
                    subprocess.run(["git", "init", "-q", work], capture_output=True, check=False)
                    for rel in case.files:
                        dest = os.path.join(work, rel)
                        os.makedirs(os.path.dirname(dest), exist_ok=True)
                        shutil.copyfile(os.path.join(base_dir or ".", rel), dest)
                    before = snapshot(work)
                    argv = build_command(claude, case.request, model, max_turns, cap)
                    env = dict(os.environ)
                    env.update(ARM_ENV)
                    env["CLAUDE_CONFIG_DIR"] = configs[arm]
                    log(f"run {len(runs) + 1}: case {case.id} repeat {rep} arm {arm} (cost cap ${cap:.2f})")
                    out = runner(argv, work, env, timeout)
                    if raw_dir:
                        os.makedirs(raw_dir, exist_ok=True)
                        with open(os.path.join(raw_dir, f"{case.id}-{rep}-{arm}.jsonl"), "w", encoding="utf-8") as fh:
                            fh.write(out.stdout)
                    rec = parse_run(out.stdout)
                    error = f"exit status {out.returncode}" if out.returncode else rec.problem
                    capped = rec.subtype in CAP_SUBTYPES  # a cap that stopped the run is a result, not a failure
                    if rec.is_error and not error and not capped:
                        error = f"the run reported an error ({rec.subtype})"
                    if out.returncode and out.stderr.strip():
                        error += f": {out.stderr.strip().splitlines()[-1][:200]}"
                    if not error and rec.skills is not None:
                        has = name in rec.skills
                        if arm == "with" and not has:
                            error = f"the skill arm did not list the skill {name!r}; arms are not isolated"
                        elif arm == "without" and has:
                            error = f"the plain arm lists the skill {name!r}; arms are not isolated"
                    if not error and rec.cost is None:
                        error = "the run did not report its cost, so the cost cap cannot be enforced"
                    if not error and rec.skills is not None:
                        seen_skills.setdefault(arm, set(rec.skills))
                        if len(seen_skills) == 2:
                            extra = seen_skills["with"] - seen_skills["without"] - {name}
                            lost = seen_skills["without"] - seen_skills["with"]
                            if extra or lost:
                                error = (f"the arms differ by more than the skill {name!r}: "
                                         f"extra in the skill arm {sorted(extra)}, missing {sorted(lost)}")
                    if not error and not capped and rec.turns is not None and rec.turns > max_turns:
                        error = f"{rec.turns} turns exceed the cap of {max_turns}"
                    spent += rec.cost or 0.0
                    graded = [] if error else grade(case, rec, before, work)
                    runs.append({"case": case.id, "repeat": rep, "arm": arm, "error": error,
                                 "turns": rec.turns, "cost": rec.cost, "subtype": rec.subtype, "capped": capped,
                                 "grades": graded, "tools": rec.tools, "models": rec.models,
                                 "skills": rec.skills})
                    if error:
                        stopped = f"run {len(runs)} ({case.id}, {arm}) failed: {error}"
                    elif spent >= max_cost_total:
                        stopped = f"total cost cap ${max_cost_total:.2f} reached"
                if stopped:
                    break
            if stopped:
                break
    finally:
        shutil.rmtree(root, ignore_errors=True)
    models = []
    for r in runs:
        for m in r["models"]:
            if m not in models:
                models.append(m)
    return {
        "skill": name, "model_alias": model, "models": models,
        "claude_version": (versions.stdout.strip().splitlines() or ["unknown"])[0] if versions.returncode == 0 else "unknown",
        "repeat": repeat, "max_turns": max_turns, "max_cost_run": max_cost_run,
        "max_cost_total": max_cost_total, "spent": round(spent, 4), "stopped": stopped,
        "cases": [c.id for c in cases], "promises": {c.id: c.promise for c in cases},
        "runs": runs, "notes": notes,
        "plain_arm_skills": sorted(seen_skills.get("without", [])) if "without" in seen_skills else None,
        "skills_unverified": any(r["skills"] is None for r in runs),
    }


# -------------------------------------------------------------------------------- the result

def _mean(values):
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def summarize(data: dict) -> dict:
    """`{case: {arm: {n, grade, turns, cost, passed, total}}}` over the runs that were graded."""
    table: dict[str, dict] = {}
    for case in data["cases"]:
        table[case] = {}
        for arm in ARMS:
            rs = [r for r in data["runs"] if r["case"] == case and r["arm"] == arm and not r["error"]]
            fractions = [sum(g["passed"] for g in r["grades"]) / len(r["grades"]) for r in rs if r["grades"]]
            table[case][arm] = {
                "n": len(rs), "grade": _mean(fractions),
                "turns": _mean([r["turns"] for r in rs]), "cost": _mean([r["cost"] for r in rs]),
                "passed": sum(g["passed"] for r in rs for g in r["grades"]),
                "total": sum(len(r["grades"]) for r in rs),
            }
    return table


def _fmt(value, spec):
    return "n/a" if value is None else format(value, spec)


def _diff(a, b, spec):
    return "n/a" if a is None or b is None else format(a - b, "+" + spec)


def render_result(data: dict, today: str) -> str:
    table = summarize(data)
    exact = ", ".join(data["models"]) or "not reported"
    lines = [
        f"# Skill comparison: {data['skill']} ({today})", "",
        f"- model alias: `{data['model_alias']}`; exact model id as reported: `{exact}`",
        f"- command line version: {data['claude_version']}",
        f"- runs per arm and case: {data['repeat']}; turn cap per run {data['max_turns']}; "
        f"cost cap per run ${data['max_cost_run']:.2f}; cost cap in total ${data['max_cost_total']:.2f}; "
        f"spent ${data['spent']:.4f}",
        "- arms: `with` has exactly this skill in an empty temporary configuration directory; `without` has an "
        "empty one; same request, tools and input files",
        "- both arms also set " + ", ".join(f"`{k}=1`" for k in ARM_ENV) + " and run in an empty folder that is its own git repository",
        "- graders: pattern, file and tool checks only; no model as judge", "",
    ]
    if data.get("plain_arm_skills") is not None:
        lines += ["- skills the plain arm still saw (built in; the same in both arms apart from this skill): "
                  + (", ".join(f"`{x}`" for x in data["plain_arm_skills"]) or "none"), ""]
    if data["stopped"]:
        lines += [f"**Stopped early: {data['stopped']}.** Cases or repeats after that point were not run.", ""]
    if data.get("skills_unverified"):
        lines += ["Note: the run's init message did not list its skills, so the isolation of the arms is not "
                  "verified by the run itself.", ""]
    lines += ["## Per case", "",
              "| case | arm | grade | turns | cost (USD) | runs |", "| --- | --- | --- | --- | --- | --- |"]
    for case in data["cases"]:
        for arm in ARMS:
            s = table[case][arm]
            grade_cell = "n/a" if s["grade"] is None else f"{s['passed']}/{s['total']} ({s['grade']:.2f})"
            lines.append(f"| {case} | {arm} | {grade_cell} | {_fmt(s['turns'], '.1f')} | "
                         f"{_fmt(s['cost'], '.4f')} | {s['n']} |")
    lines += ["", "## Difference (with minus without)", "",
              "| case | grade | turns | cost (USD) |", "| --- | --- | --- | --- |"]
    all_zero = True
    totals = {arm: {"grade": [], "turns": [], "cost": []} for arm in ARMS}
    for case in data["cases"]:
        w, wo = table[case]["with"], table[case]["without"]
        for arm, s in (("with", w), ("without", wo)):
            for key in ("grade", "turns", "cost"):
                totals[arm][key].append(s[key])
        d = _diff(w["grade"], wo["grade"], ".2f")
        all_zero = all_zero and d in ("+0.00", "-0.00", "n/a")
        lines.append(f"| {case} | {d} | {_diff(w['turns'], wo['turns'], '.1f')} | {_diff(w['cost'], wo['cost'], '.4f')} |")
    mean = {arm: {k: _mean(v) for k, v in totals[arm].items()} for arm in ARMS}
    lines.append(f"| **all cases (mean)** | {_diff(mean['with']['grade'], mean['without']['grade'], '.2f')} | "
                 f"{_diff(mean['with']['turns'], mean['without']['turns'], '.1f')} | "
                 f"{_diff(mean['with']['cost'], mean['without']['cost'], '.4f')} |")
    lines.append("")
    if all_zero:
        lines += ["The difference in grade is zero (or nothing could be compared). A zero is a finding: the skill "
                  "stays only for a reason written next to it, or it is retired.", ""]
    lines += ["## Per grader", ""]
    for case in data["cases"]:
        promise = data["promises"].get(case)
        lines.append(f"### {case}" + (f": {promise}" if promise else ""))
        for r in (r for r in data["runs"] if r["case"] == case):
            if r["error"]:
                lines.append(f"- {r['arm']} #{r['repeat']}: **not graded**, {r['error']}")
                continue
            marks = "; ".join(f"{'pass' if g['passed'] else 'FAIL'} {g['grader']} ({g['detail']})" for g in r["grades"])
            cap = f", stopped by its cap ({r['subtype']})" if r.get("capped") else ""
            lines.append(f"- {r['arm']} #{r['repeat']} ({r['turns']} turns, ${_fmt(r['cost'], '.4f')}{cap}): {marks}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def write_result(skill_dir: str, model_alias: str, today: str, content: str) -> str:
    """Write `evals/results/<date>-<model>.md`; an existing file is never overwritten (`-2`, `-3`, ...)."""
    folder = os.path.join(skill_dir, "evals", "results")
    os.makedirs(folder, exist_ok=True)
    stem = f"{today}-{re.sub(r'[^A-Za-z0-9._-]+', '-', model_alias)}"
    n = 1
    while True:
        path = os.path.join(folder, f"{stem}.md" if n == 1 else f"{stem}-{n}.md")
        try:
            with open(path, "x", encoding="utf-8") as fh:  # 'x': fails rather than overwrites
                fh.write(content)
            return path
        except FileExistsError:
            n += 1


# ----------------------------------------------------------------------------------- command line

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="skill-eval", description=__doc__.split("\n\n")[0],
        epilog="Run it when a skill is added or changed, on a small model; see the top of this script "
               "for the case file and the exit status.")
    p.add_argument("skill", help="the skill folder (holds SKILL.md)")
    p.add_argument("--cases", help="the case file (default: <skill>/evals/cases.toml)")
    p.add_argument("--model", default=DEFAULT_MODEL, help="alias or full name the command line accepts (default %(default)s)")
    p.add_argument("--repeat", type=int, default=DEFAULT_REPEAT, help="runs per arm and case (default %(default)s)")
    p.add_argument("--max-turns", type=int, default=DEFAULT_MAX_TURNS, help="turn cap per run (default %(default)s)")
    p.add_argument("--max-cost-run", type=float, default=DEFAULT_MAX_COST_RUN, help="US-dollar cap per run (default %(default)s)")
    p.add_argument("--max-cost-total", type=float, default=DEFAULT_MAX_COST_TOTAL, help="US-dollar cap for the whole comparison (default %(default)s)")
    p.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="seconds per run (default %(default)s)")
    p.add_argument("--claude", default="claude", help="the command line to run (default %(default)s)")
    p.add_argument("--work-root", help="where the temporary folders go (default: the system's)")
    p.add_argument("--raw-dir", help="keep each run's raw output here")
    p.add_argument("--dry-run", action="store_true", help="print the plan and the two commands; run and write nothing")
    return p


def main(argv: list[str] | None = None, runner=subprocess_runner, today: str | None = None) -> int:
    args = build_parser().parse_args(argv)  # a usage error exits with status 2
    try:
        skill = os.path.abspath(args.skill)
        if not os.path.isfile(os.path.join(skill, "SKILL.md")):
            raise UsageError(f"{args.skill}: no SKILL.md in this folder")
        if args.repeat < 1 or args.max_turns < 1 or args.timeout < 1:
            raise UsageError("--repeat, --max-turns and --timeout must be at least 1")
        if args.max_cost_run <= 0 or args.max_cost_total <= 0:
            raise UsageError("the cost caps must be above zero: a run without a cap is not allowed")
        if args.work_root and not os.path.isdir(args.work_root):
            raise UsageError(f"--work-root {args.work_root}: not a folder")
        cases_path = args.cases or os.path.join(skill, "evals", "cases.toml")
        cases = load_cases(cases_path)
    except UsageError as exc:
        print(f"skill-eval: {exc}", file=sys.stderr)
        return 2
    plan = build_plan(skill, cases, model=args.model, repeat=args.repeat, max_turns=args.max_turns,
                      max_cost_run=args.max_cost_run, max_cost_total=args.max_cost_total, claude=args.claude)
    print(format_plan(plan))
    if args.dry_run:
        print("\ndry run: nothing was run and nothing was written")
        return 0
    config_home = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    data = run_comparison(skill, cases, runner=runner, model=args.model, repeat=args.repeat,
                          max_turns=args.max_turns, max_cost_run=args.max_cost_run,
                          max_cost_total=args.max_cost_total, claude=args.claude,
                          base_dir=os.path.dirname(os.path.abspath(cases_path)), work_root=args.work_root,
                          credentials=os.path.join(config_home, ".credentials.json"), timeout=args.timeout,
                          raw_dir=args.raw_dir, log=lambda s: print(s, flush=True))
    day = today or datetime.date.today().isoformat()
    path = write_result(skill, args.model, day, render_result(data, day))
    print(f"\nresult: {path}\nspent: ${data['spent']:.4f} of ${args.max_cost_total:.2f}")
    if data["stopped"]:
        print(f"stopped early: {data['stopped']}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
