# Adaptive Bot-Budget Allocation

The Bot Budget Rebalancer sliders set each bot's **target** allocation
(`bot_rebalancer_target_pct`). Saving writes the target straight into the
bot's live `budget_percentage`. With **Adaptive allocation** switched on for
a currency group, the monitor additionally moves budget between bots on its
own — reversibly, and never above the group's Max Total Allocation.

## When it moves money

A pass runs at most every 5 minutes per (account, currency) group, and only
when **both** of these hold. Passes are triggered two ways: every monitor-loop
iteration scans all due adaptive groups (so a group adapts even when none of
its member bots cycled recently), and each member bot's own cycle also offers
a pass — the 5-minute throttle keeps the two triggers from doubling up:

- A **borrower** is full: open deals >= its effective max **at its target
  budget** (soft-ceiling max for the target budget when the soft ceiling is
  enabled, else configured max deals). Capacity is judged at target, not at
  the live budget: a bumped borrower's live ceiling already includes the
  loan, so judging it there would hand the loan back every other pass.
- A **lender** is idle: below capacity with unused target share.

If every bot is below capacity there is no contention and the pass is a
no-op — targets stand as-is.

## How much moves

- The borrower asks for **one more soft-ceiling-sized deal** above its
  target (two at Heavy). Loans do not stack: every pass recomputes from
  targets, so a borrower holds at most its ask above target.
- The lender gives down to a **floor of one soft-ceiling deal**: the same
  per-deal cost the soft-ceiling calculation uses
  (`largest minimum order × DCA multiplier`, as % of aggregate, with the
  minimum sampled from the first pair per quote currency). Both paths call
  `largest_quote_minimum` and `soft_ceiling_max` in
  `app/trading_engine/soft_ceiling_config.py`, so there is exactly one
  formula for "what a deal costs".
- Lender spare is measured against the **target** budget: utilization is
  reported against the live budget and converted before the engine sees it. A bot that cannot afford even
  one deal at its target never lends; unknown minimums/aggregate/utilization
  fail closed (that bot sits the pass out).

## Lend strength (Light / Medium / Heavy)

Each group has a strength setting (Medium by default) that scales both sides
of the trade above. The one-deal floor is inviolable at every level — a
lender always keeps enough for one fresh trade:

- **Light** — borrowers still ask one deal per pass, but lenders keep a
  **two-deal** reserve. For when you want gentle help that leaves lenders
  room for at least one extra deal of their own.
- **Medium** — the original behavior: one-deal asks, one-deal reserve.
- **Heavy** — borrowers ask **two deals** per pass; lenders still keep their
  one-deal reserve. For when a full bot should catch up fast.

Unknown values fail closed to Medium, and pre-migration groups (which have
no stored setting) behave as Medium.
- Multiple borrowers split the spare pro-rata. Totals are conserved, so the
  group can never exceed Max Total Allocation by construction.

## Reversibility

Every pass recomputes from the slider targets — nothing is remembered. When
the borrower cools off or the lender gets busy again, the next pass puts
everyone back toward target automatically. Adjustments under 0.05pp snap to
target so the live budget does not churn over noise.

## Coherence with the overweight gate

The overweight gate compares deployed capital against the **live** budget,
not the slider target (they are equal when adaptive is off, via the save
write-through). A temporary adaptive bump therefore raises what the bot may
deploy instead of getting the bot gated for using it.

## UI

With adaptive on, each slider keeps showing the draggable **target**, plus:

- a white tick on the track at the **live** allocation,
- a `live%` readout with `tgt x` beside it,
- a `+x.x` boost pill (borrower) or `−x.x` lent pill (lender),
- an `Adaptive • live` badge in the group header while any bot is moved
  (`Adaptive` alone when everything sits at target).

## Ops notes

- Toggle per group, persisted on `BotRebalancerGroup.adaptive_enabled`
  (migration `104_rebalancer_adaptive_enabled`, default off). The save API
  accepts `adaptive_enabled`; omitting it leaves the stored value alone.
- Strictly account-scoped: a pass reads and writes one `account_id` only.
- Best-effort by design: a failed pass logs a warning and never breaks the
  bot's monitor cycle.
