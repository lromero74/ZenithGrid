# Deal-Exchange Rebalancing — Louis's Rulings (Dec 19, 2026)

Louis ruled on all five of the committee synthesis's open questions
on a voice call, Dec 19, 2026. These rulings are the design of record
alongside `SYNTHESIS.md`. Where a ruling goes against the synthesis
recommendation, the ruling governs and the synthesis text is NOT
edited to hide it — the divergence is recorded here and in the
synthesis's rulings addendum.

**Status: design FINAL, except the Q3 implementation details, which
are flagged for a later revisit with Louis (the direction itself is
confirmed). The build is NOT commissioned: it starts only on Louis's
explicit start signal.** Committee step 0 — stop the adaptive
rebalancer's writes into `Bot.budget_percentage` — is part of the
build scope.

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

## Q3 — Legacy `budget_percentage` pollution: FORCE COMPLIANCE (committee recommendation NOT taken)

The committee recommended a read-only audit first — disclose which
stored values may be rebalancer-written, leave the values operative,
reset only on Louis's direction. Louis gave the opposite direction:

- When the new design lands, set the bots on his paper and live
  accounts to what the new setting would be: force the stored
  configuration to comply with the new system rather than preserving
  values the old rebalancer may have written.
- Deals already open keep their current frozen settings and fall
  off naturally as they close. Nothing retroactively re-prices or
  re-sizes an open deal.

His stated basis: the accounts currently hold only paper trading —
there are no live trades — so forcing compliance now carries low
stakes. **Flagged for revisit:** the implementation details of the
forced reset (exact mechanics, sequencing, verification) are to be
worked out with Louis later; the direction itself is confirmed.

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
  forced-compliance reset, whose details need the flagged revisit
  before implementation.
- Nothing here authorizes a build, a deploy, or any production
  change. The start signal is Louis's.
