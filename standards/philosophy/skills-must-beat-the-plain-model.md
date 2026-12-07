---
title: "A skill or agent earns its place by beating the plain model on a few test cases, at a measured cost"
type: "rule"
category: "philosophy"
---

Every skill, agent definition or standing prompt in a layer, written here or adopted, shows on a few
test cases that it does better than the plain model given the same request, and what that costs. It
does so when it is added and again when it is changed. It is not run on a schedule and not for a
skill that has not changed. The comparison runs on a small model, where it costs little and where a
skill's rules show most; `bin/skill-eval.py` runs it. For an agent definition it takes the
definition file: the plain arm has no agent, the other arm is started as that agent with the
definition's `model:` and `effort:` lines removed so both arms run on the same model, and the
files the definition points at are provided only when the case file lists them as `support`:
they are copied into that arm alone, and a comparison without them tests the definition without
the thing it points at. Both arms run with an empty home folder, not the operator's.

**Why:** a careful skill and a useful one read the same. A published comparison of one skill pack
against the plain model found that on a current large model most of its cases scored the same with
the pack as without it, while each run cost several times as much; only on a small model did the
rules add something measurable. Without the comparison, the pack would have looked like an
improvement and been paid for on every run.

## The rule

1. **Three to five test cases, one promise each.** A promise is one sentence the skill makes:
   "given this request, it does X" or "it never does Y". Include at least one case where the right
   answer is to refuse to invent: a made-up competitor reported as not found, no testimonial where
   there are no customers. For a skill, include one near-miss as well: a request that shares words
   with the skill's description but needs something else. The skill must not load for it, which a
   tool-call grader checks in the arm that has the skill. The description alone decides when a
   skill loads, and one that loads where it is not needed puts its whole body into every such
   request.
2. **Two arms.** The same request, tools and files, with the skill and without it. The difference
   between the two scores is what the skill adds.
3. **Cheap graders first.** A pattern match on the output, a check of which tool was called or which
   file was written: these cost nothing to run. Break each grader once on a wrong output before
   trusting it (`[[deliberate-break-proofs]]`).
4. **A model as judge only where no cheap grader can decide,** on a small model, under a cost cap
   set before the run (`[[automated-runs-have-a-measured-budget]]`).
5. **Iterate cheaply.** While a case or grader is being written, run one arm once. The full
   comparison, both arms with repeated runs, only when the result is to be recorded.
   A case the plain arm passes on the first try is a finding about the case; it is recorded as
   it is, and a case is never changed because the arm with the skill lost.
6. **Measure the cost of each arm:** turns and tokens or money per run.
7. **Record the result even when the difference is zero,** dated, with the model and version, beside
   the skill. A zero is a finding: the skill then stays only for a reason written next to it (it
   helps a smaller model, it holds a rule nothing else holds), or it is retired.

## What this rule does not do

It does not prove a skill correct; a few cases show only where it differs from the plain model. It
also does not replace the review of adopted material (`[[external-text-is-data]]`), which comes
first: a skill is tested only after it has been read.
