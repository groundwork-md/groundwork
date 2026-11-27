---
title: "A recurring agent job is written down in nine parts before it is scheduled, and most of its runs should end in 'checked, nothing to do'"
type: "rule"
category: "philosophy"
---

For anything an agent does on a schedule or a trigger: a weekly check, a daily watch, a review that
repeats. One-off runs are covered by `standards/philosophy/automated-runs-have-a-measured-budget.md`.

**Why:** a scheduled job without a stop condition runs until it costs money or annoys someone, and
one without memory does the same thing twice. Both look fine on the day they are set up.

## The nine parts

A job that cannot fill parts 6, 7 and 8 concretely is not ready to run.

| # | part | what it fixes |
| --- | --- | --- |
| 1 | **Purpose** | The one outcome the job protects or moves |
| 2 | **Check cadence** | How often it looks. Set by how fast the signal really changes, not by how often an update would be nice |
| 3 | **Acts when** | The condition for doing something, as opposed to looking and stopping |
| 4 | **Steps** | The ordered steps of one run |
| 5 | **Budget** | Tool calls, pages or spend per run, set before the first run |
| 6 | **Self-check** | What is verified before acting, so the job does not act on noise, a seasonal swing or a broken measurement |
| 7 | **Memory** | What it remembers between runs: the last run, what was already handled, a waiting period before the same thing is raised again. Where that state is stored |
| 8 | **Stop** | When it skips, halts, hands over to a person or switches itself off, and what it does on an error |
| 9 | **Output** | Where the result goes: a file, an issue, a draft, a message |

## Rules

- **Looking and acting are separate.** A job may look daily and act once a month.
- **Drafting is allowed; sending, publishing and spending need a person,** unless the maintainer has
  authorised that action for that job with a stated limit. A message that goes out in a person's
  name needs that person's approval of that exact message: one approval per message, kept in their
  own words, never one approval for a batch.
- **A signal too thin to be meaningful is not watched.** A weekly rate on a few dozen events is
  noise.
- **If nobody acts on the output, delete the job.**
- **One job first.** A second is added when the first has shown it earns its keep.
- **Every job can be switched off in one step,** and the note says how.
