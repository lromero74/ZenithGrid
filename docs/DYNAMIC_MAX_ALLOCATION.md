# Dynamic Max Allocation (group-wide stress throttle)

Owner decision (2026-10-09, Louis): group-wide first. Automate what Louis
does by hand today: run a high max-total allocation (e.g. 120%) while deals
are young, cut to a floor (e.g. 80%) when safety-order depth gets scary,
restore when the market recovers and profitable sells leave idle cash.

## Behavior

Each rebalancer currency group gains a **ceiling** (existing `max_total_pct`)
and a **floor** (new `max_floor_pct`). Every adaptive pass computes group
**stress** 0..1 and derives:

```
effective_max = floor + (ceiling - floor) * (1 - stress)
```

Slider targets are scaled proportionally to fit `effective_max` *before*
the existing lender/borrower move runs, so conservation still holds and the
group can never exceed the effective max. Slider targets themselves are never
rewritten — reversibility is structural: stress clears → scale factor
returns to 1 and outputs equal targets again.

## Stress signal (group-wide)

Mean safety-order depth across the group's open deals:

```
depth(deal) = deployed_safety_orders / planned_levels   # via
              count_deployed_safety_orders + locked safety_order_plan
stress      = mean(depth) over open deals that HAVE a plan
```

Deals without a plan are excluded (fail closed). No known deals → stress 0
(ceiling holds — unknown data must never tighten).

## Hysteresis (tighten fast, loosen slow)

- **Tighten**: applies on the next pass, no delay.
- **Loosen** (effective max rises): requires ALL of, evaluated per pass:
  1. `RECOVERY_CALM_PASSES` (default 3) consecutive passes with stress at or
     below `RECOVERY_STRESS_MAX` (default 0.2), AND
  2. actual idle cash in the group currency (aggregate minus sum of reserved
     > `IDLE_CASH_EPSILON`, i.e. Louis's "bump back up when I see idle cash").
  Otherwise the previous effective max holds.
- Calm streak lives **in memory** (like the existing pass throttle): a restart
  resets it, which fails safe (stays tight until re-proven calm).
- **Snap**: effective max moves < 0.5 pct points snap to the held value, so
  threshold hover does not churn budgets (same philosophy as
  ADAPTIVE_SNAP_PCT / ADAPTIVE_WRITE_EPSILON_PCT).

## Visibility (no silent moves)

- `GET /api/bots/rebalancer` returns per group: `effective_max_pct`,
  `stress`, `calm_streak`, `dynamic_max_state` (holding/tightening/loosening).
- Every effective-max change is logged (old → new, stress, streak).
- Rollout is **suggest-only by default** (`dynamic_max_suggest_only=True`):
  the pass computes, surfaces, and logs the effective max but enforces
  scale 1.0. Flipping one group flag enables enforcement. Watch the preview
  match manual decisions for ~2 weeks before enforcing.

## New group fields (BotRebalancerGroup)

| field | default | note |
|---|---|---|
| `max_floor_pct` | = ceiling at migration | must be ≤ `max_total_pct`; validated on save like the existing 1..300 rule |
| `dynamic_max_enabled` | False | master switch; off = today's behavior exactly |
| `dynamic_max_suggest_only` | True | preview mode until explicitly flipped |

Migration follows repo convention; all reads use `getattr` fallbacks so
pre-migration rows behave as today (disabled, floor = ceiling).

## Guardrails (non-negotiable)

- Scoped strictly to one `account_id` (cross-account contamination rule);
  cache/aggregate keys include account + currency.
- The pass never raises (existing `maybe_run_adaptive_pass` contract).
- Unknown/zero inputs fail closed to today's behavior (scale 1.0).
- Grid bots excluded, as today.

## TDD (red first, smallest maintained tests)

New `backend/tests/services/rebalance/test_dynamic_max.py` (pure-function
level, modeled on the adaptive-budget tests):

1. stress 0 → effective == ceiling; stress 1 → effective == floor (red:
   function does not exist).
2. Mid stress interpolates linearly.
3. Tightening applies on the first stressed pass.
4. Loosening needs K calm passes AND idle cash; calm without idle cash holds;
   idle cash without calm holds.
5. Stress cleared → scale 1.0, outputs equal targets (reversibility).
6. Deals without plans excluded; zero known deals → ceiling.
7. Snap: sub-0.5 moves hold.
8. Restart (streak reset) → holds tight, fails safe.
9. Integration: scaled targets through `compute_adaptive_allocations` keep
   group total ≤ effective max; slider targets in DB untouched.

Gates: `pytest -q -W error`, `flake8 --max-line-length=120`, zero warnings.
Separate adversarial review before merge, per standing rule.
