# Plan: Toggleable Stream DCA/TP Execution

## Context
ZenithGrid's streaming market-data path currently executes only **base orders**. Safety/DCA and take-profit phases for existing positions remain on the REST polling path, even when the bot is enrolled in stream execution. The user wants explicit per-bot toggles that optionally move DCA and TP into the stream path.

## Goals
1. Add per-bot strategy_config toggles: `stream_safety_orders_enabled` and `stream_take_profit_enabled`.
2. Extend stream ownership/execution to cover `safety_order` and `take_profit` phases.
3. Reuse existing fail-closed guards (mark-profit, slippage, limit-close dedupe) without duplication.
4. Keep REST the default for DCA/TP; streaming is opt-in per phase.
5. Prevent double execution across stream/REST boundaries.
6. Follow TDD: tests before implementation.
7. Update architecture docs and CHANGELOG.

## Non-Goals
- Replace REST path; both paths continue to exist.
- Change indicator math, strategy types, or fee calculations.
- Enable DCA/TP stream execution by default for real accounts.

## Key Findings from Code Inspection
- `route_ownership.py`: `OWNERSHIP_PHASES = {"base_order"}` and all Lua scripts already carry a `phase` field; extending the allowed set is low-risk.
- `execution_fence.py`: `EXECUTION_PHASES = {"base_order"}` and `ExecutionDecision` already validates phase; extending is low-risk.
- `entry_authorizer.py`: The `FinalEntryAuthorizer` / `EntryAuthorizationSession` is entry-specific in naming but actually generic (uses `phase` from `ExecutionDecision`). The `matches_scope` method hardcodes `phase == "base_order"`, which needs to become phase-agnostic or parameterizable.
- `route_ownership_controller.py`: `_scopes_for_subscription` hardcodes `phase="base_order"`. Needs to emit phase-specific scopes based on toggles.
- `stream_base_order_handler.py`: Uses `base_order_only=True`, `position_override=None`, and rolls back the DB session. Position-phase execution needs the opposite: load the existing position, pass it as override, and commit on success.
- `shadow_evaluator.py`: Already evaluates all phases in `analyze_snapshot` (returns `safety_order_signal`, `take_profit_signal`); it just needs to not suppress when a position exists and DCA/TP stream is enabled.
- `trading_engine/signal_processor/__init__.py`: `process_signal` calls `_decide_and_execute_sell` when a position exists and commits at the end. It does NOT auto-commit inside buy/sell helpers; the caller commits. So the stream handler must commit after a successful engine call.
- `pair_processor.py` (REST): Currently only uses `FinalEntryAuthorizer` for **base-order** entries. Existing-position DCA/TP does **not** use the execution-decision fence. This is a gap: if stream executes safety/TP and REST also runs, double orders are possible.

## Refinement #2 — Handler Design
Do **not** generalize `StreamBaseOrderHandler`. Instead, create a sibling `StreamPositionPhaseHandler` with clear responsibilities:
- Accept only `safety_order` or `take_profit` phases.
- Load the exact open position for the (account, bot, product) scope.
- Suppress if >1 open position, no open position, or the phase toggle is off.
- Use `ShadowStrategyEvaluator.analyze_snapshot(bot, position, work)` to get the pre-analyzed signal.
- Authorize via `FinalEntryAuthorizer` using an `ExecutionDecision` with the correct phase.
- Pass `position_override=position` into `StrategyTradingEngine.process_signal` with the pre-analyzed signal.
- Commit the DB session if the engine returns a trade/closing action; rollback if suppressed or no action.
- Log indicator diagnostics for the phase.

## Refinement #3 — REST Co-Ownership (Safety Critical)
The biggest risk is double execution. Two complementary fixes are required:
1. **Stream side:** only executes DCA/TP when the route ownership for that phase is STREAM and the execution-decision claim succeeds.
2. **REST side:** before executing DCA/TP for a position, `pair_processor.py` must check whether stream owns the relevant phase. If stream owns `safety_order` or `take_profit` for the route, REST must skip that phase for the candle.

Because REST currently does not use `FinalEntryAuthorizer` for DCA/TP, we also need to make REST claim the execution-decision for DCA/TP when it does execute. This lets the stream side detect contention even if ownership transitions mid-flight.

Practical approach:
- Add a helper `rest_owns_position_phase(bot, product_id, phase, ...)` that checks the durable `RouteOwnershipStore` for the phase. REST `_execute_trades` will consult this and skip the phase if stream owns it.
- Add `build_rest_phase_authorization_session(authorizer, exchange, decision)` analogous to entry authorization but for safety/TP phases. Use it inside `_execute_trades` before calling `process_signal` for each existing position, or once per phase if all positions share a phase.

## Refinement #4 — Incremental Slices
Slice 1 (this session): Phase model extension + handler skeleton + unit tests.
- Extend `OWNERSHIP_PHASES` and `EXECUTION_PHASES` to include `safety_order`, `take_profit`.
- Add `stream_supports_position_phase(strategy_config, phase)` helper in `ownership.py`.
- Add `position_phases_supported` to `BotStreamSubscription` and update fingerprint/validation.
- Create `StreamPositionPhaseHandler` with full unit test coverage using mocks.
- Make `EntryAuthorizationSession.matches_scope` phase-agnostic.

Slice 2: Subscription/controller wiring.
- Update `StreamRouteOwnershipController._scopes_for_subscription` to emit DCA/TP scopes when toggles are enabled.
- Update subscription builder to pass `position_phases_supported`.
- Add tests for controller scope expansion.

Slice 3: REST co-ownership.
- Add `rest_owns_position_phase` helper.
- Update `pair_processor.py` `_execute_trades` to skip phases owned by stream and to use phase authorization for the phases REST still owns.
- Add tests proving no double execution.

Slice 4: Integration / end-to-end.
- Add real DB + paper exchange test for stream safety order and stream take-profit.
- Run full suite, lint, symbol registry.
- Update docs and CHANGELOG.

## Refinement #5 — Test Strategy and Commit Cadence
- Every slice begins with RED tests.
- Commit after each slice with a clear message:
  - `slice 1: extend phase model and add StreamPositionPhaseHandler`
  - `slice 2: wire DCA/TP phases into subscription ownership`
  - `slice 3: make REST respect stream-owned position phases`
  - `slice 4: integration tests and docs`
- Final commit bumps version and updates CHANGELOG only when all slices pass.

## Files to Modify
- `backend/app/market_stream/route_ownership.py`
- `backend/app/market_stream/execution_fence.py`
- `backend/app/market_stream/subscriptions.py`
- `backend/app/market_stream/route_ownership_controller.py`
- `backend/app/market_stream/entry_authorizer.py` (minor: `matches_scope` phase-agnostic)
- **New:** `backend/app/market_stream/stream_position_phase_handler.py`
- **New:** `backend/tests/market_stream/test_stream_position_phase_handler.py`
- `backend/tests/market_stream/test_ownership.py`
- `backend/tests/market_stream/test_execution_fence.py`
- `backend/tests/market_stream/test_subscriptions.py`
- `backend/app/monitor/pair_processor.py` (Slice 3)
- `docs/architecture/backend.json`
- `CHANGELOG.md`

## Immediate Next Action
Commit the refined plan, then begin Slice 1 with RED tests for `route_ownership.py` phase validation.
