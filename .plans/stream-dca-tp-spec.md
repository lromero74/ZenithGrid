# Spec Sheet: Toggleable Stream DCA/TP Execution

**Branch:** `feature/stream-dca-tp`  
**Worktree:** `/Users/louis/New/01_Projects/GetRidOf3CommasBecauseTheyGoDownTooOften/.worktrees/feature-stream-dca-tp`  
**Goal:** Extend the ZenithGrid market-stream execution path so that, on a per-bot basis, safety/DCA orders and take-profit orders can be evaluated and executed through the stream path instead of REST polling. Base-order stream execution remains unchanged. REST remains the safe default for both DCA and TP.

## 1. Background
The streaming subsystem (`backend/app/market_stream/`) ingests live candles, performs shadow evaluation, and can execute base orders directly. Existing-position phases (`safety_order`, `take_profit`) are currently left to the REST polling path (`backend/app/monitor/pair_processor.py`). This spec adds opt-in toggles that move those phases into the stream path.

## 2. Requirements

### 2.1 Functional
- Two new boolean flags in `bot.strategy_config`:
  - `stream_safety_orders_enabled`
  - `stream_take_profit_enabled`
- When either flag is `True` and the bot is enrolled in streaming, the stream path may own and execute that phase.
- When a flag is missing or `False`, the phase stays on REST.
- The stream path must apply the same strategy signal logic, fail-closed guards, and exchange clients as REST.
- The stream path must not execute a phase unless it holds a live `STREAM` ownership lease and a successful `ExecutionDecision` claim for the candle/phase.
- REST must not execute a phase that is currently stream-owned for the same route.

### 2.2 Safety
- No double execution: stream and REST must be mutually exclusive per (account, bot, user, product, timeframe, phase, candle_start).
- DB durability: position-phase stream execution must commit trade/order writes on success and rollback on failure/suppression.
- Idempotency: the existing `ExecutionDecisionFence` stable identity (per candle/phase) must be used.
- Fail-closed: if ownership, lease, claim, or signal preconditions fail, the handler suppresses and does not touch the exchange.

### 2.3 Backward Compatibility
- Default behavior is unchanged: DCA/TP stay on REST.
- Existing `streaming_enabled` semantics for base orders are unchanged.
- All existing tests must continue to pass.

## 3. Architecture

### 3.1 Phase Constants
- `backend/app/market_stream/route_ownership.py`: expand `OWNERSHIP_PHASES` from `{"base_order"}` to `{"base_order", "safety_order", "take_profit"}`.
- `backend/app/market_stream/execution_fence.py`: expand `EXECUTION_PHASES` from `{"base_order"}` to `{"base_order", "safety_order", "take_profit"}`.

### 3.2 Ownership Helpers
- Add `stream_supports_position_phase(strategy_config: dict, phase: str) -> bool` in `backend/app/market_stream/ownership.py`.
  - Returns `True` only for `safety_order` / `take_profit` and when the matching config key is `True`.
  - Validates that the phase is supported and the strategy config is dict-like.

### 3.3 Subscription Model
- `backend/app/market_stream/subscriptions.py`:
  - Add `position_phases_supported: tuple[str, ...] = ()` to `BotStreamSubscription`.
  - Validate each phase is in `{"safety_order", "take_profit"}` and unique.
  - Include the tuple in the fingerprint payload.

### 3.4 Ownership Controller
- `backend/app/market_stream/route_ownership_controller.py`:
  - Extend `_scopes_for_subscription` to emit additional `RouteOwnershipScope` objects for each position phase in `subscription.position_phases_supported`.
  - Each scope keeps the same (account, bot, user, product, fastest_timeframe) but with `phase` set accordingly.

### 3.5 Stream Handler
- **New file:** `backend/app/market_stream/stream_position_phase_handler.py` (`StreamPositionPhaseHandler`).
  - Accepts a `ShadowEvaluationWork` and a phase (`safety_order` or `take_profit`).
  - Loads the single open position for the subscription's product.
  - Suppresses if no position, >1 position, or the bot's strategy config does not enable the phase.
  - Calls `ShadowStrategyEvaluator.analyze_snapshot(bot, position, work)` to obtain the pre-analyzed signal.
  - Checks the relevant signal field (`safety_order_signal` or `take_profit_signal`).
  - Builds an `ExecutionDecision` for the phase/candle.
  - Claims the decision via `FinalEntryAuthorizer` + live route fence.
  - If claimed, creates `StrategyTradingEngine(db, exchange, bot, strategy, product_id)` and calls `process_signal(..., position_override=position, pre_analyzed_signal=signal, entry_authorization=session)`.
  - Commits the DB session when the engine returns a non-hold action; otherwise rolls back.
  - Logs indicator diagnostics for the phase.

### 3.6 Authorization Minor Change
- `backend/app/market_stream/entry_authorizer.py`:
  - Make `EntryAuthorizationSession.matches_scope` phase-agnostic (currently hardcodes `phase == "base_order"`).
  - Add helper `build_stream_phase_authorization_session(authorizer, exchange, decision, fence)` — identical to `build_stream_entry_authorization_session` but intended for non-base phases. (May be a thin wrapper to keep call sites explicit.)

### 3.7 REST Co-Ownership (Slice 3)
- `backend/app/monitor/pair_processor.py`:
  - Add helper `rest_owns_position_phase(monitor, bot, product_id, phase)` that loads the durable `RouteOwnershipRecord` for the phase and returns True only when `engine == OwnershipEngine.REST`.
  - In `_execute_trades`, before executing safety/TP for a position, check phase ownership. If stream owns it, skip that phase for that candle.
  - When REST does execute a position phase, build and use a phase authorization session via `build_rest_phase_authorization_session` (new helper) so the execution-decision fence blocks stream from the same candle.

## 4. Test Plan

### 4.1 Unit Tests (Slice 1)
- `test_ownership_stream_supports_position_phase`: covers all combinations of phase + toggle.
- `test_route_ownership_scope_accepts_safety_and_take_profit`.
- `test_execution_decision_accepts_safety_and_take_profit`.
- `test_stream_position_phase_handler_suppresses_without_position`.
- `test_stream_position_phase_handler_suppresses_when_toggle_off`.
- `test_stream_position_phase_handler_commits_on_safety_order_signal`.
- `test_stream_position_phase_handler_commits_on_take_profit_signal`.
- `test_stream_position_phase_handler_rolls_back_when_no_signal`.

### 4.2 Integration Tests (Slice 2+)
- `test_controller_emits_position_phase_scopes`.
- `test_real_redis_stream_take_profit_books_one_sell`.
- `test_real_redis_stream_safety_order_books_one_buy`.
- `test_rest_skips_stream_owned_take_profit_phase`.
- `test_rest_claim_blocks_stream_take_profit_for_same_candle`.

### 4.3 Regression
- Full backend test suite: `./venv/bin/python3 -m pytest backend/tests/ -q`
- Lint: `flake8 --max-line-length=120` on changed files.
- Symbol registry: `python scripts/symbol_registry.py --write`.

## 5. Implementation Slices

### Slice 1: Phase Model + Handler Skeleton + Unit Tests
- Extend constants in `route_ownership.py` and `execution_fence.py`.
- Add `stream_supports_position_phase` helper and tests.
- Update `BotStreamSubscription` with `position_phases_supported` and tests.
- Make `EntryAuthorizationSession.matches_scope` phase-agnostic.
- Create `StreamPositionPhaseHandler` and unit tests.

### Slice 2: Subscription/Controller Wiring
- Update `StreamRouteOwnershipController._scopes_for_subscription` to emit phase scopes.
- Update subscription index construction to derive `position_phases_supported` from bot config.
- Add controller tests.

### Slice 3: REST Co-Ownership
- Add `rest_owns_position_phase` and helpers in `pair_processor.py`.
- Add phase authorization for REST position execution.
- Add tests for mutual exclusion.

### Slice 4: Integration, Docs, Release
- Add real DB/paper exchange tests for DCA and TP.
- Run full suite, lint, symbol registry.
- Update `CHANGELOG.md` and `docs/architecture/backend.json`.
- Tag version bump per `CLAUDE.md`.

## 6. Commit Cadence
- Commit after each slice with the slice name as the commit message.
- No version bump or CHANGELOG update until Slice 4.
- Preserve the plan/spec files in `.plans/` across commits.

## 7. Open Questions / Risks
- REST currently does not use `FinalEntryAuthorizer` for DCA/TP. Slice 3 is required for safety; without it, double execution is possible.
- `StreamPositionPhaseHandler` must commit the DB session. This diverges from `StreamBaseOrderHandler` which rolls back. Keep the two handlers separate to make this divergence explicit.
- The stable order identity for safety/TP uses candle_start + phase. This is correct for idempotency but means a TP signal that spans multiple candles can execute once per candle. This matches REST behavior.

## 8. Current Status
- Worktree created from `main` at `04605e85`.
- Plan/spec drafted; starting Slice 1 next.
