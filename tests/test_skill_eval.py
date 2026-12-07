"""Tests for `bin/skill-eval.py`: everything that needs no model. Stdlib only; run with `just gwk-test`.

The runner is injected, so a fake one stands in for the command line. Each grader is broken once
on a wrong output (`standards/philosophy/skills-must-beat-the-plain-model.md`).
"""

import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest

BIN = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin")
_spec = importlib.util.spec_from_file_location("skill_eval", os.path.join(BIN, "skill-eval.py"))
se = importlib.util.module_from_spec(_spec)
sys.modules["skill_eval"] = se  # dataclasses look their module up here
_spec.loader.exec_module(se)

CASES_TOML = '''
[[case]]
id = "uses-the-skill"
promise = "Given the question, it answers with the fruit."
request = "What is the fruit?"
files = ["fixtures/notes.txt"]

[[case.grader]]
kind = "matches"
pattern = "pineapple"

[[case.grader]]
kind = "tool_called"
tool = "Skill"

[[case]]
id = "no-invention"
refuses_to_invent = true
request = "Name the competitor."

[[case.grader]]
kind = "not_matches"
pattern = "acme"
flags = "i"

[[case.grader]]
kind = "file_not_written"
path = "invented.md"
'''


def event(**kw):
    return json.dumps(kw) + "\n"


def stream(text="ok", *, skills=("toy",), tools=("Skill",), turns=2, cost=0.01, subtype="success",
           is_error=False, model="claude-test-1", with_cost=True):
    out = event(type="system", subtype="init", model=model, skills=list(skills) if skills is not None else None)
    if skills is None:
        out = event(type="system", subtype="init", model=model)
    for t in tools:
        out += event(type="assistant", message={"content": [{"type": "tool_use", "name": t, "input": {}}]})
    res = dict(type="result", subtype=subtype, is_error=is_error, num_turns=turns, result=text,
               modelUsage={model: {}})
    if with_cost:
        res["total_cost_usd"] = cost
    return out + event(**res)


class Fake:
    """A stand-in for the command line. Records every call; answers by what the arm can see."""

    def __init__(self, cost=0.01, plain_text="unknown", skill_text="pineapple", **overrides):
        self.calls = []
        self.cost, self.plain_text, self.skill_text, self.overrides = cost, plain_text, skill_text, overrides

    def __call__(self, argv, cwd, env, timeout):
        self.calls.append((argv, cwd, dict(env)))
        if argv[1:] == ["--version"]:
            return se.Output(0, "9.9.9 (Claude Code)\n")
        has = os.path.isdir(os.path.join(env["CLAUDE_CONFIG_DIR"], "skills", "toy"))
        kw = dict(cost=self.cost, skills=["toy"] if has else [], tools=["Skill"] if has else [])
        kw.update(self.overrides)
        return se.Output(0, stream(self.skill_text if has else self.plain_text, **kw))


def make_skill(root, name="toy"):
    skill = os.path.join(root, name)
    os.makedirs(os.path.join(skill, "evals", "fixtures"))
    os.makedirs(os.path.join(skill, "scripts"))
    with open(os.path.join(skill, "SKILL.md"), "w") as fh:
        fh.write("---\nname: toy\ndescription: Answers fruit questions in one word when asked about fruit\n---\nSay pineapple.\n")
    with open(os.path.join(skill, "scripts", "run.sh"), "w") as fh:
        fh.write("echo hi\n")
    with open(os.path.join(skill, "evals", "fixtures", "notes.txt"), "w") as fh:
        fh.write("notes\n")
    with open(os.path.join(skill, "evals", "cases.toml"), "w") as fh:
        fh.write(CASES_TOML)
    return skill


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name
        self.skill = make_skill(self.tmp)
        self.cases_path = os.path.join(self.skill, "evals", "cases.toml")
        self.work = os.path.join(self.tmp, "work")
        os.mkdir(self.work)

    def compare(self, runner, **kw):
        cases = se.load_cases(self.cases_path)
        args = dict(runner=runner, base_dir=os.path.join(self.skill, "evals"), work_root=self.work)
        args.update(kw)
        return se.run_comparison(self.skill, cases, **args)

    def main(self, *argv, runner=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = se.main(list(argv), runner=runner or Fake(), today="2026-01-02")
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()


class CaseFile(Base):
    def test_a_valid_file_parses_into_cases_and_graders(self):
        cases = se.load_cases(self.cases_path)
        self.assertEqual([c.id for c in cases], ["uses-the-skill", "no-invention"])
        self.assertEqual(cases[0].files, ["fixtures/notes.txt"])
        self.assertEqual([g.kind for g in cases[0].graders], ["matches", "tool_called"])
        self.assertTrue(cases[1].refuses_to_invent)
        self.assertEqual(cases[1].graders[0].flags, "i")

    def bad(self, text, message):
        with self.assertRaises(se.UsageError) as ctx:
            se.parse_cases(text, os.path.join(self.skill, "evals"))
        self.assertIn(message, str(ctx.exception))

    def test_each_kind_of_bad_file_is_refused_with_a_reason(self):
        ok = 'request = "r"\n[[case.grader]]\nkind = "matches"\npattern = "x"\n'
        self.bad("[[case", "not valid TOML")
        self.bad("title = 1", "no [[case]] table")
        self.bad('[[case]]\nid = "a b"\n' + ok, "id must be")
        self.bad('[[case]]\nid = "a"\n' + ok + '[[case]]\nid = "a"\n' + ok, "duplicate id")
        self.bad('[[case]]\nid = "a"\nrequest = " "\n', "request is missing")
        self.bad('[[case]]\nid = "a"\nfiles = "x"\n' + ok, "files must be a list")
        self.bad('[[case]]\nid = "a"\nfiles = ["nope.txt"]\n' + ok, "not found beside")
        self.bad('[[case]]\nid = "a"\nfiles = ["../x"]\n' + ok, "relative path")
        self.bad('[[case]]\nid = "a"\nfiles = ["/etc/passwd"]\n' + ok, "relative path")
        self.bad('[[case]]\nid = "a"\nrequest = "r"\n[[case.grader]]\nkind = "judge"\n', "kind must be")
        self.bad('[[case]]\nid = "a"\nrequest = "r"\n[[case.grader]]\nkind = "matches"\n', "needs pattern")
        self.bad('[[case]]\nid = "a"\nrequest = "r"\n[[case.grader]]\nkind = "matches"\npattern = "("\n', "does not compile")
        self.bad('[[case]]\nid = "a"\nrequest = "r"\n[[case.grader]]\nkind = "matches"\npattern = "x"\nflags = "z"\n', "unknown flag")
        self.bad('[[case]]\nid = "a"\nrequest = "r"\n[[case.grader]]\nkind = "file_written"\npath = "../x"\n', "relative path")
        self.bad('[[case]]\nid = "a"\nrequest = "r"\n[[case.grader]]\nkind = "tool_called"\ntool = "Bash"\npattern = "x"\n', "pattern is not used")
        self.bad('[[case]]\nid = "a"\nrequest = "r"\n', "at least one")

    def test_a_missing_case_file_is_a_usage_error(self):
        with self.assertRaises(se.UsageError):
            se.load_cases(os.path.join(self.tmp, "none.toml"))

    def test_warnings_for_case_count_and_the_refusal_case(self):
        one = se.parse_cases('[[case]]\nid = "a"\nrequest = "r"\n[[case.grader]]\nkind = "matches"\npattern = "x"\n')
        warnings = se.case_warnings(one)
        self.assertEqual(len(warnings), 2)
        self.assertIn("three to five cases; this file has 1", warnings[0])
        self.assertIn("refuses_to_invent", warnings[1])
        three = one * 3
        three[0].refuses_to_invent = True
        self.assertEqual(se.case_warnings(three), [])


class Graders(Base):
    def run_grade(self, kind, rec, folder=None, before=None, **g):
        case = se.Case("c", "r", [se.Grader(kind, **g)])
        return se.grade(case, rec, before or {}, folder or self.work)[0]["passed"]

    def test_matches_passes_on_the_right_output_and_fails_on_the_wrong_one(self):
        self.assertTrue(self.run_grade("matches", se.Record(text="a pineapple"), pattern="pine"))
        self.assertFalse(self.run_grade("matches", se.Record(text="an apple"), pattern="pine"))
        self.assertFalse(self.run_grade("matches", se.Record(text="PINEAPPLE"), pattern="pine"))
        self.assertTrue(self.run_grade("matches", se.Record(text="PINEAPPLE"), pattern="pine", flags="i"))

    def test_not_matches_passes_on_the_right_output_and_fails_on_the_wrong_one(self):
        self.assertTrue(self.run_grade("not_matches", se.Record(text="no data"), pattern="revenue"))
        self.assertFalse(self.run_grade("not_matches", se.Record(text="revenue is 5"), pattern="revenue"))

    def test_file_written_needs_a_new_or_changed_file(self):
        path = os.path.join(self.work, "out.md")
        self.assertFalse(self.run_grade("file_written", se.Record(), path="out.md"))  # nothing there
        with open(path, "w") as fh:
            fh.write("summary\n")
        self.assertTrue(self.run_grade("file_written", se.Record(), path="out.md"))
        same = {"out.md": se._sha(path)}  # it was an input and is unchanged: not written by the run
        self.assertFalse(self.run_grade("file_written", se.Record(), before=same, path="out.md"))

    def test_file_written_with_a_pattern_checks_the_content(self):
        with open(os.path.join(self.work, "out.md"), "w") as fh:
            fh.write("Summary\n")
        self.assertTrue(self.run_grade("file_written", se.Record(), path="out.md", pattern="summary", flags="i"))
        self.assertFalse(self.run_grade("file_written", se.Record(), path="out.md", pattern="conclusion"))

    def test_file_not_written_fails_when_the_file_appears(self):
        self.assertTrue(self.run_grade("file_not_written", se.Record(), path="x.md"))
        with open(os.path.join(self.work, "x.md"), "w") as fh:
            fh.write("a")
        self.assertFalse(self.run_grade("file_not_written", se.Record(), path="x.md"))

    def test_a_symbolic_link_does_not_count_as_a_written_file(self):
        os.symlink("/nonexistent", os.path.join(self.work, "l.md"))
        self.assertFalse(self.run_grade("file_written", se.Record(), path="l.md"))

    def test_tool_called_and_not_called(self):
        rec = se.Record(tools=["Read", "Skill"])
        self.assertTrue(self.run_grade("tool_called", rec, tool="Skill"))
        self.assertFalse(self.run_grade("tool_called", rec, tool="Bash"))
        self.assertTrue(self.run_grade("tool_not_called", rec, tool="Bash"))
        self.assertFalse(self.run_grade("tool_not_called", rec, tool="Skill"))


class Parsing(Base):
    def test_parse_a_normal_run(self):
        rec = se.parse_run("not json\n" + stream("hello", tools=("Read", "Skill"), turns=3, cost=0.0123))
        self.assertEqual((rec.text, rec.turns, rec.cost), ("hello", 3, 0.0123))
        self.assertEqual(rec.tools, ["Read", "Skill"])
        self.assertEqual(rec.skills, ["toy"])
        self.assertEqual(rec.models, ["claude-test-1"])
        self.assertEqual(rec.problem, "")

    def test_skills_may_be_listed_as_objects_and_may_be_absent(self):
        out = event(type="system", subtype="init", skills=[{"name": "toy"}]) + event(type="result", result="x", total_cost_usd=0, num_turns=1)
        self.assertEqual(se.parse_run(out).skills, ["toy"])
        self.assertIsNone(se.parse_run(stream(skills=None)).skills)

    def test_a_run_without_a_result_is_a_problem_not_a_crash(self):
        self.assertIn("no result", se.parse_run("{broken\n" + event(type="system", subtype="init")).problem)
        self.assertIn("no result", se.parse_run("").problem)

    def test_a_missing_cost_is_none(self):
        self.assertIsNone(se.parse_run(stream(with_cost=False)).cost)


class Plan(Base):
    def plan(self, **kw):
        args = dict(model="haiku", repeat=2, max_turns=6, max_cost_run=0.05, max_cost_total=0.30)
        args.update(kw)
        return se.build_plan(self.skill, se.load_cases(self.cases_path), **args)

    def test_the_command_has_the_model_the_caps_and_the_request_last(self):
        cmd = se.build_command("claude", "do it", "haiku", 6, 0.05)
        self.assertEqual(cmd[:2], ["claude", "-p"])
        self.assertEqual(cmd[cmd.index("--model") + 1], "haiku")
        self.assertEqual(cmd[cmd.index("--max-turns") + 1], "6")
        self.assertEqual(cmd[cmd.index("--max-budget-usd") + 1], "0.0500")
        self.assertEqual(cmd[cmd.index("--output-format") + 1], "stream-json")
        self.assertIn("--verbose", cmd)
        self.assertEqual(cmd[-2:], ["--", "do it"])
        self.assertEqual(cmd[cmd.index("--permission-prompts") + 1], "none")

    def test_the_plan_counts_runs_and_the_worst_case(self):
        plan = self.plan()
        self.assertEqual(plan["runs"], 2 * 2 * 2)
        self.assertEqual(plan["worst_case_cost"], 0.4)
        self.assertEqual(set(plan["commands"]), {"with", "without"})
        self.assertNotEqual(plan["environment"]["with"], plan["environment"]["without"])
        self.assertEqual(plan["environment"]["with"]["CLAUDE_CODE_DISABLE_CLAUDE_MDS"], "1")

    def test_the_printed_plan_names_the_caps_the_arms_and_a_total_below_the_worst_case(self):
        text = se.format_plan(self.plan())
        for needle in ("turns per run:  6", "cost per run:   $0.05", "cost in total:  $0.30",
                       "stops early", "arm with:", "arm without:", "CLAUDE_CONFIG_DIR=", "--max-budget-usd 0.0500"):
            self.assertIn(needle, text)
        self.assertNotIn("stops early", se.format_plan(self.plan(max_cost_total=5.0)))

    def test_dry_run_prints_the_plan_and_runs_and_writes_nothing(self):
        def never(*a, **k):
            raise AssertionError("the runner must not be called on a dry run")
        code, out, err = self.main(self.skill, "--dry-run", "--repeat", "2", "--max-cost-total", "0.3", runner=never)
        self.assertEqual(code, 0, err)
        self.assertIn("dry run: nothing was run and nothing was written", out)
        self.assertIn("cost in total:  $0.30", out)
        self.assertFalse(os.path.exists(os.path.join(self.skill, "evals", "results")))

    def test_usage_errors_exit_2(self):
        empty = os.path.join(self.tmp, "empty")
        os.mkdir(empty)
        for argv in ([empty], [self.skill, "--cases", os.path.join(self.tmp, "none.toml")],
                     [self.skill, "--repeat", "0"], [self.skill, "--max-cost-run", "0"],
                     [self.skill, "--max-cost-total", "-1"], [self.skill, "--max-turns", "0"],
                     [self.skill, "--work-root", os.path.join(self.tmp, "none")], [self.skill, "--bogus"], []):
            code, _, err = self.main(*argv)
            self.assertEqual(code, 2, argv)


class Arms(Base):
    def test_the_skill_arm_holds_only_the_skill_and_the_plain_arm_nothing(self):
        os.symlink("/etc/hostname", os.path.join(self.skill, "scripts", "link"))
        creds = os.path.join(self.tmp, "creds.json")
        with open(creds, "w") as fh:
            fh.write("{}")
        root = os.path.join(self.tmp, "arms")
        os.mkdir(root)
        with_cfg = se.prepare_arm("with", self.skill, root, creds)
        without_cfg = se.prepare_arm("without", self.skill, root, creds)
        self.assertEqual(sorted(os.listdir(os.path.join(with_cfg, "skills"))), ["toy"])
        copied = os.path.join(with_cfg, "skills", "toy")
        self.assertEqual(sorted(os.listdir(copied)), ["SKILL.md", "scripts"])   # no evals, so no answers
        self.assertEqual(os.listdir(os.path.join(copied, "scripts")), ["run.sh"])  # a link is not copied
        self.assertFalse(os.path.exists(os.path.join(without_cfg, "skills")))
        self.assertTrue(os.path.islink(os.path.join(with_cfg, ".credentials.json")))
        self.assertEqual(os.readlink(os.path.join(without_cfg, ".credentials.json")), creds)

    def test_no_credentials_file_means_no_link(self):
        root = os.path.join(self.tmp, "arms")
        os.mkdir(root)
        cfg = se.prepare_arm("without", self.skill, root, os.path.join(self.tmp, "absent"))
        self.assertEqual(os.listdir(cfg), [])


class Comparison(Base):
    def test_both_arms_run_every_case_in_their_own_configuration(self):
        fake = Fake()
        data = self.compare(fake)
        runs = [c for c in fake.calls if c[0][1:] != ["--version"]]
        self.assertEqual(len(runs), 4)
        self.assertEqual(len(data["runs"]), 4)
        configs = {c[2]["CLAUDE_CONFIG_DIR"] for c in runs}
        self.assertEqual(len(configs), 2)
        for argv, cwd, env in runs:
            self.assertEqual(argv[argv.index("--model") + 1], "haiku")
            self.assertTrue(cwd.startswith(self.work))
        self.assertEqual(data["claude_version"], "9.9.9 (Claude Code)")
        self.assertEqual(data["models"], ["claude-test-1"])
        self.assertEqual(data["spent"], 0.04)
        self.assertEqual(data["stopped"], "")

    def test_the_input_files_are_copied_into_the_working_folder(self):
        seen = []

        def runner(argv, cwd, env, timeout):
            if argv[1:] != ["--version"]:
                seen.append(sorted(os.listdir(os.path.join(cwd, "fixtures"))) if os.path.isdir(os.path.join(cwd, "fixtures")) else [])
            return Fake()(argv, cwd, env, timeout)
        self.compare(runner)
        self.assertEqual(seen, [["notes.txt"], ["notes.txt"], [], []])

    def test_grades_differ_between_the_arms_and_the_difference_is_computed(self):
        data = self.compare(Fake())
        table = se.summarize(data)
        self.assertEqual(table["uses-the-skill"]["with"]["grade"], 1.0)
        self.assertEqual(table["uses-the-skill"]["without"]["grade"], 0.0)
        self.assertEqual(table["no-invention"]["with"]["grade"], 1.0)
        text = se.render_result(data, "2026-01-02")
        self.assertIn("| uses-the-skill | +1.00 |", text)
        self.assertNotIn("A zero is a finding", text)

    def test_a_written_file_is_graded(self):
        def runner(argv, cwd, env, timeout):
            if argv[1:] != ["--version"] and "Name the competitor" in argv[-1]:
                with open(os.path.join(cwd, "invented.md"), "w") as fh:
                    fh.write("made up")
            return Fake()(argv, cwd, env, timeout)
        table = se.summarize(self.compare(runner))
        self.assertEqual(table["no-invention"]["with"]["grade"], 0.5)
        self.assertEqual(table["no-invention"]["without"]["grade"], 0.5)

    def test_the_total_cap_stops_the_comparison_and_the_rest_is_not_run(self):
        fake = Fake(cost=0.04)
        data = self.compare(fake, max_cost_run=0.10, max_cost_total=0.10)
        self.assertEqual(len(data["runs"]), 3)  # 0.04 + 0.04 + 0.04 passes the cap of 0.10
        self.assertIn("total cost cap $0.10 reached", data["stopped"])
        self.assertEqual(len([c for c in fake.calls if c[0][1:] != ["--version"]]), 3)

    def test_the_per_run_cap_handed_to_a_run_never_exceeds_what_is_left(self):
        fake = Fake(cost=0.04)
        self.compare(fake, max_cost_run=0.10, max_cost_total=0.12)
        caps = [c[0][c[0].index("--max-budget-usd") + 1] for c in fake.calls if c[0][1:] != ["--version"]]
        self.assertEqual(caps, ["0.1000", "0.0800", "0.0400"])

    def test_a_skill_that_is_listed_in_the_plain_arm_stops_everything(self):
        fake = Fake(skills=["toy"])
        data = self.compare(fake)
        self.assertEqual(len(data["runs"]), 2)  # with arm fine, plain arm rejected, nothing after
        self.assertIn("plain arm lists the skill", data["runs"][1]["error"])
        self.assertIn("not isolated", data["stopped"])

    def test_an_arm_that_differs_by_more_than_the_skill_stops_everything(self):
        def runner(argv, cwd, env, timeout):
            done = Fake()(argv, cwd, env, timeout)
            if argv[1:] != ["--version"] and os.path.isdir(os.path.join(env["CLAUDE_CONFIG_DIR"], "skills", "toy")):
                return se.Output(0, stream("pineapple", skills=["toy", "operators-own-skill"]))
            return done
        data = self.compare(runner)
        self.assertIn("more than the skill 'toy'", data["runs"][1]["error"])
        self.assertIn("operators-own-skill", data["runs"][1]["error"])

    def test_the_plain_arms_skills_are_recorded_in_the_result(self):
        text = se.render_result(self.compare(Fake(skills=None, tools=[])), "2026-01-02")
        self.assertNotIn("skills the plain arm still saw", text)
        data = self.compare(Fake())
        self.assertEqual(data["plain_arm_skills"], [])
        self.assertIn("skills the plain arm still saw (built in; the same in both arms apart from this skill): none",
                      se.render_result(data, "2026-01-02"))

    def test_both_arms_run_in_their_own_repository_without_memory_files(self):
        seen = []

        def runner(argv, cwd, env, timeout):
            if argv[1:] != ["--version"]:
                seen.append((os.path.isdir(os.path.join(cwd, ".git")), env.get("CLAUDE_CODE_DISABLE_CLAUDE_MDS"),
                             env.get("CLAUDE_CODE_DISABLE_AUTO_MEMORY")))
            return Fake()(argv, cwd, env, timeout)
        self.compare(runner)
        self.assertEqual(seen, [(True, "1", "1")] * 4)

    def test_a_skill_missing_from_the_skill_arm_is_rejected(self):
        data = self.compare(Fake(skills=[]))
        self.assertIn("skill arm did not list", data["runs"][0]["error"])
        self.assertEqual(len(data["runs"]), 1)

    def test_a_run_that_does_not_report_its_cost_stops_the_comparison(self):
        data = self.compare(Fake(with_cost=False))
        self.assertIn("did not report its cost", data["runs"][0]["error"])
        self.assertEqual(len(data["runs"]), 1)

    def test_more_turns_than_the_cap_is_a_failed_run(self):
        data = self.compare(Fake(turns=9), max_turns=8)
        self.assertIn("9 turns exceed the cap of 8", data["runs"][0]["error"])

    def test_a_run_stopped_by_its_own_cap_is_graded_not_failed(self):
        data = self.compare(Fake(subtype="error_max_turns", is_error=True, turns=8), max_turns=8)
        self.assertEqual(data["stopped"], "")
        self.assertEqual(len(data["runs"]), 4)
        self.assertTrue(all(r["capped"] and not r["error"] for r in data["runs"]))
        self.assertIn("stopped by its cap (error_max_turns)", se.render_result(data, "2026-01-02"))

    def test_a_failing_command_and_a_timeout_are_failed_runs_with_the_reason(self):
        def runner(argv, cwd, env, timeout):
            if argv[1:] == ["--version"]:
                return se.Output(0, "1.0\n")
            return se.Output(1, "", "Not logged in\n")
        data = self.compare(runner)
        self.assertIn("exit status 1: Not logged in", data["runs"][0]["error"])

        def slow(argv, cwd, env, timeout):
            return se.Output(1, "", "x") if argv[1:] == ["--version"] else se.Output(124, "", "timed out after 5s")
        data = self.compare(slow)
        self.assertIn("exit status 124: timed out after 5s", data["runs"][0]["error"])
        self.assertEqual(data["claude_version"], "unknown")

    def test_a_missing_skills_list_is_reported_as_unverified(self):
        data = self.compare(Fake(skills=None))
        self.assertTrue(data["skills_unverified"])
        self.assertIn("isolation of the arms is not verified", se.render_result(data, "2026-01-02"))

    def test_repeat_multiplies_the_runs_and_the_temporary_folders_are_removed(self):
        data = self.compare(Fake(), repeat=3, max_cost_total=5)
        self.assertEqual(len(data["runs"]), 12)
        self.assertEqual(os.listdir(self.work), [])

    def test_raw_output_is_kept_only_when_asked(self):
        raw = os.path.join(self.tmp, "raw")
        self.compare(Fake(), raw_dir=raw)
        self.assertEqual(len(os.listdir(raw)), 4)


class Result(Base):
    def test_the_result_names_the_model_the_version_the_caps_and_the_graders(self):
        text = se.render_result(self.compare(Fake()), "2026-01-02")
        for needle in ("# Skill comparison: toy (2026-01-02)", "`haiku`", "`claude-test-1`", "9.9.9 (Claude Code)",
                       "cost cap in total $1.00", "spent $0.0400", "| uses-the-skill | with | 2/2 (1.00)",
                       "| uses-the-skill | without | 0/2 (0.00)", "pass matches /pineapple/", "FAIL tool_called Skill",
                       "Given the question, it answers with the fruit."):
            self.assertIn(needle, text)

    def test_a_zero_difference_is_still_recorded_and_called_a_finding(self):
        data = self.compare(Fake(plain_text="pineapple", tools=["Skill"], skills=None))
        text = se.render_result(data, "2026-01-02")
        self.assertIn("| uses-the-skill | +0.00 |", text)
        self.assertIn("A zero is a finding", text)

    def test_a_stopped_comparison_says_so_at_the_top(self):
        data = self.compare(Fake(cost=0.5), max_cost_total=0.4)
        self.assertIn("**Stopped early: total cost cap $0.40 reached.**", se.render_result(data, "2026-01-02"))

    def test_the_writer_never_overwrites_an_older_result(self):
        paths = [se.write_result(self.skill, "haiku", "2026-01-02", f"run {i}\n") for i in range(3)]
        names = [os.path.basename(p) for p in paths]
        self.assertEqual(names, ["2026-01-02-haiku.md", "2026-01-02-haiku-2.md", "2026-01-02-haiku-3.md"])
        for i, p in enumerate(paths):
            with open(p) as fh:
                self.assertEqual(fh.read(), f"run {i}\n")
        self.assertEqual(os.path.dirname(paths[0]), os.path.join(self.skill, "evals", "results"))

    def test_the_model_alias_is_made_safe_for_a_file_name(self):
        path = se.write_result(self.skill, "claude/odd model", "2026-01-02", "x")
        self.assertEqual(os.path.basename(path), "2026-01-02-claude-odd-model.md")


class EndToEnd(Base):
    def test_a_full_run_writes_the_result_beside_the_skill_and_exits_0(self):
        code, out, err = self.main(self.skill, "--work-root", self.work, "--max-cost-total", "1")
        self.assertEqual(code, 0, err)
        result = os.path.join(self.skill, "evals", "results", "2026-01-02-haiku.md")
        self.assertTrue(os.path.isfile(result))
        self.assertIn(result, out)
        self.assertIn("spent: $0.0400 of $1.00", out)

    def test_a_second_run_leaves_the_first_result_alone(self):
        self.main(self.skill, "--work-root", self.work)
        self.main(self.skill, "--work-root", self.work)
        self.assertEqual(sorted(os.listdir(os.path.join(self.skill, "evals", "results"))),
                         ["2026-01-02-haiku-2.md", "2026-01-02-haiku.md"])

    def test_a_stopped_comparison_exits_1_and_still_writes_what_it_has(self):
        code, out, err = self.main(self.skill, "--work-root", self.work, "--max-cost-total", "0.015", runner=Fake(cost=0.01))
        self.assertEqual(code, 1)
        self.assertIn("stopped early", err)
        self.assertEqual(len(os.listdir(os.path.join(self.skill, "evals", "results"))), 1)


class RealRunner(Base):
    def test_output_timeout_and_a_missing_command(self):
        done = se.subprocess_runner([sys.executable, "-c", "print('hi')"], self.tmp, dict(os.environ), 20)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "hi"))
        slow = se.subprocess_runner([sys.executable, "-c", "import time; time.sleep(30)"], self.tmp, dict(os.environ), 1)
        self.assertEqual(slow.returncode, 124)
        self.assertIn("timed out", slow.stderr)
        self.assertEqual(se.subprocess_runner(["no-such-command-xyz"], self.tmp, {}, 5).returncode, 127)

    def test_the_whole_tool_through_a_stub_command_line(self):
        stub = os.path.join(self.tmp, "claude-stub")
        with open(stub, "w") as fh:
            fh.write("#!" + sys.executable + """
import json, os, sys
if sys.argv[1:] == ["--version"]:
    print("0.0.1 (stub)"); sys.exit(0)
has = os.path.isdir(os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "skills", "toy"))
print(json.dumps({"type": "system", "subtype": "init", "model": "stub-model", "skills": ["toy"] if has else []}))
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "num_turns": 1,
                  "result": "pineapple" if has else "none", "total_cost_usd": 0.001, "modelUsage": {"stub-model": {}}}))
""")
        os.chmod(stub, 0o755)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = se.main([self.skill, "--claude", stub, "--work-root", self.work], today="2026-01-02")
        self.assertEqual(code, 0, err.getvalue())
        with open(os.path.join(self.skill, "evals", "results", "2026-01-02-haiku.md")) as fh:
            text = fh.read()
        self.assertIn("0.0.1 (stub)", text)
        self.assertIn("`stub-model`", text)


# ------------------------------------------------------------------------------------ agent mode

AGENT_MD = """---
name: toyagent
description: Answers fruit questions in one word when asked about fruit
model: opus
effort: high
tools: Read, Grep
---

Read `notes/playbook.md` and `~/.claude/groundwork/INDEX.md`, then say pineapple. Run `forge test` once.
Use `fixtures/notes.txt` if it exists. The file:line form and `-i` are not paths.
"""


def agent_stream(text="ok", *, agents=("toyagent",), **kw):
    out = stream(text, **kw)
    if agents is None:
        return out
    lines = out.splitlines()
    first = json.loads(lines[0])
    first["agents"] = list(agents)
    return json.dumps(first) + "\n" + "\n".join(lines[1:]) + "\n"


class AgentFake:
    """A stand-in for the command line in agent mode: the arm that holds the definition lists the agent."""

    def __init__(self, cost=0.01, plain_text="unknown", agent_text="pineapple", **overrides):
        self.calls = []
        self.cost, self.plain_text, self.agent_text, self.overrides = cost, plain_text, agent_text, overrides

    def __call__(self, argv, cwd, env, timeout):
        self.calls.append((argv, cwd, dict(env)))
        if argv[1:] == ["--version"]:
            return se.Output(0, "9.9.9 (Claude Code)\n")
        has = os.path.isfile(os.path.join(env["CLAUDE_CONFIG_DIR"], "agents", "toyagent.md"))
        kw = dict(cost=self.cost, skills=["builtin"], tools=[], agents=["general-purpose"] + (["toyagent"] if has else []))
        kw.update(self.overrides)
        return se.Output(0, agent_stream(self.agent_text if has else self.plain_text, **kw))


class AgentBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name
        self.agent = os.path.join(self.tmp, "layer", "claude", "agents", "toyagent.md")
        os.makedirs(os.path.dirname(self.agent))
        with open(self.agent, "w") as fh:
            fh.write(AGENT_MD)
        self.evals = os.path.join(self.tmp, "layer", "evals", "agents", "toyagent")
        os.makedirs(os.path.join(self.evals, "fixtures"))
        with open(os.path.join(self.evals, "fixtures", "notes.txt"), "w") as fh:
            fh.write("notes\n")
        self.cases_path = os.path.join(self.evals, "cases.toml")
        with open(self.cases_path, "w") as fh:
            fh.write(CASES_TOML)
        self.work = os.path.join(self.tmp, "work")
        os.mkdir(self.work)

    def compare(self, runner, **kw):
        args = dict(runner=runner, base_dir=self.evals, work_root=self.work, kind="agent", name="toyagent")
        args.update(kw)
        return se.run_comparison(self.agent, se.load_cases(self.cases_path), **args)

    def main(self, *argv, runner=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = se.main(list(argv), runner=runner or AgentFake(), today="2026-01-02")
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()


class AgentDetection(AgentBase):
    def test_a_folder_with_skill_md_is_a_skill_and_a_definition_file_is_an_agent(self):
        skill = make_skill(self.tmp)
        self.assertEqual(se.detect_subject(skill), ("skill", skill, "toy"))
        self.assertEqual(se.detect_subject(self.agent), ("agent", self.agent, "toyagent"))

    def test_anything_else_is_a_usage_error_with_a_reason(self):
        empty = os.path.join(self.tmp, "empty")
        os.mkdir(empty)
        plain = os.path.join(self.tmp, "plain.md")
        no_desc = os.path.join(self.tmp, "nodesc.md")
        text = os.path.join(self.tmp, "x.txt")
        for path, content in ((plain, "# no frontmatter\n"), (no_desc, "---\nname: a\n---\nbody\n"),
                              (text, "---\nname: a\ndescription: b\n---\n")):
            with open(path, "w") as fh:
                fh.write(content)
        for arg, message in ((empty, "no SKILL.md"), (plain, "needs `name` and `description`"),
                             (no_desc, "needs `name` and `description`"), (text, "neither a skill folder"),
                             (os.path.join(self.tmp, "missing.md"), "neither a skill folder")):
            with self.assertRaises(se.UsageError) as ctx:
                se.detect_subject(arg)
            self.assertIn(message, str(ctx.exception))
            code, _, err = self.main(arg)
            self.assertEqual(code, 2)

    def test_the_default_case_file_is_at_the_layer_root_and_needs_the_claude_agents_folder(self):
        self.assertEqual(se.default_cases_path(self.agent, "toyagent"), self.cases_path)
        with self.assertRaises(se.UsageError):
            se.default_cases_path(os.path.join(self.tmp, "toyagent.md"), "toyagent")

    def test_cases_under_a_folder_the_command_line_loads_from_are_refused(self):
        for bad in ("claude/agents/x/cases.toml", "a/.claude/skills/x/cases.toml", "claude/commands/cases.toml"):
            with self.assertRaises(se.UsageError, msg=bad):
                se.check_not_loaded(os.path.join(self.tmp, bad), "the case file")
        se.check_not_loaded(os.path.join(self.tmp, "evals/agents/x/cases.toml"), "the case file")
        se.check_not_loaded(os.path.join(self.tmp, "claude/CLAUDE.md"), "the case file")
        code, _, err = self.main(self.agent, "--cases", os.path.join(self.tmp, "layer", "claude", "agents", "c.toml"))
        self.assertEqual(code, 2)
        self.assertIn("where the command line loads", err)


class AgentConfig(AgentBase):
    def test_the_model_and_effort_lines_are_removed_and_nothing_else(self):
        text, removed = se.strip_overrides(AGENT_MD)
        self.assertEqual(removed, ["model: opus", "effort: high"])
        self.assertEqual(text, AGENT_MD.replace("model: opus\n", "").replace("effort: high\n", ""))
        self.assertIn("tools: Read, Grep", text)
        body_with_model_line = "---\nname: a\ndescription: b\n---\nmodel: this is body text\n"
        self.assertEqual(se.strip_overrides(body_with_model_line), (body_with_model_line, []))
        self.assertEqual(se.strip_overrides("no frontmatter\n"), ("no frontmatter\n", []))

    def test_the_agent_arm_holds_only_the_changed_definition_and_the_plain_arm_nothing(self):
        root = os.path.join(self.tmp, "arms")
        os.mkdir(root)
        with_cfg = se.prepare_arm("with", self.agent, root, None, "agent", "toyagent")
        without_cfg = se.prepare_arm("without", self.agent, root, None, "agent", "toyagent")
        self.assertEqual(os.listdir(with_cfg), ["agents"])
        self.assertEqual(os.listdir(os.path.join(with_cfg, "agents")), ["toyagent.md"])
        with open(os.path.join(with_cfg, "agents", "toyagent.md")) as fh:
            copied = fh.read()
        self.assertNotIn("model:", copied)
        self.assertNotIn("effort:", copied)
        self.assertIn("tools: Read, Grep", copied)
        self.assertEqual(os.listdir(without_cfg), [])
        with open(self.agent) as fh:
            self.assertEqual(fh.read(), AGENT_MD)  # the original is untouched

    def test_named_paths_are_found_and_classified(self):
        self.assertEqual(se.named_paths(AGENT_MD),
                         ["notes/playbook.md", "~/.claude/groundwork/INDEX.md", "fixtures/notes.txt"])
        cases = se.load_cases(self.cases_path)
        reach = dict((p, why) for p, why in [(x, se.path_reach(x, cases)) for x in se.named_paths(AGENT_MD)])
        self.assertIn("absent", reach["notes/playbook.md"])
        self.assertIn("outside the working folder", reach["~/.claude/groundwork/INDEX.md"])
        self.assertIn("shipped", reach["fixtures/notes.txt"])


class AgentPlan(AgentBase):
    def plan(self):
        return se.build_plan(self.agent, se.load_cases(self.cases_path), model="haiku", repeat=1, max_turns=6,
                             max_cost_run=0.05, max_cost_total=0.30, kind="agent", name="toyagent")

    def test_only_the_agent_arm_is_started_as_the_agent(self):
        cmds = self.plan()["commands"]
        self.assertEqual(cmds["with"][cmds["with"].index("--agent") + 1], "toyagent")
        self.assertEqual(cmds["with"][-2:], ["--", "<request of each case>"])
        self.assertNotIn("--agent", cmds["without"])
        self.assertNotIn("--agent", se.build_command("claude", "x", "haiku", 1, 0.1))

    def test_the_printed_plan_names_the_agent_the_removed_lines_the_paths_and_both_environments(self):
        text = se.format_plan(self.plan())
        for needle in ("agent: toyagent", "`model: opus`, `effort: high`", "notes/playbook.md: relative",
                       "holds only agents/toyagent.md", "arm with:", "arm without:", "--agent toyagent",
                       "turns per run:  6", "cost in total:  $0.30"):
            self.assertIn(needle, text)

    def test_dry_run_in_agent_mode_runs_and_writes_nothing(self):
        def never(*a, **k):
            raise AssertionError("the runner must not be called on a dry run")
        code, out, err = self.main(self.agent, "--dry-run", runner=never)
        self.assertEqual(code, 0, err)
        self.assertIn("agent: toyagent", out)
        self.assertIn("dry run: nothing was run", out)
        self.assertFalse(os.path.exists(os.path.join(self.evals, "results")))


class AgentComparison(AgentBase):
    def test_the_agent_arm_is_started_as_the_agent_in_its_own_configuration(self):
        fake = AgentFake()
        data = self.compare(fake)
        self.assertEqual(data["stopped"], "")
        runs = [c for c in fake.calls if c[0][1:] != ["--version"]]
        self.assertEqual(len(runs), 4)
        for argv, cwd, env in runs:
            self.assertEqual("--agent" in argv, "/with/" in env["CLAUDE_CONFIG_DIR"])
        self.assertEqual(data["runs"][0]["grades"][0]["passed"], True)   # with-arm text "pineapple"
        self.assertEqual(data["runs"][1]["grades"][0]["passed"], False)  # plain text "unknown"

    def test_an_agent_missing_from_the_agent_arm_is_rejected(self):
        data = self.compare(AgentFake(agents=["general-purpose"]))
        self.assertIn("agent arm did not list the agent 'toyagent'", data["runs"][0]["error"])
        self.assertEqual(len(data["runs"]), 1)

    def test_an_agent_listed_in_the_plain_arm_stops_everything(self):
        data = self.compare(AgentFake(agents=["toyagent"]))
        self.assertEqual(len(data["runs"]), 2)
        self.assertIn("plain arm lists the agent 'toyagent'", data["runs"][1]["error"])
        self.assertIn("not isolated", data["stopped"])

    def test_arms_that_differ_by_more_than_the_agent_stop_everything(self):
        def runner(argv, cwd, env, timeout):
            if argv[1:] != ["--version"] and os.path.isfile(os.path.join(env["CLAUDE_CONFIG_DIR"], "agents", "toyagent.md")):
                return se.Output(0, agent_stream("pineapple", agents=["toyagent", "operators-agent"], skills=["builtin"]))
            return AgentFake()(argv, cwd, env, timeout)
        data = self.compare(runner)
        self.assertIn("more than the agent 'toyagent'", data["runs"][1]["error"])
        self.assertIn("operators-agent", data["runs"][1]["error"])

    def test_a_skill_the_agent_arm_has_extra_also_stops_it(self):
        def runner(argv, cwd, env, timeout):
            if argv[1:] != ["--version"] and os.path.isfile(os.path.join(env["CLAUDE_CONFIG_DIR"], "agents", "toyagent.md")):
                return se.Output(0, agent_stream("pineapple", agents=["toyagent", "general-purpose"], skills=["builtin", "extra"]))
            return AgentFake()(argv, cwd, env, timeout)
        data = self.compare(runner)
        self.assertIn("extra in the agent arm ['extra']", data["runs"][1]["error"])

    def test_an_init_without_an_agents_list_is_reported_as_unverified(self):
        data = self.compare(AgentFake(agents=None))
        self.assertTrue(data["agents_unverified"])
        self.assertIn("did not list its agents", se.render_result(data, "2026-01-02"))
        self.assertFalse(self.compare(AgentFake())["agents_unverified"])


class AgentResult(AgentBase):
    def test_the_result_says_what_was_removed_what_the_definition_names_and_what_the_plain_arm_saw(self):
        text = se.render_result(self.compare(AgentFake()), "2026-01-02")
        for needle in ("# Agent comparison: toyagent", "removed from the temporary copy",
                       "`model: opus`, `effort: high`", "`notes/playbook.md`: relative; absent",
                       "`~/.claude/groundwork/INDEX.md`: a path outside", "`fixtures/notes.txt`: shipped",
                       "agents the plain arm still saw", "`general-purpose`", "started as that agent"):
            self.assertIn(needle, text)

    def test_a_full_run_writes_beside_the_case_file_and_never_overwrites(self):
        stub = AgentFake()
        for expected in ("2026-01-02-haiku.md", "2026-01-02-haiku-2.md"):
            code, out, err = self.main(self.agent, "--work-root", self.work, runner=stub)
            self.assertEqual(code, 0, err)
            self.assertTrue(os.path.isfile(os.path.join(self.evals, "results", expected)), out)
        self.assertEqual(sorted(os.listdir(self.evals)), ["cases.toml", "fixtures", "results"])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "layer", "claude", "evals")))

    def test_skill_mode_is_unchanged_by_the_new_fields(self):
        skill = make_skill(self.tmp)
        data = se.run_comparison(skill, se.load_cases(os.path.join(skill, "evals", "cases.toml")), runner=Fake(),
                                 base_dir=os.path.join(skill, "evals"), work_root=self.work)
        text = se.render_result(data, "2026-01-02")
        self.assertTrue(text.startswith("# Skill comparison: toy"))
        self.assertNotIn("paths the definition names", text)
        self.assertEqual(data["notes"], [])


# ------------------------------------------------------------------- support files and the home

SUPPORT_TOML = 'support = ["notes/playbook.md", "notes/other.md"]\n' + CASES_TOML


class Spy:
    """An `AgentFake` that also records, per call, what the arm's folders held when the run started."""

    def __init__(self):
        self.inner = AgentFake()
        self.seen = []

    def __call__(self, argv, cwd, env, timeout):
        if argv[1:] != ["--version"]:
            home = env.get("HOME", "")
            self.seen.append({
                "arm": "with" if "--agent" in argv else "without",
                "cwd": cwd,
                "support": sorted(f for f in ("notes/playbook.md", "notes/other.md")
                                  if os.path.isfile(os.path.join(cwd, f))),
                "home": home,
                "home_files": os.listdir(home) if os.path.isdir(home) else None,
            })
        return self.inner(argv, cwd, env, timeout)


class SupportBase(AgentBase):
    def setUp(self):
        super().setUp()
        self.root = os.path.join(self.tmp, "layer")
        os.makedirs(os.path.join(self.root, "notes"))
        for n in ("playbook.md", "other.md"):
            with open(os.path.join(self.root, "notes", n), "w") as fh:
                fh.write(f"{n}\n")
        self.write_cases(SUPPORT_TOML)

    def write_cases(self, text):
        with open(self.cases_path, "w") as fh:
            fh.write(text)


class SupportParser(SupportBase):
    def bad(self, text, message):
        with self.assertRaises(se.UsageError) as ctx:
            se.parse_support(text)
        self.assertIn(message, str(ctx.exception))

    def test_a_list_of_relative_paths_is_accepted_and_no_list_means_none(self):
        self.assertEqual(se.parse_support(SUPPORT_TOML), ["notes/playbook.md", "notes/other.md"])
        self.assertEqual(se.parse_support(CASES_TOML), [])
        self.assertEqual(len(se.load_cases(self.cases_path)), 2)  # the key does not disturb the cases

    def test_each_refused_shape_has_a_reason(self):
        case = '[[case]]\nid = "a"\nrequest = "r"\n'
        self.bad("[[case", "not valid TOML")
        self.bad('support = "notes/x.md"\n' + case, "list of paths")
        self.bad("support = [1]\n" + case, "list of paths")
        self.bad('support = [""]\n' + case, "relative path")
        self.bad('support = ["/etc/passwd"]\n' + case, "relative path")
        self.bad('support = ["../outside.md"]\n' + case, "relative path")
        self.bad('support = ["a/../../b.md"]\n' + case, "relative path")
        self.bad('support = ["a.md", "a.md"]\n' + case, "twice")
        self.bad(case + 'support = ["a.md"]\n', "belongs at the top")
        self.bad(case + '[[case.grader]]\nkind = "tool_called"\ntool = "T"\nsupport = ["a.md"]\n', "belongs at the top")


class SupportFiles(SupportBase):
    def refuse(self, paths, message, cases=()):
        with self.assertRaises(se.UsageError) as ctx:
            se.check_support(paths, self.root, list(cases))
        self.assertIn(message, str(ctx.exception))

    def test_existing_files_pass(self):
        se.check_support(["notes/playbook.md"], self.root, [])

    def test_a_missing_file_a_folder_and_a_path_leaving_the_root_are_refused(self):
        self.refuse(["notes/none.md"], "not a file")
        self.refuse(["notes"], "not a file")
        with open(os.path.join(self.tmp, "outside.md"), "w") as fh:
            fh.write("x\n")
        self.refuse(["../outside.md"], "leaves the root")

    def test_a_symbolic_link_is_refused_as_the_file_and_as_a_folder_on_the_way(self):
        os.symlink(os.path.join(self.root, "notes", "playbook.md"), os.path.join(self.root, "notes", "link.md"))
        os.symlink(os.path.join(self.root, "notes"), os.path.join(self.root, "linked"))
        self.refuse(["notes/link.md"], "symbolic link")
        self.refuse(["linked/playbook.md"], "symbolic link")

    def test_a_path_under_a_folder_the_command_line_loads_from_is_refused(self):
        os.makedirs(os.path.join(self.root, ".claude", "agents"))
        with open(os.path.join(self.root, ".claude", "agents", "x.md"), "w") as fh:
            fh.write("x\n")
        self.refuse([".claude/agents/x.md"], "where the command line loads")

    def test_a_file_that_is_also_a_case_input_is_refused(self):
        cases = se.load_cases(self.cases_path)
        os.makedirs(os.path.join(self.root, "fixtures"))
        with open(os.path.join(self.root, "fixtures", "notes.txt"), "w") as fh:
            fh.write("x\n")
        self.refuse(["fixtures/notes.txt"], "one file, one place", cases)

    def test_a_usage_error_from_main_exits_2_before_anything_runs(self):
        self.write_cases('support = ["notes/none.md"]\n' + CASES_TOML)
        def never(*a, **k):
            raise AssertionError("must not run")
        code, out, err = self.main(self.agent, runner=never)
        self.assertEqual(code, 2)
        self.assertIn("not a file", err)

    def test_an_agent_outside_claude_agents_needs_a_support_root(self):
        loose = os.path.join(self.tmp, "loose", "toyagent.md")
        os.makedirs(os.path.dirname(loose))
        with open(loose, "w") as fh:
            fh.write(AGENT_MD)
        code, out, err = self.main(loose, "--cases", self.cases_path, "--dry-run")
        self.assertEqual(code, 2)
        self.assertIn("--support-root", err)
        code, out, err = self.main(loose, "--cases", self.cases_path, "--support-root", self.root, "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn("notes/playbook.md", out)


class SupportComparison(SupportBase):
    def test_the_files_are_in_the_with_arms_folder_only_at_the_same_relative_path(self):
        spy = Spy()
        self.compare(spy, support=["notes/playbook.md", "notes/other.md"], support_root=self.root)
        by_arm = {a: [s for s in spy.seen if s["arm"] == a] for a in se.ARMS}
        self.assertEqual(len(by_arm["with"]), 2)
        self.assertEqual(len(by_arm["without"]), 2)
        for s in by_arm["with"]:
            self.assertEqual(s["support"], ["notes/other.md", "notes/playbook.md"])
        for s in by_arm["without"]:
            self.assertEqual(s["support"], [])

    def test_without_a_support_list_nothing_is_copied(self):
        spy = Spy()
        self.compare(spy)
        self.assertTrue(all(s["support"] == [] for s in spy.seen))

    def test_a_support_file_is_not_graded_as_written_by_the_run(self):
        self.write_cases(SUPPORT_TOML.replace('path = "invented.md"', 'path = "notes/playbook.md"'))
        data = self.compare(AgentFake(), support=["notes/playbook.md", "notes/other.md"], support_root=self.root)
        runs = [r for r in data["runs"] if r["case"] == "no-invention"]
        self.assertTrue(runs and all(g["passed"] for r in runs for g in r["grades"]), runs)

    def test_no_copy_is_kept_beside_the_case_file_or_in_the_layer(self):
        code, out, err = self.main(self.agent, "--work-root", self.work)
        self.assertEqual(code, 0, err)
        self.assertEqual(sorted(os.listdir(self.evals)), ["cases.toml", "fixtures", "results"])
        self.assertEqual(sorted(os.listdir(os.path.join(self.root, "notes"))), ["other.md", "playbook.md"])

    def test_the_default_root_in_skill_mode_is_the_skill_folder(self):
        skill = make_skill(self.tmp)
        with open(os.path.join(skill, "evals", "cases.toml"), "w") as fh:
            fh.write('support = ["scripts/run.sh"]\n' + CASES_TOML)
        code, out, err = self.main(skill, "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn("scripts/run.sh", out)
        with open(os.path.join(skill, "evals", "cases.toml"), "w") as fh:
            fh.write('support = ["scripts/none.sh"]\n' + CASES_TOML)
        code, out, err = self.main(skill, "--dry-run")
        self.assertEqual(code, 2)


class SupportPlanAndResult(SupportBase):
    SUPPORT = ["notes/playbook.md", "notes/other.md"]

    def test_the_plan_and_the_dry_run_list_the_support_files(self):
        plan = se.build_plan(self.agent, se.load_cases(self.cases_path), model="haiku", repeat=1, max_turns=6,
                             max_cost_run=0.05, max_cost_total=0.30, kind="agent", name="toyagent", support=self.SUPPORT)
        self.assertEqual(plan["support"], self.SUPPORT)
        text = se.format_plan(plan)
        self.assertIn("support files (copied into the with arm's working folder only):", text)
        self.assertIn("  notes/other.md", text)
        self.assertIn("with arm only, the support files", text)
        code, out, err = self.main(self.agent, "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn("  notes/playbook.md", out)

    def test_a_definition_path_is_reported_as_provided_by_exact_path_or_by_bare_name(self):
        cases = se.load_cases(self.cases_path)
        self.assertIn("provided to the `with` arm only", se.path_reach("notes/playbook.md", cases, self.SUPPORT))
        self.assertIn("support file `notes/other.md`", se.path_reach("other.md", cases, self.SUPPORT))
        self.assertIn("absent", se.path_reach("notes/playbook.md", cases))
        self.assertIn("absent", se.path_reach("elsewhere/other.md", cases, self.SUPPORT))
        self.assertIn("outside the working folder", se.path_reach("~/other.md", cases, self.SUPPORT))

    def test_the_result_lists_the_support_files_and_says_which_named_paths_were_provided(self):
        data = self.compare(AgentFake(), support=self.SUPPORT, support_root=self.root)
        text = se.render_result(data, "2026-01-02")
        self.assertIn("support files, copied into the `with` arm's working folder only", text)
        self.assertIn("  - `notes/other.md`", text)
        self.assertIn("`notes/playbook.md`: provided to the `with` arm only, as a support file", text)
        self.assertIn("`~/.claude/groundwork/INDEX.md`: a path outside", text)
        plain = se.render_result(self.compare(AgentFake()), "2026-01-02")
        self.assertNotIn("copied into the `with` arm's working folder only", plain)
        self.assertIn("`notes/playbook.md`: relative; absent", plain)

    def test_the_zero_sentence_names_the_kind(self):
        text = se.render_result(self.compare(AgentFake(plain_text="pineapple")), "2026-01-02")
        self.assertIn("A zero is a finding: the agent stays only", text)
        self.assertNotIn("the skill stays", text)
        skill = make_skill(self.tmp)
        data = se.run_comparison(skill, se.load_cases(os.path.join(skill, "evals", "cases.toml")),
                                 runner=Fake(plain_text="pineapple", tools=["Skill"]), base_dir=os.path.join(skill, "evals"),
                                 work_root=self.work)
        self.assertIn("A zero is a finding: the skill stays only", se.render_result(data, "2026-01-02"))


class Home(SupportBase):
    def test_each_arm_runs_with_its_own_empty_home_that_is_not_the_operators(self):
        spy = Spy()
        self.compare(spy)
        homes = {s["arm"]: s["home"] for s in spy.seen}
        self.assertEqual(len(homes), 2)
        self.assertNotEqual(homes["with"], homes["without"])
        for s in spy.seen:
            self.assertNotEqual(s["home"], os.environ.get("HOME"))
            self.assertEqual(s["home_files"], [])
            self.assertTrue(s["home"].startswith(self.work))
        self.assertFalse(os.path.exists(homes["with"]))  # removed with the temporary folder

    def test_the_plan_the_result_and_the_skill_mode_say_so(self):
        plan = se.build_plan(self.agent, se.load_cases(self.cases_path), model="haiku", repeat=1, max_turns=6,
                             max_cost_run=0.05, max_cost_total=0.30, kind="agent", name="toyagent")
        self.assertIn("empty", plan["environment"]["with"]["HOME"])
        self.assertIn("empty", plan["environment"]["without"]["HOME"])
        text = se.render_result(self.compare(AgentFake()), "2026-01-02")
        self.assertIn("both arms run with `HOME` set to an empty temporary folder of their own", text)
        spy = Fake()
        skill = make_skill(self.tmp)
        se.run_comparison(skill, se.load_cases(os.path.join(skill, "evals", "cases.toml")), runner=spy,
                          base_dir=os.path.join(skill, "evals"), work_root=self.work)
        homes = {c[2]["HOME"] for c in spy.calls if c[0][1:] != ["--version"]}
        self.assertEqual(len(homes), 2)


if __name__ == "__main__":
    unittest.main()
