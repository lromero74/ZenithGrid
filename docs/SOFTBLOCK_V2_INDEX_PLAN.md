# Soft-block v2 — house market-index view (plan)

Status: SHIPPED as v3.62.24 (frontend-only train, no restarts). Builds on
v1 (shipped v3.62.21) + v1.1 (shipped v3.62.23). Presentational only: no
new endpoint, no migration, no engine change. Review deltas from SPEC:
non-finite pnl excluded (finitePairs guard + test), amounts via shared
formatUsd (grouped), vacuous endpoint mock removed (guarantee lives in
the PnLChart wiring test), index renders whether soft-block is on or off
(spread self-hides with no blocked cohort; 30d window is backend-fixed).

## Goal

Turn the PnL-by-pair chart's ranking data into a small "house index" view:
the user's own market composite, so they can see at a glance whether the
market is carrying their bots or they are fighting it.

## Data (reuse, don't add)

- Source is the existing `GET /api/positions/realized-pnl?account_id=X&by_pair=1`
  payload: `{enabled, n, window_days: 30, pairs: [{product_id, pnl_usd, rank,
  blocked}]}`. Same per-account scope, same 30-day window, same cache.
- v2 derives three display values client-side from that payload (mirror, not
  authority — nothing here gates trading):
  1. **Index line**: equal-weighted composite of per-pair PnL over the
     window, plotted alongside the pair bars. Answers "is my market up?".
  2. **Breadth**: share of pairs with positive PnL (e.g. "7 of 12 green").
     Answers "is it one winner or broad strength?".
  3. **Probation spread**: gap between the blocked set's average and the
     unblocked average. Answers "are the blocks earning their keep?".
- If the endpoint is unreachable/empty, the view shows nothing (no invented
  baseline, no zero-line theater).

## UI

- Lives on the Positions Stats page near the PnL-by-pair chart: one index
  sparkline + two small readouts, theme-consistent slate, no new colors.
- Copy stays honest: "your pairs", "blocked cohort" — never "the market",
  never recommendations. Hover text reuses the v1.1 gentle-tradeoff voice.
- presents only; the soft-block handle/controls from v1 keep working
  unchanged underneath.

## TDD task breakdown (staff as lanes, each red-then-green)

1. `softBlockIndex.ts` pure math (composite, breadth, spread) +
   `softBlockIndex.test.ts`: empty input, single pair, all-blocked,
   ties, negative-only. No mocks (pure functions).
2. Component test: renders sparkline + readouts from a canned payload;
   renders nothing extra on empty payload; never calls the endpoint itself
   (uses the page's existing query data).
3. Wiring: read from the existing `useQuery(['soft-block'...])` cache key —
   no new fetch, no new polling interval.
4. Taste pass: reduced-motion respected, slate-only, honest copy review.

## Acceptance gates

- `npx tsc --noEmit` clean; full vitest green except the banked
  pre-existing DCABudgetConfigForm ratchet (split tracked separately).
- Backend suite untouched (no backend change); flake8 on touched files.
- Adversarial review by a subagent that didn't write it, then a
  frontend-only train (build off-host → rsync → activate script), then
  public bundle-hash check.

## Explicit non-goals

- No index-based trading, no auto-tuning of N, no cross-account composites,
  no new persistence. Those are separate specs if ever wanted.
