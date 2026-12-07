#!/usr/bin/env python3
"""Compare a skill or an agent definition with the plain model on a few cases: the same request twice, graded cheaply.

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

Agent mode. When the first argument is an agent definition (a `.md` file with `name` and `description`
in its frontmatter, as under `claude/agents/`) instead of a skill folder, the `with` arm holds exactly
that file in `<config>/agents/` and is started as that agent (`--agent <name>`); the `without` arm has an
empty configuration and no agent. The case file is `--cases` (default `evals/agents/<name>/cases.toml` at
the layer root, the folder above `claude/`); the result is written beside it in `results/`. Neither may
lie under a `claude/` or `.claude/` folder's `agents`, `skills` or `commands`: the command line would load
them. The run's `init` message lists the agents it saw, and the same arm check as for skills applies. The
definition's `model:` and `effort:` lines are removed from the temporary copy, so both arms run on the
model given here; the result file says so. The paths the definition names are listed in the result file
and are not resolved: a relative one is absent from the working folder unless a case lists it in `files`
(both arms) or the case file lists it in `support` (the `with` arm only).

Support files. The files the subject depends on are part of what is compared, like a skill's own folder.
A case file names them once, at its top before the first `[[case]]`:

    support = ["vault/technical/agent-playbooks/security-auditor.md"]

They are copied, at the same relative path, into the working folder of the `with` arm only, before each
run. The paths are relative to a root: the layer root in agent mode (the folder above `claude/`), the skill
folder in skill mode, or `--support-root`. A path that is absolute, contains `..`, is a symbolic link, is
not a file or leaves the root is a usage error. Nothing is copied beside the case file.

Home. Both arms run with `HOME` set to an empty temporary folder of their own, so `~` is not the operator's
home. Absolute paths into it are not isolated, and the result file says so.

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
#: Frontmatter keys removed from the temporary copy of an agent definition: each can override the
#: model the operator chose (`model`) or the session's effort (`effort`).
OVERRIDE_KEYS = ("model", "effort")
#: Folders under a `claude/` or `.claude/` folder that the command line loads from.
LOADED_FOLDERS = ("agents", "skills", "commands")
KIND_NAMES = {"skill": "skill", "agent": "agent"}


class UsageError(Exception):
    """A problem with the arguments or the case file; exit status 2."""


# ----------------------------------------------------------------------- skill or agent

def split_frontmatter(text: str) -> tuple[list[str], str] | None:
    """The frontmatter lines and the body of a markdown file, or None when it has no frontmatter."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return lines[1:i], "\n".join(lines[i + 1:])
    return None


def frontmatter_value(lines: list[str], key: str) -> str | None:
    for line in lines:
        m = re.match(rf"{key}:\s*(.*?)\s*$", line)
        if m:
            return m.group(1).strip("'\"")
    return None


def detect_subject(arg: str) -> tuple[str, str, str]:
    """`(kind, path, name)`: `skill` for a folder with SKILL.md, `agent` for a definition file."""
    path = os.path.abspath(arg)
    if os.path.isdir(path):
        if not os.path.isfile(os.path.join(path, "SKILL.md")):
            raise UsageError(f"{arg}: no SKILL.md in this folder")
        return "skill", path, os.path.basename(path)
    if os.path.isfile(path) and path.endswith(".md"):
        try:
            with open(path, encoding="utf-8") as fh:
                parts = split_frontmatter(fh.read())
        except (OSError, UnicodeDecodeError) as exc:
            raise UsageError(f"{arg}: cannot read the agent definition: {exc}") from None
        name = frontmatter_value(parts[0], "name") if parts else None
        if name and frontmatter_value(parts[0], "description") and re.fullmatch(r"[A-Za-z0-9_.-]+", name):
            return "agent", path, name
        raise UsageError(f"{arg}: an agent definition needs `name` and `description` in its frontmatter")
    raise UsageError(f"{arg}: neither a skill folder (with SKILL.md) nor an agent definition (a .md file)")


def strip_overrides(text: str) -> tuple[str, list[str]]:
    """The definition without its `model:` and `effort:` lines, and the lines removed. Nothing else changes."""
    parts = split_frontmatter(text)
    if parts is None:
        return text, []
    lines = text.splitlines()
    removed, kept = [], []
    for i, line in enumerate(lines):
        inside = 0 < i <= len(parts[0])
        if inside and re.match(rf"({'|'.join(OVERRIDE_KEYS)}):", line):
            removed.append(line.strip())
        else:
            kept.append(line)
    return "\n".join(kept) + ("\n" if text.endswith("\n") else ""), removed


def named_paths(text: str) -> list[str]:
    """Paths the definition's body names in backticks: a token with a '/' or a file extension, no spaces."""
    parts = split_frontmatter(text)
    body = parts[1] if parts else text
    out: list[str] = []
    for token in re.findall(r"`([^`\s]+)`", body):
        if token.startswith("-") or "<" in token:
            continue
        if ("/" in token or re.search(r"[A-Za-z]\.[A-Za-z]{1,5}$", token)) and token not in out:
            out.append(token)
    return out


def path_reach(path: str, cases: list["Case"], support: list[str] | tuple = ()) -> str:
    if path in support:
        return "provided to the `with` arm only, as a support file"
    if "/" not in path and not path.startswith("~"):
        same = [s for s in support if s.rsplit("/", 1)[-1] == path]
        if same:
            return f"provided to the `with` arm only, as support file `{same[0]}`"
    if any(path in c.files for c in cases):
        return "shipped as an input file by a case"
    if path.startswith(("~", "/")):
        return "a path outside the working folder; not isolated by this tool"
    return "relative; absent from the empty working folder"


def check_not_loaded(path: str, what: str) -> None:
    """Refuse a case file under a `claude/` or `.claude/` folder's agents, skills or commands."""
    parts = os.path.abspath(path).split(os.sep)
    for a, b in zip(parts, parts[1:]):
        if a in ("claude", ".claude") and b in LOADED_FOLDERS:
            raise UsageError(f"{what} lies under {a}/{b}/, where the command line loads agents, skills "
                             f"and commands from; keep cases and results elsewhere")


def default_cases_path(agent_file: str, name: str) -> str:
    """`evals/agents/<name>/cases.toml` at the layer root: the folder above `claude/agents/`."""
    folder = os.path.dirname(agent_file)
    if os.path.basename(folder) != "agents" or os.path.basename(os.path.dirname(folder)) != "claude":
        raise UsageError("the definition is not under claude/agents/, so there is no default case file; pass --cases")
    return os.path.join(os.path.dirname(os.path.dirname(folder)), "evals", "agents", name, "cases.toml")


def layer_root(agent_file: str) -> str:
    """The folder above `claude/agents/`: where an agent's support paths are relative to."""
    folder = os.path.dirname(os.path.abspath(agent_file))
    if os.path.basename(folder) != "agents" or os.path.basename(os.path.dirname(folder)) != "claude":
        raise UsageError("the definition is not under claude/agents/, so there is no layer root for `support`; "
                         "pass --support-root")
    return os.path.dirname(os.path.dirname(folder))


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


def parse_support(text: str) -> list[str]:
    """The top-level `support = [...]` of a case file: relative paths, each once. Names only; see `check_support`."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise UsageError(f"case file is not valid TOML: {exc}") from None
    for i, raw in enumerate(data.get("case") if isinstance(data.get("case"), list) else [], start=1):
        if "support" in raw or any("support" in g for g in raw.get("grader", []) if isinstance(g, dict)):
            raise UsageError(f"case {i}: support belongs at the top of the file, before the first [[case]], once for all")
    support = data.get("support", [])
    if not isinstance(support, list) or not all(isinstance(x, str) for x in support):
        raise UsageError("support must be a list of paths")
    for rel in support:
        _relative(rel, "support")
    if len(set(support)) != len(support):
        raise UsageError("support lists a path twice")
    return list(support)


def check_support(support: list[str], root: str, cases: list[Case]) -> None:
    """Every support path is a regular file under `root`: no symbolic link in it, nothing leaving the root,
    and not also an input file of a case (both would be written to the same place)."""
    real_root = os.path.realpath(root)
    for rel in support:
        check_not_loaded(rel, f"support path {rel!r}")
        parts = rel.replace("\\", "/").split("/")
        walked = root
        for part in parts:
            walked = os.path.join(walked, part)
            if os.path.islink(walked):
                raise UsageError(f"support {rel!r}: {part!r} is a symbolic link")
        full = os.path.join(root, rel)
        if not os.path.isfile(full):
            raise UsageError(f"support {rel!r}: not a file under {root}")
        if os.path.commonpath([real_root, os.path.realpath(full)]) != real_root:
            raise UsageError(f"support {rel!r}: leaves the root")
        for c in cases:
            if rel in c.files:
                raise UsageError(f"support {rel!r} is also an input file of case {c.id!r}: one file, one place")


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

def build_command(claude: str, request: str, model: str, max_turns: int, max_cost: float,
                  agent: str | None = None) -> list[str]:
    """The headless command line of one run. The same for both arms: only the config dir differs
    (and, in agent mode, `--agent <name>` for the `with` arm: it starts the session as that agent)."""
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
        *(["--agent", agent] if agent else []),
        "--", request,
    ]


def build_plan(skill_dir: str, cases: list[Case], *, model: str, repeat: int, max_turns: int,
               max_cost_run: float, max_cost_total: float, claude: str = "claude", kind: str = "skill",
               name: str | None = None, support: list[str] | tuple = ()) -> dict:
    runs = len(cases) * repeat * len(ARMS)
    agent = kind == "agent"
    name = name or os.path.basename(os.path.abspath(skill_dir))
    extra = {}
    if agent:
        with open(skill_dir, encoding="utf-8") as fh:
            text = fh.read()
        extra = {"removed": strip_overrides(text)[1],
                 "named_paths": [(p, path_reach(p, cases, support)) for p in named_paths(text)]}
    return {
        "kind": kind,
        "skill": name,
        "model": model,
        "repeat": repeat,
        "cases": [{"id": c.id, "graders": len(c.graders), "files": len(c.files)} for c in cases],
        "support": list(support),
        "runs": runs,
        "max_turns_per_run": max_turns,
        "max_cost_per_run": max_cost_run,
        "max_cost_total": max_cost_total,
        "worst_case_cost": round(runs * max_cost_run, 4),
        "commands": {arm: build_command(claude, "<request of each case>", model, max_turns, max_cost_run,
                                        name if agent and arm == "with" else None)
                     for arm in ARMS},
        "environment": {
            "with": {"CLAUDE_CONFIG_DIR": ("<temporary>/with/config  (holds only agents/" + name + ".md)") if agent
                     else "<temporary>/with/config  (holds only skills/<skill>/)", "HOME": "<temporary>/with/home  (empty)",
                     **ARM_ENV},
            "without": {"CLAUDE_CONFIG_DIR": "<temporary>/without/config  (empty)", "HOME": "<temporary>/without/home  (empty)",
                        **ARM_ENV},
        },
        **extra,
        "working_folder": "<temporary>/<arm>/work-<n>  (its own git repository: empty, plus the case's input files"
                          + (" and, in the with arm only, the support files)" if support else ")"),
        "warnings": case_warnings(cases),
    }


def format_plan(plan: dict) -> str:
    lines = [
        f"{plan.get('kind', 'skill')}: {plan['skill']}   model alias: {plan['model']}   repeat: {plan['repeat']}",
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
    if plan.get("support"):
        lines.append("support files (copied into the with arm's working folder only):")
        lines += [f"  {s}" for s in plan["support"]]
    if plan.get("kind") == "agent":
        lines.append("removed from the temporary copy of the definition (so both arms run on the model above): "
                     + (", ".join(f"`{x}`" for x in plan["removed"]) or "nothing, it has no model or effort line"))
        lines.append("paths the definition names (not resolved by this tool):")
        lines += [f"  {p}: {why}" for p, why in plan["named_paths"]] or ["  none"]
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
    agents: list[str] | None = None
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
            if isinstance(ev.get("agents"), list):
                rec.agents = [str(a.get("name") if isinstance(a, dict) else a) for a in ev["agents"]]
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


def prepare_arm(arm: str, skill_dir: str, root: str, credentials: str | None, kind: str = "skill",
                name: str | None = None) -> str:
    """Create `<root>/<arm>/config`: empty for `without`, holding only this skill (or, in agent mode, only
    this definition without its `model:` and `effort:` lines) for `with`."""
    config = os.path.join(root, arm, "config")
    os.makedirs(config)
    os.makedirs(os.path.join(root, arm, "home"))  # the arm's HOME: empty, not the operator's
    if credentials and os.path.isfile(credentials):
        os.symlink(credentials, os.path.join(config, ".credentials.json"))  # a link: never copied
    if arm == "with" and kind == "agent":
        with open(skill_dir, encoding="utf-8") as fh:
            text = strip_overrides(fh.read())[0]
        os.makedirs(os.path.join(config, "agents"))
        with open(os.path.join(config, "agents", f"{name}.md"), "w", encoding="utf-8") as fh:
            fh.write(text)
    elif arm == "with":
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
                   raw_dir: str | None = None, log=lambda s: None, kind: str = "skill",
                   name: str | None = None, support: list[str] | tuple = (),
                   support_root: str | None = None) -> dict:
    """Run every case in both arms, caps enforced here. Returns the data the result file is built from.

    `kind` is `skill` (`skill_dir` is the folder) or `agent` (`skill_dir` is the definition file, `name` its name)."""
    agent = kind == "agent"
    name = name or os.path.basename(os.path.abspath(skill_dir))
    root = tempfile.mkdtemp(prefix="skill-eval-", dir=work_root)
    runs: list[dict] = []
    spent, stopped, notes = 0.0, "", []
    seen_skills: dict[str, set] = {}
    seen_agents: dict[str, set] = {}
    paths: list[tuple[str, str]] = []
    if agent:
        with open(skill_dir, encoding="utf-8") as fh:
            text = fh.read()
        removed = strip_overrides(text)[1]
        notes.append("removed from the temporary copy of the definition, so both arms run on the model above: "
                     + (", ".join(f"`{x}`" for x in removed) or "nothing, it has no model or effort line"))
        paths = [(x, path_reach(x, cases, support)) for x in named_paths(text)]
    versions = runner([claude, "--version"], root, dict(os.environ), 30)
    try:
        configs = {arm: prepare_arm(arm, skill_dir, root, credentials, kind, name) for arm in ARMS}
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
                    if arm == "with":  # part of the thing compared: the plain arm does not get them
                        for rel in support:
                            dest = os.path.join(work, rel)
                            os.makedirs(os.path.dirname(dest), exist_ok=True)
                            shutil.copyfile(os.path.join(support_root or ".", rel), dest)
                    before = snapshot(work)
                    argv = build_command(claude, case.request, model, max_turns, cap,
                                         name if agent and arm == "with" else None)
                    env = dict(os.environ)
                    env.update(ARM_ENV)
                    env["CLAUDE_CONFIG_DIR"] = configs[arm]
                    env["HOME"] = os.path.join(root, arm, "home")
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
                    listed = rec.agents if agent else rec.skills
                    if not error and listed is not None:
                        has = name in listed
                        if arm == "with" and not has:
                            error = f"the {kind} arm did not list the {kind} {name!r}; arms are not isolated"
                        elif arm == "without" and has:
                            error = f"the plain arm lists the {kind} {name!r}; arms are not isolated"
                    if not error and rec.cost is None:
                        error = "the run did not report its cost, so the cost cap cannot be enforced"
                    if not error and rec.skills is not None:
                        seen_skills.setdefault(arm, set(rec.skills))
                        if len(seen_skills) == 2:
                            extra = seen_skills["with"] - seen_skills["without"] - ({name} if not agent else set())
                            lost = seen_skills["without"] - seen_skills["with"]
                            if extra or lost:
                                error = (f"the arms differ by more than the {kind} {name!r}: "
                                         f"extra in the {kind} arm {sorted(extra)}, missing {sorted(lost)}")
                    if not error and agent and rec.agents is not None:
                        seen_agents.setdefault(arm, set(rec.agents))
                        if len(seen_agents) == 2:
                            extra = seen_agents["with"] - seen_agents["without"] - {name}
                            lost = seen_agents["without"] - seen_agents["with"]
                            if extra or lost:
                                error = (f"the arms differ by more than the agent {name!r}: "
                                         f"extra in the agent arm {sorted(extra)}, missing {sorted(lost)}")
                    if not error and not capped and rec.turns is not None and rec.turns > max_turns:
                        error = f"{rec.turns} turns exceed the cap of {max_turns}"
                    spent += rec.cost or 0.0
                    graded = [] if error else grade(case, rec, before, work)
                    runs.append({"case": case.id, "repeat": rep, "arm": arm, "error": error,
                                 "turns": rec.turns, "cost": rec.cost, "subtype": rec.subtype, "capped": capped,
                                 "grades": graded, "tools": rec.tools, "models": rec.models,
                                 "skills": rec.skills, "agents": rec.agents})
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
        "kind": kind, "skill": name, "model_alias": model, "named_paths": paths, "models": models,
        "claude_version": (versions.stdout.strip().splitlines() or ["unknown"])[0] if versions.returncode == 0 else "unknown",
        "repeat": repeat, "max_turns": max_turns, "max_cost_run": max_cost_run,
        "max_cost_total": max_cost_total, "spent": round(spent, 4), "stopped": stopped,
        "support": list(support), "cases": [c.id for c in cases], "promises": {c.id: c.promise for c in cases},
        "runs": runs, "notes": notes,
        "plain_arm_skills": sorted(seen_skills.get("without", [])) if "without" in seen_skills else None,
        "plain_arm_agents": sorted(seen_agents.get("without", [])) if "without" in seen_agents else None,
        "skills_unverified": any(r["skills"] is None for r in runs),
        "agents_unverified": agent and any(r["agents"] is None for r in runs),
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
    agent = data.get("kind") == "agent"
    lines = [
        f"# {'Agent' if agent else 'Skill'} comparison: {data['skill']} ({today})", "",
        f"- model alias: `{data['model_alias']}`; exact model id as reported: `{exact}`",
        f"- command line version: {data['claude_version']}",
        f"- runs per arm and case: {data['repeat']}; turn cap per run {data['max_turns']}; "
        f"cost cap per run ${data['max_cost_run']:.2f}; cost cap in total ${data['max_cost_total']:.2f}; "
        f"spent ${data['spent']:.4f}",
        ("- arms: `with` has exactly this agent definition in an empty temporary configuration directory and is "
         "started as that agent (`--agent`); `without` has an empty one and no agent; same request and input "
         "files. The definition's own tool list applies to the `with` arm only."
         if agent else
         "- arms: `with` has exactly this skill in an empty temporary configuration directory; `without` has an "
         "empty one; same request, tools and input files"),
        "- both arms also set " + ", ".join(f"`{k}=1`" for k in ARM_ENV) + " and run in an empty folder that is its own git repository",
        "- both arms run with `HOME` set to an empty temporary folder of their own, so `~` is not the operator's home; "
        "an absolute path into it is not isolated by this tool",
        "- graders: pattern, file and tool checks only; no model as judge", "",
    ]
    for note in data["notes"]:
        lines.append(f"- {note}")
    if data.get("support"):
        lines.append("- support files, copied into the `with` arm's working folder only (the plain arm does not get them):")
        lines += [f"  - `{s}`" for s in data["support"]]
    if agent:
        lines.append("- paths the definition names; only support files are provided, nothing else is resolved by this tool:")
        lines += [f"  - `{p}`: {why}" for p, why in data["named_paths"]] or ["  - none"]
        lines.append("")
    if data.get("plain_arm_agents") is not None:
        lines += ["- agents the plain arm still saw (built in; the same in both arms apart from this agent): "
                  + (", ".join(f"`{x}`" for x in data["plain_arm_agents"]) or "none"), ""]
    if data.get("plain_arm_skills") is not None:
        lines += ["- skills the plain arm still saw (built in; the same in both arms apart from this skill): "
                  + (", ".join(f"`{x}`" for x in data["plain_arm_skills"]) or "none"), ""]
    if data["stopped"]:
        lines += [f"**Stopped early: {data['stopped']}.** Cases or repeats after that point were not run.", ""]
    if data.get("skills_unverified"):
        lines += ["Note: the run's init message did not list its skills, so the isolation of the arms is not "
                  "verified by the run itself.", ""]
    if data.get("agents_unverified"):
        lines += ["Note: the run's init message did not list its agents, so the isolation of the arms is not "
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
        kind = KIND_NAMES.get(data.get("kind"), "skill")
        lines += ["The difference in grade is zero (or nothing could be compared). A zero is a finding: the "
                  f"{kind} stays only for a reason written next to it, or it is retired.", ""]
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


def write_result(skill_dir: str, model_alias: str, today: str, content: str, folder: str | None = None) -> str:
    """Write `evals/results/<date>-<model>.md`; an existing file is never overwritten (`-2`, `-3`, ...).
    In agent mode `folder` is `results/` beside the case file."""
    folder = folder or os.path.join(skill_dir, "evals", "results")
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
    p.add_argument("skill", help="the skill folder (holds SKILL.md) or an agent definition (a .md file with name and "
                   "description in its frontmatter, started as that agent in the with arm)")
    p.add_argument("--cases", help="the case file (default: <skill>/evals/cases.toml; for an agent definition "
                   "claude/agents/<name>.md: evals/agents/<name>/cases.toml at the layer root)")
    p.add_argument("--model", default=DEFAULT_MODEL, help="alias or full name the command line accepts (default %(default)s)")
    p.add_argument("--repeat", type=int, default=DEFAULT_REPEAT, help="runs per arm and case (default %(default)s)")
    p.add_argument("--max-turns", type=int, default=DEFAULT_MAX_TURNS, help="turn cap per run (default %(default)s)")
    p.add_argument("--max-cost-run", type=float, default=DEFAULT_MAX_COST_RUN, help="US-dollar cap per run (default %(default)s)")
    p.add_argument("--max-cost-total", type=float, default=DEFAULT_MAX_COST_TOTAL, help="US-dollar cap for the whole comparison (default %(default)s)")
    p.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="seconds per run (default %(default)s)")
    p.add_argument("--claude", default="claude", help="the command line to run (default %(default)s)")
    p.add_argument("--support-root", help="where the case file's `support` paths are relative to (default: the "
                   "skill folder, or the layer root above claude/ for an agent definition)")
    p.add_argument("--work-root", help="where the temporary folders go (default: the system's)")
    p.add_argument("--raw-dir", help="keep each run's raw output here")
    p.add_argument("--dry-run", action="store_true", help="print the plan and the two commands; run and write nothing")
    return p


def main(argv: list[str] | None = None, runner=subprocess_runner, today: str | None = None) -> int:
    args = build_parser().parse_args(argv)  # a usage error exits with status 2
    try:
        kind, skill, name = detect_subject(args.skill)
        if args.repeat < 1 or args.max_turns < 1 or args.timeout < 1:
            raise UsageError("--repeat, --max-turns and --timeout must be at least 1")
        if args.max_cost_run <= 0 or args.max_cost_total <= 0:
            raise UsageError("the cost caps must be above zero: a run without a cap is not allowed")
        if args.work_root and not os.path.isdir(args.work_root):
            raise UsageError(f"--work-root {args.work_root}: not a folder")
        if kind == "agent":
            cases_path = args.cases or default_cases_path(skill, name)
            check_not_loaded(cases_path, "the case file")
        else:
            cases_path = args.cases or os.path.join(skill, "evals", "cases.toml")
        cases = load_cases(cases_path)
        with open(cases_path, encoding="utf-8") as fh:
            support = parse_support(fh.read())
        support_root = os.path.abspath(args.support_root) if args.support_root else None
        if support:
            support_root = support_root or (layer_root(skill) if kind == "agent" else skill)
            check_support(support, support_root, cases)
    except UsageError as exc:
        print(f"skill-eval: {exc}", file=sys.stderr)
        return 2
    plan = build_plan(skill, cases, model=args.model, repeat=args.repeat, max_turns=args.max_turns,
                      max_cost_run=args.max_cost_run, max_cost_total=args.max_cost_total, claude=args.claude,
                      kind=kind, name=name, support=support)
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
                          raw_dir=args.raw_dir, log=lambda s: print(s, flush=True), kind=kind, name=name,
                          support=support, support_root=support_root)
    day = today or datetime.date.today().isoformat()
    results = os.path.join(os.path.dirname(os.path.abspath(cases_path)), "results") if kind == "agent" else None
    path = write_result(skill, args.model, day, render_result(data, day), results)
    print(f"\nresult: {path}\nspent: ${data['spent']:.4f} of ${args.max_cost_total:.2f}")
    if data["stopped"]:
        print(f"stopped early: {data['stopped']}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
