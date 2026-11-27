---
title: "Launch: a readiness gate, three kinds of channel, staged release, and the week after"
type: "rule"
category: "business"
---

For the first release of a product and for every later release worth announcing. It starts when the
thing works and ends a week after it is public. Shipping the build is `workflows/repo-workflow/releases.md`;
this note is about people finding out.

**Status of this note:** a method. It promises no attention; it makes sure the release is ready,
the channels are allowed and what happened is written down.

## 1. Readiness gate

Three questions, answered in writing before a date is set:

- **Does it do one clearly named job?** Not several jobs partly.
- **Would the intended user choose it,** not merely put up with it to be helpful?
- **Is that one job whole?** No stub the user runs into in the first session.

Two ways to fail the gate from opposite sides: polishing in private while nobody learns it exists,
and moving the date for one more feature. If the answer to any question is no, cut the scope until
one job is whole, and launch that.

## 2. Three kinds of channel

| kind | examples | use |
| --- | --- | --- |
| **Owned** | own site, mailing list, changelog, docs | Everything else leads here. It is the only kind whose rules you set |
| **Rented** | social platforms, marketplaces, app stores, forums | Reach now, on rules that change. Pick one or two where the buyers already are |
| **Borrowed** | someone else's newsletter, podcast, community, directory | Trust from their audience. Ask with something useful to them |

For every rented and borrowed channel, read its current rules on self-promotion on its own page
before posting, and record the rule and the date. This is criterion 4 of
`workflows/session/evidence-filter.md` again: a channel you may not use is not a channel.

## 3. Stages, each with an exit condition

| stage | who sees it | leaves the stage when |
| --- | --- | --- |
| **Internal** | people you ask one by one | They complete the one job without help |
| **Invited** | a list that signed up, let in in batches | The problems they report stop repeating, and the first of them pays or commits (where the model has a payment) |
| **Open** | everyone | — |

A small product may go through all three in a week. The stages are skipped only on purpose, with the
reason written down.

## 4. How loud

| change | announcement |
| --- | --- |
| New product, or a change in what it is for | Every channel chosen in section 2, on one day |
| New capability for existing users | The owned channels and the affected users |
| Fix or small improvement | The changelog |

A steady changelog is itself a signal that the product is alive. Spread announcements out instead of
releasing everything at once.

## 5. Launch day and the week after

**Before the day:** the page says what the thing is in its first line; the way to start or to sign up
works on a phone; analytics are in place; every announcement text is written and checked against the
project's facts; a person is free to answer all day.

**On the day:** announce on the owned channels first, then the others; answer every question the
same day; write down every problem and every question asked twice.

**The week after:** fix what was reported; turn questions asked twice into page or docs changes;
send the announcement once more to those who missed it; record in the project's vault what each
channel brought (visits, sign-ups, sales) and what you would not do again.
