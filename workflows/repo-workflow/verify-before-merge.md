---
title: "Repo workflow: verify before merge, on the target platform, by someone other than the builder"
type: "reference"
category: "repo-workflow"
---

> Part of `workflows/repo-workflow/README.md`. Binds every repository whose work is built by agents and merged
> by a reviewer. It closes the gap between "every check is clean" and "the product does what the owner meant".

## Why

In the case that led to this note, six issues were merged on one day with every test, lint and repository check
clean; the result looked nothing like the agreed prototype and a row of buttons collapsed on the first phone run.
The checks proved that the code agreed with itself and with the builder's own tests; nobody had looked at the
product on its platform, and the only review was a reading of the builder's own report. Each step below is the
cheapest one that closes one of the gaps that day showed.

## The gate, in order

1. **The builder's run ends with its own checks** as today, and with a report whose "Left" section is a list of
   issue stubs, each also filed in the branch as a backlog item of status draft. A thing left only in a report is
   lost (step 4 enforces it).
2. **The device check, on the target platform.** For a product with screens: the branch is built for the real
   platform (a phone simulator, not only a web review build), scripted journeys walk the area's main paths with
   real taps and typing, and every screen of the area is captured in the light and the dark scheme beside its
   prototype screen (`workflows/session/start-new-project.md` step 1c). It runs where the platform runs, as a
   script, not an agent: no tokens, minutes of machine time.
3. **The verifier**, an agent other than the builder (the `verifier` agent of the extended layer, or any agent in a
   fresh context on a cheaper model): it gets the issue, the spec and requirement IDs it names, the prototype, the
   diff and the device check's pictures, and **never the builder's report**. It tries to show that the work misses
   the intent, and returns pass or fail with findings. A finding of severity "blocks" stops the merge until it is
   fixed or the owner rules it acceptable. Budget: one run per branch, capped; a second round only for blocking
   findings.
4. **The merge queue.** Branches merge one at a time onto a temporary copy of the integration branch; the full
   checks run on the combined result; the integration branch moves only when they pass. The queue refuses a branch
   whose report lists a "Left" item that is not filed. Parallel runs are allowed only on provably disjoint files
   (`workflows/wave-dispatch/rails-must-be-provably-disjoint.md`); the queue catches what slips through.
5. **Requirement coverage, reported, not gated.** A check lists every `must` requirement of the touched area that no
   test names by its ID. The verifier reads it; the list is expected to shrink, issue by issue.

## The session

**One product thread per session.** Legal letters, a side business and the app in one session thin the reviewer's
judgment and lose detail in every summary. Work on another product goes to its own session.

## Cost

Built once per repository: the merge-queue and coverage scripts and the device-check script with its journeys.
Per branch: machine minutes for the device check and the queue, one capped verifier run on a cheaper model. The
owner's time goes into the review of the running app at the cadence the owner sets, not into reading reports.
