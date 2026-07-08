# PRP: DelistRisk Coin Category — Metrics + AI Classifier

**Status:** Ready for execution
**Created:** 2026-07-07
**Author:** drafted with Claude
**Confidence:** 7/10 for one-pass implementation (metrics thresholds + AI-prompt
tuning need judgment; everything else is well-mapped)

---

## Context & Goal

**Problem.** The existing coin categories (`APPROVED / BORDERLINE / QUESTIONABLE /
MEME / BLACKLISTED`) score **project fundamentals** (what the token *is*), not
**Coinbase-specific liquidity**. Coinbase delists mostly for **thin/declining
Coinbase volume**, a different axis — so **OMNI was `[APPROVED]` ("interoperability
L2, active dev") yet got delisted** (Aug 7, 2026 suspension). The fundamentals
tags can't see the liquidity cliff.

**Goal.** Add a **`DELIST_RISK`** category and a periodic classifier that (1)
screens coins by **measurable delisting signals** (low/declining Coinbase volume,
big price decline, poor liquidity), then (2) runs an **AI fundamentals re-review**
on the metric-flagged candidates, and tags confirmed coins `DELIST_RISK` with a
rationale. This adds the liquidity axis the fundamentals categories miss and warns
*before* Coinbase acts.

**Who benefits.** Every bot operator — bots stop entering coins about to be
delisted (a real "stuck position" risk, as the OMNI limit-only close showed).

**How leading platforms handle it.** 3Commas/Pionex expose blacklists but not
predictive delist scoring; Coinbase's own review is multi-factor (volume,
liquidity, compliance, dev). We approximate the measurable subset + an AI pass.

## Decisions (locked with user)

1. **Signal = Volume + AI fundamentals review.** A metrics screen selects
   candidates (cheap, no AI); an AI pass re-reviews only those (cost-controlled).
2. **Configurable per bot.** `DELIST_RISK` is a first-class option in the bot
   editor's allowed-categories selector. Not force-excluded globally. New bots
   exclude it by default; **existing bots' `allowed_categories` are never mutated.**
3. **PRP first** (this doc).

---

## Background: existing building blocks (reuse, don't rebuild)

| Piece | Location | Use |
|---|---|---|
| Category storage | `trading.blacklisted_coins` (stores ALL categories; `reason` = `"[CAT] note"`, `user_id` NULL = global) | classifier writes `[DELIST_RISK] …` on global rows |
| `VALID_CATEGORIES` | `backend/app/constants.py:92` | add `"DELIST_RISK"`; audit consumers (below) |
| Consumers of the constant | `routers/blacklist_router.py` (validation, `all_categories`, per-coin category set), `position_routers/position_query_router.py` (badge population loop) | all pick up the new value automatically once added |
| Trading gate | `trading_engine/signal_processor/buy_decision.py` (~L252–290): derives `coin_category`, checks `coin_category in allowed_categories` (default `["APPROVED"]`) | **no change needed** — a coin tagged `DELIST_RISK` drops out of `["APPROVED"]` automatically |
| AI categorizer | `services/coin_review_service.py` — `call_ai_for_review(coins, batch_size)`, `get_ai_review_provider_from_db()`, `_parse_ai_response()`, `get_tracked_coins()`, `get_coinbase_client_from_db()`, multi-provider (`_call_claude/openai/gemini/grok`), prompt at ~L75/97 | extend the prompt + parsing to allow `DELIST_RISK`; reuse for the AI pass |
| Volume/price metrics | `coinbase_api/public_market_data.py`: `get_product_stats(product_id)` → `{volume_24h, volume_percentage_change_24h}`, `get_candles(...)` for trailing volume/price; `services/market_metrics_service.py` | metric screen |
| Scheduler | `scheduler.py::register_jobs()` (`AsyncIOScheduler.add_job`, `_job_error_handler`) | register the classifier job (mirror `run_account_snapshot_once`) |
| Prior-category preservation pattern | the manual delist blacklist used `"[BLACKLISTED] … (was APPROVED)"` | store prior category in the note so un-flagging restores it |
| Category badge (shared) | `frontend/src/components/positions/CoinCategoryBadge.tsx` | add `DELIST_RISK` branch + color |

---

## Implementation Blueprint

### 1. The category constant + validation (backend)
- `constants.py`: `VALID_CATEGORIES = [..., "BLACKLISTED", "DELIST_RISK"]`. Add a
  `DELIST_RISK_CATEGORY = "DELIST_RISK"` symbol. Verify **no DB CHECK constraint**
  pins the category set (categories are free-text `[PREFIX]`; confirm
  `blacklisted_coins` has no CHECK — if it does, add an idempotent migration).
- `blacklist_router.py` picks up the new value via the constant (verify the
  validation + `all_categories` responses now include it; the per-coin
  category-set endpoint too).

### 2. Metrics + thresholds (one source of truth)
Create `backend/app/services/delist_risk/metrics.py`:
```python
# tunable, single source of truth
DELIST_RISK_THRESHOLDS = {
    "min_volume_24h_usd": 50_000,        # below → candidate
    "min_volume_30d_avg_usd": 75_000,
    "volume_decline_pct_90d": -60.0,     # sustained collapse
    "price_decline_pct_90d": -70.0,
    "max_spread_pct": 1.5,               # poor liquidity
}

async def compute_coin_metrics(product_id) -> CoinMetrics: ...
def is_metric_candidate(m: CoinMetrics) -> tuple[bool, list[str]]:
    """Return (flagged, reasons[]). Pure + unit-tested."""
```
- `compute_coin_metrics` uses `get_product_stats` (24h vol + change) and
  `get_candles` (trailing 30/90d vol + price) and a ticker spread. Guard missing
  data (return "insufficient data" → not a candidate, never a false flag).
- `is_metric_candidate` is **pure** (thresholds in, decision + reasons out) — the
  authoritative, tested screen.

### 3. AI fundamentals pass (reuse coin_review_service)
- Extend `coin_review_service`: allow `DELIST_RISK` in the AI category set +
  `_parse_ai_response`. Add a focused entry point, e.g.
  `ai_review_delist_candidates(coins, metric_reasons) -> {sym: {risk: bool, reason}}`
  that prompts: *"these coins show weak Coinbase liquidity metrics (<reasons>);
  re-assess fundamentals (dev activity, roadmap, known issues) and decide if each
  is genuinely at delisting risk."* Only called on metric candidates (cost).
- Provider config + batching reused as-is.

### 4. Classifier service + scheduler
Create `backend/app/services/delist_risk/classifier.py`:
```python
async def run_delist_risk_classifier_once(session_maker=None):
    # 1. universe = tracked coins (get_tracked_coins) ∪ currently-categorized (global rows)
    # 2. metrics screen -> candidates (+reasons)
    # 3. AI pass on candidates -> confirmed
    # 4. for confirmed not already DELIST_RISK and not human-BLACKLISTED:
    #        prior = current category; set reason "[DELIST_RISK] <metrics+ai> (was <prior>)"
    #    for previously-DELIST_RISK now recovered:
    #        restore "[<prior>] …" parsed from the (was <prior>) note
    # Only touches GLOBAL (user_id IS NULL) rows. Idempotent. Catches CancelledError (shutdown) gracefully.
```
- **Precedence:** never overwrite a human `[BLACKLISTED]` (final). `DELIST_RISK`
  overrides `APPROVED/BORDERLINE/QUESTIONABLE/MEME` while flagged; on recovery it
  restores the stored prior. Never touch per-user (`user_id NOT NULL`) rows.
- Register in `scheduler.py::register_jobs` (e.g. every 12–24h, `id="delist_risk_classifier"`),
  importing `run_delist_risk_classifier_once` like the snapshot job. Guard: skip
  if no real Coinbase account / no AI provider configured.

### 5. Bot behavior (configurable, no mutation)
- **No engine change** — `buy_decision.py` already gates on `allowed_categories`.
  A coin flagged `DELIST_RISK` leaves the default `["APPROVED"]`, so
  APPROVED-only bots stop entering it automatically (existing positions still
  managed/sold — buy gate only affects *new* entries).
- Bot editor: add `DELIST_RISK` to `CoinCategorySelector.tsx` (unchecked by
  default). New-bot default `allowed_categories` must NOT include it; **do not
  write allowed_categories onto existing bots.**

### 6. UI touchpoints (add DELIST_RISK + amber/orange, distinct from Questionable)
- `frontend/src/components/positions/CoinCategoryBadge.tsx` — new branch + color
  (suggest `bg-amber-600/20 border-amber-600/50 text-amber-400`, label `DELIST RISK`);
  tooltip shows the rationale (already renders `blacklist_reason`).
- `frontend/src/pages/positions/hooks/usePositionFilters.ts` — label + filter entry.
- `frontend/src/components/settings/BlacklistManager.tsx` — `CATEGORIES` list.
- `frontend/src/pages/bots/components/CoinCategorySelector.tsx` — selector option.
- Backend badge population `position_query_router.py` — loops `VALID_CATEGORIES`, auto-covers it.

---

## Files created / modified

**Created:** `backend/app/services/delist_risk/__init__.py`,
`.../delist_risk/metrics.py`, `.../delist_risk/classifier.py`,
`backend/tests/services/delist_risk/test_metrics.py`,
`.../test_classifier.py`, `backend/tests/services/test_coin_review_delist.py`.

**Modified:** `backend/app/constants.py`, `services/coin_review_service.py`,
`scheduler.py`, `routers/blacklist_router.py` (only if it needs explicit handling
beyond the constant), `docs/symbol_registry.json` (regen), `docs/architecture/*.json`,
`CHANGELOG.md`; frontend `CoinCategoryBadge.tsx`, `usePositionFilters.ts`,
`BlacklistManager.tsx`, `CoinCategorySelector.tsx`. (Migration only if a CHECK
constraint on `blacklisted_coins` exists — expected: none.)

## Validation Gates
```bash
backend/venv/bin/python3 -m flake8 --max-line-length=120 \
  app/constants.py app/services/delist_risk/metrics.py app/services/delist_risk/classifier.py \
  app/services/coin_review_service.py app/scheduler.py
backend/venv/bin/python3 -m pytest tests/services/delist_risk/ tests/services/test_coin_review_delist.py -v
backend/venv/bin/python3 -c "from app.services.delist_risk.classifier import run_delist_risk_classifier_once; \
  from app.services.delist_risk.metrics import is_metric_candidate; \
  from app.constants import VALID_CATEGORIES; assert 'DELIST_RISK' in VALID_CATEGORIES"
backend/venv/bin/python3 scripts/symbol_registry.py --write && \
  backend/venv/bin/python3 -m pytest tests/test_symbol_registry.py -q
cd frontend && npx tsc --noEmit && npx eslint src/components/positions/CoinCategoryBadge.tsx \
  src/pages/bots/components/CoinCategorySelector.tsx src/components/settings/BlacklistManager.tsx
backend/venv/bin/python3 -m pytest tests/ --ignore=tests/test_gui_setup.py -q   # full suite, zero warnings
```
Proactive agents after implementation: **architecture-sync**, **test-auditor**,
**validation-gates**, **regression-check** (buy_decision/category paths).

## Test matrix (TDD)
- `is_metric_candidate`: below-threshold volume → flagged w/ reason; healthy → not;
  missing/zero data → not flagged (no false positive).
- classifier: metric candidate + AI-confirms → writes `[DELIST_RISK] … (was APPROVED)`;
  metric candidate + AI-clears → no change; recovered coin → restores `[APPROVED]`;
  **human `[BLACKLISTED]` never overwritten**; **per-user rows never touched**;
  idempotent (second run = no-op); `CancelledError` on shutdown handled quietly.
- AI pass gating: AI called ONLY for metric candidates (assert not called when none).
- constant: `DELIST_RISK` in `VALID_CATEGORIES`; blacklist_router validation accepts it.
- bot behavior: a `DELIST_RISK` coin is excluded for an `["APPROVED"]` bot but
  allowed for a bot whose `allowed_categories` includes `DELIST_RISK`; existing
  bots' configs are unchanged by the migration/rollout.

## Commercialization Check
- [x] Multi-user: classifier writes GLOBAL tags; per-user overrides untouched; all category reads already user-scoped.
- [x] Credentials: reuses existing per-account Coinbase client + configured AI provider keys.
- [x] Would users pay: predictive delist protection is a premium, differentiating safety feature.

## Rollback Plan
- Additive + reversible. `DELIST_RISK` tags live only on global `blacklisted_coins`
  rows and each stores its prior category (`(was X)`). Revert: one UPDATE restoring
  `[<prior>]` from the note (or delete the classifier + leave tags). Disable fast:
  remove/disable the scheduler job; the constant + UI are inert without it.
- `pg_dump -Fc` the DB before first prod run (the classifier mass-updates category rows).
- No existing bot behavior changes unless a user opts a bot into `DELIST_RISK`.

## Out of scope (future)
- Auto-blacklisting on Coinbase's actual delist announcement (email/API ingest).
- Non-Coinbase exchange delist scoring (classifier is Coinbase-market-data driven).
- A dedicated "delist risk review" dashboard (rationale shows in the badge tooltip for now).
- Auto-liquidating existing positions in newly-flagged coins (flag only; user decides).
