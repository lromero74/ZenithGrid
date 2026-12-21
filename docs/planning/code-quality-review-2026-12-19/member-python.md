# ZenithGrid Code Quality Review — Reviewer 1 (Python Backend)

- Date: 2026-12-19 · Findings-only review; no code changed, no tests run.
- Tree read: `canonical clone` at `origin/main` tip `bf04ef75b` (working tree differs from that tip only by one added test file, verified by `git diff --stat HEAD origin/main -- backend/`).
- Scope: `backend/` (Python). Methods: targeted reads of the named financial paths, `git grep` sweeps for scoping/cache/SQL/auth patterns, AST scan for function lengths and assertion-less tests, and a read-only run of `scripts/symbol_registry.py --duplicates`.

## Findings count by severity

| Severity | Count |
|---|---|
| Critical | 2 |
| High | 4 |
| Medium | 4 |
| Low | 2 |
| **Total** | **12** |

---

## Critical

### C1. `calculate_market_budget` swallows a positions-query failure, then caches the balance-only result as the complete budget
- Evidence: `backend/app/coinbase_api/account_balance_api.py:803-818` — the `except Exception` around the account-scoped positions query logs "Continuing with {quote_currency} balance only", after which execution falls through to `await api_cache.set(cache_key, total_value, ttl_seconds=AGGREGATE_VALUE_CACHE_TTL)` at line 811 and returns `total_value`.
- Why it matters: a transient DB/price failure silently produces an understated budget (open-position value missing) and then poisons the per-account cache with that understated value for the full TTL, so every bot budget decision in that window uses it as if it were authoritative. This is exactly the fail-fast violation the repo rules forbid on a financial path.
- Fix direction: do not cache (and ideally do not return as authoritative) a budget computed after the positions leg failed; propagate or mark the result partial.

### C2. Reserved-balance fallback in `_calculate_budget` replaces a zero/unset bot budget with the bot's entire portfolio quote balance
- Evidence: `backend/app/trading_engine/signal_processor/_shared.py:506-509` — `else: # No reserved balance - use total portfolio balance (backward compatibility)` / `quote_balance = await trading_client.get_quote_balance(product_id)`. The branch is reached whenever `bot.get_reserved_balance(aggregate_value)` returns ≤ 0 (`backend/app/models/trading.py:300-326`: percentage path returns 0 when no aggregate is supplied, legacy path returns the stored `reserved_usd_balance`/`reserved_btc_balance`, either of which can be 0).
- Why it matters: a bot whose budget was never configured, or whose reserved balance legitimately reads 0, is silently re-scoped to 100% of the account's quote balance as its available budget — the opposite of the account/budget scoping hard rule, on the live buy path.
- Fix direction: treat reserved ≤ 0 as "no budget — block the deal" (fail closed), not as "fall back to total balance".

## High

### H1. Global (account-less) goals in `capture_goal_snapshots` sum profit and value across ALL of a user's accounts, paper included
- Evidence: `backend/app/services/goal_snapshot_service.py:67-84` builds per-account values from `AccountValueSnapshot` filtered only by `user_id` (code comment: "includes ALL accounts — real and paper") and totals them; `:91-105` builds the profit filters as `Position.user_id == user_id` with `Position.account_id == acct_id` appended only `if acct_id is not None`, with the cache keyed by `None = all accounts`; `:150-157` then assigns the cross-account totals to any goal whose `account_id` is None or absent from today's snapshots.
- Why it matters: a goal not linked to one account gets progress computed from a pool that mixes other accounts and mixes paper-trading results with real money — a direct breach of the "every balance/P&L calculation scoped to a single account_id" hard rule, and it silently inflates/deflates goal progress.
- Fix direction: require an `account_id` for snapshot profit/value computation (or, at minimum, exclude paper accounts and never fall back to cross-account totals).

### H2. Live expense-coverage path feeds a user-scoped, cross-account balance sum into `compute_expense_coverage` as a single account's balance; sibling helper has no account parameter at all
- Evidence: `backend/app/routers/reports_generation_router.py:340-360` calls `_get_user_trading_metrics(db, goal.user_id, ..., account_id=goal.account_id or None)` and passes the returned `account_balance` straight into `compute_expense_coverage(..., account_balance=account_balance)`; in `backend/app/services/reports/report_data_service.py:115-137` (`get_user_trading_metrics`), when `account_id is None` the balance is `func.sum(AccountValueSnapshot…)` filtered only by `user_id` at the single latest snapshot date. Separately, `get_annual_return_pct` in the same file (`:163-199`) has no `account_id` parameter at all — its profit and average-balance queries are `user_id`-only — and is exposed via the delegate at `reports_generation_router.py:139-141`.
- Why it matters: for an account-less goal, the waterfall's capital-reservation math (F1–F7) runs against a blended multi-account balance as though it were one account's capital, so coverage/gating verdicts are computed on money that may belong to a different (including paper) account. `get_annual_return_pct` can never be called account-scoped.
- Fix direction: refuse or explicitly partition the coverage computation when a goal has no `account_id`; add an `account_id` parameter (required) to `get_annual_return_pct`.

### H3. Bot stats endpoint fails open on budget-calculation errors: reports "not insufficient funds, 0% utilised"
- Evidence: `backend/app/bot_routers/bot_crud_router.py:1056-1073` — `aggregate_value = await coinbase.calculate_market_budget(quote_currency)` and the utilisation computation sit in a `try`, and the `except Exception` handler substitutes `budget = {"insufficient_funds": False, "budget_utilization_percentage": 0.0}` with the comment "Don't fail the whole request if budget calc fails".
- Why it matters: precisely when the budget machinery is broken (e.g. the unscoped-call `ValueError` from C1's function, or an exchange outage), the UI/API affirmatively reports a healthy, unused budget — a false-negative on the one signal meant to stop over-allocation.
- Fix direction: surface an explicit "budget unknown" state instead of `insufficient_funds: False` / `0.0`.

### H4. Aggregate-portfolio endpoint converts every failing financial sub-call to 0.0 via `_safe_call`
- Evidence: `backend/app/accounts_routers/account_router.py:78-84` defines `_safe_call(coro, fallback=0.0)` returning the fallback on any exception (warning log only); `:99-110` applies it to `client.calculate_market_budget(quote)` for every quote bucket plus aggregate BTC/USD and prices, and the response is assembled from those values with no error/partial flag.
- Why it matters: a scoped-budget failure (including the deliberate fail-closed `ValueError` for an unscoped client) is indistinguishable in the response from a genuinely empty account; consumers of this endpoint cannot tell "zero" from "unknown".
- Fix direction: propagate a per-field error/partial marker, or fail the aggregate response when a market-budget sub-call fails.

## Medium

### M1. Bidirectional sizing in the indicator strategy re-derives the bot budget instead of using the authoritative `Bot.get_reserved_balance`
- Evidence: `backend/app/strategies/indicator_based.py:446-449` — `bot_budget_pct = self.config.get("budget_percentage", 10.0)` then `bot_total_budget = aggregate_value * (bot_budget_pct / 100.0)`, reading the percentage from strategy config (with a hard-coded 10.0 default) rather than from `Bot.get_reserved_balance(aggregate_value)` (`backend/app/models/trading.py:300-326`), which is the implementation `_shared.py` and the soft-ceiling path use. A second partial re-derivation exists at `backend/app/services/rebalance/rebalancer_gates.py:165-175` (`utilization * (bot.budget_percentage / 100.0)`).
- Why it matters: two sources of truth for "the bot's budget" can disagree (config value vs bot row value, different defaults), so the strategy can size orders against a budget the engine never granted — a breach of the one-authoritative-implementation rule for financial math.
- Fix direction: route both call sites through `get_reserved_balance` (or a single shared budget helper) and delete the local percentage math.

### M2. Indicator-calculation failure on the signal path silently substitutes neutral values and trading continues
- Evidence: `backend/app/trading_engine/signal_processor/_shared.py:201-208` — `except Exception` during per-timeframe indicator calculation logs a warning and fills `bb_percent = 50.0`, Bollinger bands = current price, etc., after which the function returns the fabricated indicator set to the signal pipeline.
- Why it matters: a data/calculation fault is converted into "market is neutral" inputs for buy/sell decisions instead of aborting the cycle; the failure is invisible downstream.
- Fix direction: mark the timeframe's indicators invalid and have the caller skip the signal, rather than synthesising neutral values.

### M3. Reports-router expense tests mock away both units under test and can only fail on envelope shape (decision-17 masking)
- Evidence: `backend/tests/routers/test_reports_router.py:705-746` patches both `app.routers.reports_generation_router._get_user_trading_metrics` and `app.services.expense_service.compute_expense_coverage` with fixed return values, then asserts only that the result is a dict containing `items`/`coverage_summary` keys of the right types; the sibling test at `:756-800` does the same with a hand-built coverage dict.
- Why it matters: these tests pass even if the waterfall math, the account scoping of the metrics call, or the balance passed to coverage are all wrong — they verify the mock, not the behaviour, so the H2 path has no effective regression coverage.
- Fix direction: keep one envelope test, and add tests that run the real `compute_expense_coverage`/`get_user_trading_metrics` against seeded per-account data and assert the numbers.

### M4. Function-length philosophy is widely exceeded in the backend (729 functions over the ~50-line guideline)
- Evidence: AST scan of `backend/app/**/*.py`: 729 functions exceed 50 lines; worst offenders include `backend/app/trading_engine/buy_executor.py:604` `execute_buy` (220 lines), `backend/app/monitor/pair_processor.py:790` `process_bot_pair` (220), `backend/app/main.py:386` `startup_event` (219), `backend/app/services/reports/report_goal_progress.py:326` `_compute_expenses_goal_progress` (218), `backend/app/routers/webhook_router.py:191` `tradingview_webhook` (207).
- Why it matters: the longest functions are concentrated exactly in the trading/reporting paths where the scoping and fail-fast rules are hardest to audit; oversized functions are where the C1/C2/H1-class defects hide.
- Fix direction: split the worst financial-path functions (buy execution, goal progress, webhook) along their existing phase boundaries; no behaviour change.

## Low

### L1. MT5 bridge returns stale equity as a live value on connection/parse failure
- Evidence: `backend/app/exchange_clients/mt5_bridge_client.py:220-227` — `calculate_aggregate_usd_value` catches `(ConnectionError, ValueError, RuntimeError)` and returns `self._last_equity` with no staleness marker (same pattern at `:580-583`).
- Why it matters: callers budgeting against this value cannot distinguish a fresh equity reading from an arbitrarily old one; low severity because MT5 is a side integration, not the primary Coinbase path.
- Fix direction: raise, or return the stale value with an explicit stale flag/timestamp.

### L2. One app file exceeds the ~1,200-line cap; test files exceed it by a large multiple
- Evidence: `wc -l` over `backend/`: the only `backend/app/` file over the cap is `backend/app/news_data/news_sources.py` (1,329 lines); the next-largest app files are 1,130 (`paper_trading_client.py`) and 1,125 (`position_query_router.py`). Test files are far over: `backend/tests/market_stream/test_supervisor.py` 7,527 lines, `test_pipeline.py` 4,166, `tests/monitor/test_multi_bot_monitor.py` 2,684, `tests/services/test_expense_service.py` 2,267.
- Why it matters: the app-side ratchet is nearly clean (one violation), but multi-thousand-line test files are effectively unreviewable and discourage the targeted, behaviour-proving tests M3 calls for.
- Fix direction: split `news_sources.py` by source family; split the four named test files by subject area as they are next touched.

---

## Checked and clean

- **`calculate_market_budget` scoping itself** (`account_balance_api.py:646-695`): raises `ValueError` before any cache read when `account_id is None`, cache key is `aggregate_quote_{currency}_{account_id}`, and both position queries filter `b.account_id = :acct_id` with bound parameters. The defect is in its error handling (C1), not its scoping. The same fail-closed guard + account-suffixed cache keys verified in `calculate_aggregate_btc_value` (`:398-407`) and `calculate_aggregate_usd_value` (`:520-531`), and in `budget_calculator.calculate_available_usd/btc` (raises on `account_id=None`, queries filter `Bot.account_id == account_id`).
- **Paper-trading budget path** (`paper_trading_client.py:840-867`): position query is scoped `Position.account_id == self.account_id`.
- **Cache keys generally** in `account_balance_api.py`: balance/aggregate keys are built as `balance_{currency}_{account_id}` / `aggregate_{...}_{account_id}`, and are skipped entirely (`None` key = no caching) when `account_id` is `None` (`:56, 196, 242, 267, 292, 327`). No `*_none` cache-key leak found in this file.
- **SQL injection**: no string-formatted SQL found in `backend/app/`; the one raw-SQL site (`coin_review_service.py:51`) uses `text(...)` with a bound `:key` parameter, as do the `account_balance_api.py` position queries.
- **Secrets handling**: no hardcoded API keys/secrets/passwords found by grep over `backend/app/`; webhook tokens are logged only as 8-char prefixes (`webhook_router.py:207, 222`); settings responses use masked secrets (`settings_router.py:68`).
- **Router auth**: position action endpoints require `require_permission(Perm.POSITIONS_WRITE)` and additionally scope queries to the caller's writable account IDs (`position_actions_router.py:39-52` and siblings); the auth-less router files (`routers/bots.py`, `routers/positions_router.py`) are pure `include_router` aggregators, and `webhook_router.py` is token-authenticated by design with per-token and per-IP rate limits.
- **`expense_service.py` core math**: no swallowed exceptions on the coverage path; the two `OverflowError` guards (`:126, :157`) return 0.0 only where the docstring/math shows PV genuinely collapses to ~0. `compute_expense_coverage` itself is a pure function of its inputs — the scoping defects are in what callers pass it (H1/H2), not inside it.
- **Duplication scan**: `scripts/symbol_registry.py --duplicates` reports 57 names defined in more than one file, but on inspection the large majority are router-handler/service-function delegation pairs (e.g. chat routers vs chat services) rather than competing implementations; the only financial-math re-derivations substantiated are in M1. The `order_api.py` vs `usd_convenience_orders.py` same-named order helpers are thin wrappers over different client layers, not duplicated logic.
- **Float comparisons in tests**: `pytest.approx` is used extensively (1,453 occurrences); the ~1,172 exact `== <float>` assertions sampled are overwhelmingly against round-trip/simple assigned values (e.g. seeded balances in `test_account_value_router.py:74-331`), so no finding was raised.
- **Dead code**: no wholly unreachable module was substantiated in the areas sampled; `budget_calculator` and `pnl_service` (initial dead-code suspects) both have live importers in routers/monitors. Marked UNVERIFIED for a full-tree dead-code sweep — not performed within this brief's light-grep scope.
