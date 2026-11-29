---
title: "Revenue model: map how competitors charge, generate models they cannot follow, test each with numbers, then choose"
type: "rule"
category: "session"
---

Decides **who pays, for what, when and how much** for an idea. It runs inside the evidence filter
(`evidence-filter.md`), after criteria 1 to 4 and before criterion 5: its input is the case study's
competitor table, and its output is the model whose numbers criterion 5 then checks.

**The aim is to win on the shape of the deal, not on a lower number.** Charging less for the same
thing in the same way is a price war, and the side with more money wins it. A model the competitor
cannot adopt without cutting into its own income is not a price war, even when the buyer ends up
paying less.

**Status of this note:** a method. The pattern lists below are prompts for generating options. They
are craft, not research, and prove nothing about a market. What holds in a given market is settled
with sourced figures in the case study.

## 1. Map how every competitor charges, and what that forces on them

Extend the competitor table with five columns, each `[V]` from their own pricing page or terms:

| column | question |
| --- | --- |
| Payer | Who hands over the money: the user, the user's customer, the user's employer, an advertiser, a supplier? |
| Unit | What is counted: a seat, a month, a use, a transaction, a result, a licence, a tier? |
| Timing | Once, recurring, prepaid, after the result, on renewal? |
| What is free | And what does the free part exist to sell? |
| What the model forces | The behaviour their income depends on (see below) |

The last column is the one that pays. Every model commits its owner to something:

- A subscription needs the buyer to keep paying in months they do not use it.
- A price per seat makes the buyer's own growth more expensive.
- An ad-funded product serves the advertiser first, and needs attention more than results.
- A commission on each transaction invites both sides to deal directly.
- A free tier funded by investors needs growth before income, and changes when the money runs out.
- A model built on people (consulting, managed service) cannot drop its price below its wage cost.
- A hosted product carries a server cost per user that a local one does not.

**Then collect what their buyers resent paying for,** in the buyers' own words with links: the same
complaint evidence as criterion 3, read for the deal instead of the product. Lay them out as
complaint against competitor, a link in every filled cell: a complaint found at several competitors
is structural, a cost of the market's usual deal rather than of one product. A competitor with few
reviews is recorded with its count, because a scarcity of reviews is a finding, not an empty cell.

| complaint, in the buyers' words | competitor A | competitor B | competitor C |
| --- | --- | --- | --- |
| reviews read (count, date) | | | |

## 2. Generate at least six candidates, two of them unlike anything in the table

Vary one axis at a time. Write every candidate down before judging any.

- **Change the payer.** Who gains when the buyer succeeds, and would pay instead: the buyer's
  customer, a supplier who wants the lead, an employer, an insurer, a public funder, a sponsor?
- **Change the unit.** Charge for the result instead of the access; for the transaction instead of
  the month; for capacity instead of seats; one fixed price for what others meter.
- **Change the timing.** Once instead of monthly. Prepaid credits. Payment after the result. A
  yearly licence with a perpetual fallback.
- **Change what is free.** The tool is free and the hosting, the support, the compliance paperwork,
  the data or the integration is paid. The reader is free and the writer pays.
- **Unbundle or bundle.** Sell the one job people use out of the expensive suite. Or sell it inside
  something they already buy, through whoever sells that.
- **Use a cost you do not have.** No server per user, no sales team, no office, automation where
  they employ people, the buyer's own infrastructure or keys: each makes a model affordable for you
  that would cost them their margin.
- **Change the channel.** White label for someone who already has the buyers, a revenue share, a
  licence to the aggregator instead of thousands of single sales.

Questions that produce the unusual ones:

- What does their best customer resent paying for?
- If this had to be free forever, where would the money come from?
- What would the version at ten times the price be, and who would buy it?
- Which of their costs do we not have, and what does that let us offer that they cannot?
- What would a buyer pay to never think about this problem again?

## 3. Put each candidate through five tests

One line of answer per test, with its evidence tag. A candidate that fails a test is dropped with
the reason kept.

1. **Do these buyers already pay this way for something?** A model nobody in this group has ever
   bought needs a named example from a neighbouring market, or it is a bet and is labelled as one.
2. **Can the strongest competitor copy it within a quarter without losing income?** If yes, it is a
   price war in disguise. The strong candidates are the ones that would cost them money to match.
3. **Do the numbers work?** One numbers file per surviving candidate, through the same unit
   economics as criterion 5: contribution, break-even as a share of the reachable buyers, cash
   needed, and the three what-ifs. Compare candidates on these, not on revenue alone.
4. **What does it oblige you to?** Holding other people's money, renewal and cancellation rules,
   store or marketplace commission, consent for advertising, tax treatment, invoicing across
   borders. A model that pulls in a regime the business cannot carry is dropped. The detail belongs
   to the regulatory step of `start-new-project.md`; here only the blockers.
5. **What does it force on us?** Read your own candidate the way step 1 read the competitors: what
   behaviour would your income depend on, and can you live with it?

**Never a model whose income depends on the buyer not noticing:** renewals that hide, cancellation
made hard, fees shown late. It fails test 5 by definition.

## 4. Three finalists side by side, one recommendation

| | model A | model B | model C |
| --- | --- | --- | --- |
| Who pays, for what, when | | | |
| Why the competitor cannot follow | | | |
| Break-even (share of reachable buyers) | | | |
| Cash needed before it pays for itself | | | |
| What must be true for it to work | | | |
| Largest risk | | | |
| Cheapest real test | | | |

Recommend one and name the fallback. The **cheapest real test** is the smallest way to see a buyer
choose this deal with real money or a signed commitment, where the business model allows one. The
maintainer decides. The decision, the two rejected finalists and the reasons go into the case study
under "Revenue model", and the chosen model's numbers become criterion 5.

## What this workflow does not do

It does not set the final price point (that comes from the competitor table and, later, from real
buyers), and it does not forecast revenue.
