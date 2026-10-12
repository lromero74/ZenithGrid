# P1d — Dead-product handling (design note, no code)

C-065 ask: ~8 dead Coinbase products keep series "warming" forever so
warmup cannot complete, and spam the logs. Design first; prod writes
(parking, closing, blacklisting) are NOT authorized and need Louis's go.

## 1. Observed prod evidence (2026-10-02, read-only)

- Log spam (15-min window, 862 matching lines): `Public API price fetch
  failed for {PAIR}: {PAIR} not found (negative cached)` from
  `paper_trading_client.get_price` → `public_market_data.get_current_price`.
  By pair: OMNI-USD 546, IOTX-USD 546, STORJ-USD 272, BADGER-USD 3.
  Upstream is protected (404s are negative-cached for 300 s,
  `NEGATIVE_CACHE_TTL`), but the WARNING fires on EVERY caller tick, so
  each open position / scan on a dead pair logs ~2–4 lines/min forever.
- Open positions on those 4 pairs: 6 total (OMNI 1312/1307, IOTX 3322/3321,
  STORJ 3357/4079, BADGER 3024). ALL on paper accounts (3, 7, 9 — all
  `is_paper_trading=t`). No live money is stuck. (C-065 counted 16 on Oct 1;
  the other ~10 are closed since or on pairs outside this window — re-list
  at implementation time with the same query.)
- Existing machinery (all verified in-repo, no new mechanism needed):
  - `fillability_verdict` (`repair_coordination.py`): missing from the
    cached listing → `PARKED_EXEMPT`; listed → `PARKED_TRANSIENT`; empty
    listing never exempts. Local data only, no new network calls.
  - Supervisor already feeds `stuck_live_gaps | repair_quiet_keys` through
    that verdict into `warmup_tracker.observe(parked_exempt=...)`, and the
    warmup payload already reports `series_parked_exempt` separately.
  - `DELIST_RISK` is auto-managed, drops out of default `["APPROVED"] so
    bots stop opening; `BLACKLISTED` is user-curated.

## 2. Confirmed gap (code-proven 2026-10-02, no runtime inspection needed)

The exempt set is `parked ∩ requirements ∩ verdict==EXEMPT`, but the
verdict's `eligible_products` input is
`set(_desired_eligible_products) | set(_eligible_products)` — both built
from the subscription plan / requirements (`supervisor.py` start +
reconcile), NOT from the exchange's live listing. A dead pair with any
subscriber (open position, bot scope) is therefore "listed" by construction
→ verdict `TRANSIENT` → never exempt → WARMING forever. Upstream confirms
dead: `GET .../products/OMNI-USD` → 404 (BTC-USD → 200 control; 2 cheap
public calls, no auth). The union with the unfiltered `_desired_` set also
defeats any reconcile-time pruning. Compounding leg: a dead series in plain
WARMING may never enter `parked` (stuck/quiet) anyway. The proposal stands:
**confirmed-dead (per §3, from an INDEPENDENT source: live listing + 404
history) force-includes into exempt regardless of gap/quiet state.**
Implementation still starts with the read-only runtime dump (series states
+ verdict outputs) as a sanity check, but the code path already explains
the stuck warmup.

## 3. (a) Authoritative dead-product detection (with hysteresis)

No single 404 ever parks a live pair. Proposed rule, all local data:

1. Candidate: product absent from the cached eligible listing for K
   consecutive listing refreshes (K=3 proposed), OR ≥M negative-cache
   404 marks across ticker+product+candles endpoints within one TTL
   window (M=3 proposed, endpoints already mark independently).
2. Confirm: candidate persists for one full repair-quiet backoff cycle
   without a single successful fetch.
3. Auto-clear: product reappears in the listing → detection resets, series
   re-enters normal warmup, `DELIST_RISK` tag (if applied) is lifted by the
   classifier's normal pass. Delistings are sometimes temporary (maintenance,
   migration like OMNI's Arbitrum move); the design must be reversible.

## 4. (b) Parking

Reuse `parked_exempt` exactly as-is (no new mechanism, no schema change):
confirmed-dead series join the exempt set passed to `observe()`. Warmup
then completes with them counted in `series_parked_exempt`; UI already
receives the field — verify the frontend surfaces "parked" separately
(display-only follow-up, not gating).

## 5. (c) Spam throttle

- `paper_trading_client.get_price`: one WARNING per pair per 15 min with a
  counter (`"... (x further failures suppressed)"`), rest at DEBUG. Same
  treatment for the slippage-simulation warning on the same path if it
  shows up in the same per-cycle pattern.
- Repair/backfill errors for confirmed-dead series: skip per-cycle logging
  entirely once parked (state didn't change, nothing to report); log once
  on park and once on unpark.
- No log-content changes beyond rate limiting (keep every field; grep-ability
  is a feature).

## 6. (d) Open positions + new entries (aligns with blacklist-vs-DELIST_RISK)

- Category: `DELIST_RISK` (auto-managed, reversible, already stops default
  bots from opening). NOT `BLACKLISTED` (user-curated; don't pollute it
  with automation). Exact reason string proposed:
  `delisted_unpriceable` (distinct from classifier-driven risk tags).
- New entries: default `["APPROVED"]` bots already exclude `DELIST_RISK`.
  Bots explicitly allowing it keep working (documented, not blocked —
  same principle as stop-loss vs loss-choke: user config wins).
- Open paper positions that can no longer be priced: **mark, never
  fabricate.** No price → TP/SL evaluation is "not computable" → the bot
  HOLDS (sell condition honored: a min-profit bot cannot confirm profit,
  so it must not sell). Never synthesize a fill, a price, or a close —
  same lesson as the phantom-position and invented-balance fixes
  (CHANGELOG: unconfirmed buys rejected, outage budgets report zero).
  Practical form (implementation decides): exclude unpriceable positions
  from P&L/TP math with an explicit `unpriceable` flag surfaced in the UI;
  any actual closure is Louis's go, one by one, never bulk.
- Live accounts: none currently affected (verified §1). If that changes,
  the same hold-and-flag applies with higher urgency; still no auto-close.

## 7. Account scoping + test plan (HARD RULE)

Every query and every test filters `account_id` (positions joined via
`bots.account_id`); cache keys for per-account state include it. Tests:
second account (same user) + different user must not bleed (mirror the
`test_portfolio_service` scoping regression test). Detection tests use
stable fixtures (a fake listing + canned 404s), never live Coinbase. The
warmup-completion test asserts `complete == true` with dead series parked
AND `series_parked_exempt` listing exactly them. The no-fabrication test
asserts an unpriceable open position produces no trade/order rows.

## 8. Explicitly NOT in this note (needs Louis's go)

Any prod write: applying tags, parking, closing/failing positions,
blacklist edits, migration for new columns/flags (schema owned by Python
until phase 8 — migration reviewed like 108). Sequencing proposal: note
approval → read-only diagnostic → tiny throttle patch (log-only, safe to
ship) → detection+parking patch (reviewed, paper-observed) → position
handling per Louis's per-position call.
