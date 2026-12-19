# Deal-Exchange Rebalancing — Louis's Rulings (Dec 19, 2026)

Louis ruled on all five of the committee synthesis's open questions
on a voice call, Dec 19, 2026. These rulings are the design of record
alongside `SYNTHESIS.md`. Where a ruling goes against the synthesis
recommendation, the ruling governs and the synthesis text is NOT
edited to hide it — the divergence is recorded here and in the
synthesis's rulings addendum.

**Status: design FINAL — all five rulings complete, no revisit
flags open. The build is NOT commissioned: it starts only on Louis's
explicit start signal.** Committee step 0 — stop the adaptive
rebalancer's writes into `Bot.budget_percentage` — is part of the
build scope. Separately, Louis directed an immediate equal-share
reset of his own bots' percentages (Q3) on the same call; that
action is executed outside the build.

## Q1 — Lender selection: BEST-FIT (committee recommendation accepted)

Percentage cover stays: lenders surrender integer deals totalling at
least the borrower's per-deal slice. The lender is chosen best-fit —
the lender whose deals cover the borrow with the least waste — NOT
most-available-first. In the synthesis's worked example,
most-available-first degraded the group's allowances 35 → 28 → 26
across successive borrows; best-fit held them at 34.

## Q2 — Unequal per-deal sizes: 1:1 COUNTS, shares fall out (committee recommendation accepted)

When bots' per-deal sizes differ, the exchange moves deal counts one
for one and the effective percentages simply fall out of the counts.
No dollar-conservation machinery beyond the dust ledger's edge
handling (fractional cover residue).

## Q3 — Legacy `budget_percentage` pollution: FORCE COMPLIANCE, equal-share reset for Louis's own bots (committee recommendation NOT taken)

The committee recommended a read-only audit first — disclose which
stored values may be rebalancer-written, leave the values operative,
reset only on Louis's direction. Louis gave the opposite direction,
and settled the details the same day (Dec 19, 2026, after a
plain-language walkthrough). The ruling, in its final form:

- **Immediate equal-share reset (Louis's own bots).** While
  everything is paper and the cleanup is cheap, Louis's own bots in
  his rebalancing groups are set to an EQUAL percentage each: the
  same share of the group's max percentage, as if linked in the
  rebalancer and dragged to equal. Louis directed this on the call
  as a separate immediate action; it is executed outside the build.
- **Users keep individual control going forward.** After the reset,
  users — Louis included — keep the ability to adjust individual
  bot percentages; unequal shares remain allowed. The equal split
  is a cleanup starting point, not a constraint.
- **Planes in flight.** The principle applies to ANY percentage
  change, including a user's own edits, in Louis's terms: open
  deals are planes in flight; new deals go by the new HARD NUMBERS
  (the current configured percentages). Nothing retroactively
  re-prices or re-sizes an open deal.
- **Forced compliance stands as the general mechanism.** At build
  time, other or polluted stored values are forced to comply with
  the new system rather than preserved, per the original direction:
  set the bots to what the new setting would be instead of trusting
  values the old rebalancer may have written.

His stated basis for acting immediately: the accounts currently
hold only paper trading — there are no live trades — so the cleanup
is cheap now.

## Q4 — Demand evidence: OVERRULED — demand is assumed at cap-reach

The committee recommended borrowing only on live demand evidence (a
pair evaluated this cycle and blocked solely by the cap). Louis
rejected the evidence gate: as soon as a bot reaches its cap, demand
is ASSUMED and the borrow kicks in right then, if a lender is
available, so the bot never misses the next potential deal. Do not
reintroduce a blocked-pair or evaluated-pair precondition.

The committee's pacing defaults were not addressed in this ruling
and stand as defaults: borrowing may repeat within a pass until no
exchange is possible; give-backs reverse one borrowed deal per
cycle.

## Q5 — Lend strength (Light/Medium/Heavy): RETIRED (committee recommendation accepted in full)

The lend-strength setting retires with the percent engine. It has no
meaning in the slot exchange and governs nothing in the new design.
Provenance, in the substance of Louis's words: the percent-first
approach and its complications came from a previous agent and were
never his vision for rebalancing.

---

## What this settles

- The synthesis's design stands as amended by Q3 and Q4 above.
- Build scope includes step 0 (stop the config writes) and the Q3
  forced-compliance mechanism for other/polluted values at build
  time. The Q3 equal-share reset of Louis's own bots is a separate
  immediate action, directed Dec 19 and executed outside the build.
- Nothing here authorizes a build, a deploy, or any production
  change. The start signal is Louis's.
