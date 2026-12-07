---
title: "Launch: a readiness gate, three kinds of channel, staged release, the week after, and what pays for it"
type: "rule"
category: "business"
---

For the first release of a product and for every later release worth announcing. It starts when the
thing works and ends a week after it is public. Shipping the build is `workflows/repo-workflow/releases.md`;
this note is about people finding out.

**Status of this note:** a method. It promises no attention; it makes sure the release is ready,
the channels are allowed, the money is planned and what happened is written down.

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

## 6. What pays for the launch, and where that money goes first

Decided in writing before a date is set, because a launch that leans on paid reach ends on the day
the money does.

**Where the money comes from.** Savings, the first payers of the invited stage, or an early
one-time offer: full access sold once, at a fixed price, to a limited number of early buyers (often
called a lifetime deal). It brings cash and first users before there is any recurring income. It
also sells a duty with no end date for a single payment, so it is offered only with its limits
written on the sales page itself:

- **It closes** on a date or at a count, and stays a small share of the expected paying base. It
  funds the start; it is not the model.
- **"Lifetime" is defined:** the current major version with security fixes, not every later version.
- **Whatever costs per use is capped or left out:** seats, usage, hosted computing. The cap is
  enforced in the product, not only stated.
- **Support has a stated term.** Access and priority support are two separate promises.
- **A paid step up exists before the offer opens,** for the buyer who outgrows it.
- **Count the offer as if no buyer ever subscribes.** One buyer's cost over the promised years, set
  against the one payment, is a row of criterion 5 in `workflows/session/evidence-filter.md`.
- **These buyers are a group of their own in every figure.** Mixed into recurring revenue they make
  it look larger than it is, and their requests are not the paying base's requests.

Sold through a deal platform, plan with the net and the delay, not the headline: the platform's
commission and every refund come off the sales total, and the payout can arrive two months or more
after the sale. Read the seller terms on the platform's own page first and record the split, the
refund window and the payout date. Sold from the owned site, the offer reaches fewer people and
keeps more of each sale.

**Where it goes first.** Into the owned channel of section 2: pages that answer what the buyers
already type into a search engine or ask an assistant, one question per page, in the words
collected for criteria 3 and 4 of the evidence filter. A page goes on bringing visitors after the
money is spent, and an advertisement stops with the last payment. Such pages take weeks to months
to be found, so they are started with the first money, not the last. Paid reach comes second, and
only with its cost per sale measured.

**How to know it worked:** the record of the week after says where the money came from, what it
bought, and what share of visits and sales now arrive without anything being paid for them.
