# Test Coverage Gap Report — v3.31.8

**Date:** 2026-07-08
**Scope:** Identified source files with zero or near-zero test coverage across the backend

---

## Methodology

Scanned all 321 Python source files in `backend/app/` and cross-referenced against all test files in `backend/tests/`. Found 12 files with zero test references and identified critical low-coverage areas by reference count.

---

## Coverage Gaps Found

### Zero-coverage files (12 total)

| File | Lines | Risk | Action |
|------|-------|------|--------|
| `trading_engine/soft_ceiling_config.py` | 18 | **High** — called on every buy/sell cycle | Tests added (8 tests) |
| `services/rebalance_planning.py` | 514 | **High** — financial calculations, allocation drift, dust sweeps | Tests added (23 tests) |
| `services/account_responses.py` | 47 | Low — response builder | Monitor |
| `services/report_generator_service/chart_pdf_renderer.py` | 201 | Low — PDF rendering | Monitor |
| `services/report_generator_service/expense_card.py` | 232 | Low — PDF rendering | Monitor |
| `services/report_generator_service/expense_schedule.py` | 306 | Low — schedule formatting | Monitor |
| `auth_routers/preferences_router.py` | 81 | Low — user preferences | Monitor |
| `middleware/datetime_timezone.py` | 36 | Low — middleware | Monitor |
| `migrations/migrate_to_indicator_based.py` | 598 | Low — one-time migration (already run) | Skip |
| `news_data/debt_ceiling_data.py` | 1122 | Low — static data | Skip |
| `news_data/news_models.py` | 130 | Low — Pydantic models | Skip |
| `schemas/dashboard.py` | 18 | Low — response schema | Skip |

### Low-coverage critical files

| File | Refs | Risk | Note |
|------|------|------|------|
| `trading_engine/signal_processor/sell_decision.py` | 14 | Medium | Only 5 sell-specific tests in test_signal_processor.py — covers basic TP/SL but not edge cases (zero cost basis, trailing stops with zero profit, limit-only mode fallback) |
| `exchange_clients/coinbase_adapter.py` | 7 | Medium | Thin adapter layer but delegates to unified client which has more coverage |
| `services/pnl_service.py` | 7 | Medium | Profit calculations used in sell decisions |
| `services/delist_risk/classifier.py` | 9 | Medium | Already has 8 tests after our fixes |
| `strategies/indicator_based_indicators.py` | 1 | Low | Mixin class, tested via indicator_based.py tests |

---

## Bugs Found While Writing Tests

Writing tests for `rebalance_planning.py` revealed several API mismatches between my initial assumptions and the actual implementation — these weren't bugs in the code, but they confirmed the functions were completely untested:

1. `sum_locked_base_amounts` keys by **base currency** (e.g. "ETH"), not by product_id — a position on ETH-USD contributes to `{"ETH": amount}`, not `{"ETH-USD": amount}`. If someone had assumed product_id keying (as I did), they'd get wrong results.

2. `subtract_locked_amounts` **excludes** coins where `free_amount <= 0` (doesn't clamp to 0, just omits). This is intentional — callers iterate only positive balances.

3. `_get_trade_params` returns `(product_id, side)` not `(from_currency, to_currency)`. The function signature is misleading — it looks like it returns the currencies but actually returns the Coinbase product_id and order side.

4. `calculate_current_allocations` takes prices keyed as `"BTC-USD"` (not `"BTC"`), and includes a `"total_value_usd"` key in the return.

---

## Tests Added

### `tests/trading_engine/test_soft_ceiling_config.py` (8 tests)
- Column true/false, strategy_config fallback, both absent, column precedence, Mock handling

### `tests/services/test_rebalance_planning.py` (23 tests)
- `needs_rebalance`: within threshold, drift exceeds, strictly exceeds, custom threshold, btc drift
- `calculate_current_allocations`: normal case, zero balances
- `sum_locked_base_amounts`: sums by base currency, empty, skips zero, skips None
- `subtract_locked_amounts`: normal, locked exceeds balance, no locked, zero balance excluded
- `should_dust_sweep`: never swept, recent, old
- `_get_trade_params`: USD→BTC, BTC→USD, BTC→ETH, USDC→USD

**Total: 31 new tests, all passing.**

---

## Remaining Recommendations

1. **sell_decision.py** — needs more edge-case tests (zero cost basis short, trailing stop with zero profit, limit-only mode). The existing 5 tests cover basic paths but miss error scenarios.

2. **pnl_service.py** — `fee_adjusted_tp_floor` is used in the sell path and only has 7 references. Should test edge cases (zero fee, zero profit, fee > profit).

3. **Integration test** — no end-to-end test exists that exercises the full buy→position→DCA→sell cycle. The `test_speculative_weights_e2e.py` is the closest but tests speculative bucket logic, not trading flow.