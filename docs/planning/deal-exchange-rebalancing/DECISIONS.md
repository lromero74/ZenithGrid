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

## Q6 — Dust precision: EXACT RATIONAL persistence (committee ruling, Dec 20, 2026)

**Status note (Dec 20, 2026):** the build this file said was "not
commissioned" was commissioned by Louis's Dec 19 blanket go and is
COMPLETE (steps 0, 1a–1f, 2; QUEUE item 12). The group flag remains
OFF; enabling any group is Louis's own act. This ruling was made and
implemented BEFORE any group is enabled, at an external reviewer's
request, and is a precondition for that act.

**The case.** Participants A (target 1, max 3, open 3), B (2, 3, 2),
C (1, 3, 3). A borrows once from B: B surrenders one slot worth 2/3
points, A is credited 1/3, B holds 1/3 dust. C, also at cap, then
borrows against that dust alone — the zero-slot loan SYNTHESIS §4
adopts in so many words ("a lend whose need is fully met by dust
surrenders zero deals"). Reproduced against the merged code's actual
`plan_borrow`, `_dec`, and `derive_state`: with the original event's
exact fractions, C's loan funds; with the event as persisted —
every point value rounded by `_dec` into the ledger's NUMERIC(12,6)
columns — B's dust reads 333333/1000000, C's plan returns None, and
the stored replay breaks the derivation's own conservation identity
(Σ effective + Σ dust = 3999999/1000000 ≠ 4 = Σ configured targets).
PR #129 had already made same-pass and reload agree with each other;
the open question was which behavior is correct.

**Options weighed.** (a) Exact-fraction dust end-to-end: the ledger
persists rationals; derivation computes exactly; rounding only at
display/API boundaries. (b) Canonical rounded state: the stored
NUMERIC(12,6) values ARE the state and the denial is correct as
designed. (c) An epsilon/tolerance in the planner treating a
shortfall within rounding error as covered.

**Ruling: (a).** Migration 122 adds exact-rational columns
(`borrower_points_frac` on events; `points_frac`, `dust_spent_frac`,
`dust_created_frac` on legs) holding the canonical `str(Fraction)`
text. The single writer stores both copies from the same Fraction —
the *_frac columns are the derivation's source in both stacks (the
Rust mirror does checked, gcd-cross-cancelled i128 rational
arithmetic and fails soft to its nulls path on any parse/overflow
failure); the NUMERIC columns remain as rounded display copies, and
both ledger GETs serve the exact value with float conversion only at
the response edge. Readers fall back to the NUMERIC value for
pre-122 rows (frac NULL). The migration's backfill is
value-preserving — a row's frac text is Fraction(its stored
Numeric), the exact rational of the value already on record — so
history is not rewritten and no stored value moves by a single
micro-point; only future writes gain exactness. `_dec` rounding
survives only where the design always allowed it: display.

**Rationale.** (b) fails on the design's own text: member-b §6
mandates dust "kept in exact rational arithmetic internally (floats
displayed rounded to 2 dp only)" and SYNTHESIS §4 promises
conservation "at every step" and give-backs that reverse "exactly";
the 6-decimal column was a storage accident of migration 121, not a
decision, and under (b) whether a bot may borrow is decided by that
accident — including in the granting direction, where rounded-UP
dust (1/6 stored as 0.166667) would fund loans exact math denies,
minting percentage from nothing. The error also compounds under
(b): `plan_giveback`'s balance arithmetic manufactures spurious
shortfalls from independently rounded legs, leaking micro-points on
every lend/give-back cycle. (c) fails on the cover equation: an
epsilon that covers `need` with `dust = need − ε` makes
`dust_created` negative in `_solo_leg`, so each clamp mints up to ε
points per cycle, and the conservation identity stays broken on
stored replay forever; a tolerance would have to infect five planner
sites to stay consistent. Under (a) the pure engine, the stored
ledger, the give-back reversal, and both stacks' derivations are
the same arithmetic — the property every prior fix in this build
(PR #129 included) was converging on. The zero-slot loan itself is
not an anomaly to be designed away: B already surrendered a real
slot to create the dust, and C's deal is backed by that surrender.

**Explicit non-changes.** The event-level `dust_after` column stays
NULL with no frac twin (per-lender dust lives in the legs, by
design). Payload snapshots are unchanged — they already store exact
`str(Fraction)` derived strings and simply become consistent with
the derivation under this ruling.

**Deploy note.** Migration 122 must land before binaries that write
frac columns (the Python pass would fail on an un-migrated schema);
the repo's migration protocol (writers stopped, migrate, then
deploy) already orders this. Rolling back to a 121-era binary is
safe: it writes numeric-only rows, which the new readers derive via
the fallback — with rounded-state semantics for rows written during
the rollback window, and exact semantics resuming on re-deploy.

**Named pre-existing gap (not fixed by this ruling).** The
SYNTHESIS §4 dust write-down rule — a config edit that would strand
dust above the lender's new bound writes the excess down in the
ledger — is implemented nowhere in `deal_exchange*.py`. It was owed
under every option, zero-slot loans do not discharge it, and it
remains owed before or alongside any group enablement review.

---

## What this settles

- The synthesis's design stands as amended by Q3 and Q4 above.
- Build scope includes step 0 (stop the config writes) and the Q3
  forced-compliance mechanism for other/polluted values at build
  time. The Q3 equal-share reset of Louis's own bots is a separate
  immediate action, directed Dec 19 and executed outside the build.
- Nothing here authorizes a build, a deploy, or any production
  change. The start signal is Louis's.
