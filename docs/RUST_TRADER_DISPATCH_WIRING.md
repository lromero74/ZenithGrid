# Rust trader dispatch wiring design

Base: `origin/main` at `263d42fabe53c73f838c8c68875f080c4179d18c`.

Design-only audit, based on this checkout. “Exists” means present in code; it
does not mean certified for production.

## 1. Current wiring map

| Component | Source and state | Existing tests / evidence |
|---|---|---|
| Account loaders | `backend-rs/src/trader_state_loaders.rs`: account-filtered bots, open positions, open orders, paper flag, plus `load_cycle_snapshot`, which reads paper flag, bots, open positions and NULL-account open-position markers once in one explicit `REPEATABLE READ READ ONLY` transaction (`CycleSnapshot`). Open positions are newest-first. Open orders validate account through both position and bot joins. | `tests/trader_state_loaders.rs`: `bots_loader_is_scoped_by_account_within_and_across_users`, `open_positions_loader_is_scoped_by_account_and_status`, `open_orders_loader_scopes_through_position_and_bot_account`, `open_orders_fail_closed_when_the_orders_bot_account_conflicts`. |
| One-pair core | `trader_runtime.rs::evaluate_account_bot_product(&CycleSnapshot, bot_id, product_id, &mut CapturedDecisionSnapshot)`: synchronous, no I/O. Validates the captured snapshot against the cycle snapshot, rejects inactive/missing bots, NULL-account or product-less open positions, ambiguous scope and unsupported strategy type, resolves frozen config, calls dispatcher. Returns intent only; no gate or executor. Before increment 1 it issued 4 queries per pair (bots, two EXISTS scope checks, open positions). | `tests/trader_runtime_dispatch.rs`: scope, null/duplicate position, frozen config, persisted trade state, newest-position ordering, unsupported strategy tests. |
| Pure dispatcher | `engine/strategy/intent.rs::evaluate_scoped_intent` selects the scoped open position then routes to existing `should_buy`/`should_sell`. Pure; no DB, scheduler, or execution authority. | `tests/strategy_intent_dispatch.rs`, `golden_strategy_decisions.rs`, and runtime dispatch tests. |
| Shadow caller | `shadow_runner.rs::run_shadow_snapshot` fences environment/account, loads one cycle snapshot (paper-status proof, bots, positions) and reuses it for every pair, builds a closed-candle mark and one RSI-14/FIFTEEN_MINUTE frame, calls the one-pair core for attributed open positions, appends journal records. Does not enumerate active bot products without positions, load balances/orders, or call gates. Candle history (ONE_MINUTE, and FIFTEEN_MINUTE for the RSI profile) is still read per pair on the pool, outside the snapshot: moving it onto the snapshot connection is the next increment. | `tests/test_shadow_runner_paper_flag.rs`: indicator golden, duplicate positions, stale/missing candle, exchange scope, and read-only pool tests. `tests/test_shadow_binary_sentinels.rs`: pre-connect refusals and no Redis path. |
| Entry-volume gate | `entry_gate.rs::evaluate_entry_volume_gate`: pure port over supplied config, paper flag, daily candles, stats, and book facts. No runtime caller or fetcher. | `tests/entry_gate.rs`: Python golden vectors, named real-account safeguards, seeded differential corpus. |
| Admission and sizing | `engine/signal/buy_decision.rs::decide_new_position` and `buy_budget.rs::allocate_budget` are pure helpers with golden coverage. Not called by runtime. `CapturedDecisionSnapshot.balance` is caller-provided; shadow supplies zero. No balance loader exists in `trader_state_loaders.rs`. | `tests/golden_signal_buy.rs`, `golden_sizing.rs`, `trader_decision_slice.rs`. Python comparison points include `signal_processor.buy_decision._decide_buy`, `_run_new_position_preflight`, and `IndicatorBasedStrategy.calculate_base_order_size`; no single Python function is established as a one-to-one match for Rust `allocate_budget`. |
| Pretrade gate | `pretrade_gate.rs::check_pretrade` composes validated catalog, exact account/product/currency/side bounds, precision and order minimums. Pure; no runtime caller. | `tests/pretrade_gate.rs`, `order_validation.rs`, `trader_product_catalog.rs`: authority/scope, product absence, exact bounds, precision, minimums. |
| Paper executor | `trader_paper_execution.rs` has transactional buy and take-profit close functions with account-row locking, paper-account checks, replay identity, rollback. Not called by runtime; not a complete order loop. | `tests/trader_paper_execution.rs`: atomicity, replay, concurrency, foreign/same-user-other-account isolation, rollback. |
| Binaries and lease | `zenith_trader.rs` validates config, connects DB/Redis, acquires a lease and serves health only; it schedules no evaluation or order. `zenith_shadow.rs` is a one-shot development reader/journal writer; it never connects Redis or acquires a lease. | `tests/trader_runtime_skeleton.rs`, `test_shadow_binary_sentinels.rs`, `test_shadow_runner_paper_flag.rs::binary_never_dials_redis_on_eligible_path`. |

The only connected route is:

```text
zenith_shadow -> dev-only read-only DB -> account loaders -> one-pair core
              -> journal append
```

There is no runtime path from `zenith_trader` to loaders, dispatcher, entry
gate, sizing, pretrade gate, or paper execution. (The loader module header
used to say “UNWIRED”; it was stale and was corrected with increment 1.)

## 2. Smallest next increments

Keep each increment independently reviewable. First increments remain
development/shadow-only: no canonical production lease and no order writes.

1. **Reuse one scoped state snapshot per shadow cycle.** *(Implemented:
   `load_cycle_snapshot`. Per-cycle state queries are now 4 regardless of
   pair count, down from 3 + 4N; candle reads remain per pair. The
   isolation/hook test seams live behind the `test-hooks` cargo feature,
   enabled for tests through a self dev-dependency.)* Extract a core that
   accepts already-loaded bot/position rows; stop re-querying state per pair.
   Load the cycle snapshot in an explicit PostgreSQL `REPEATABLE READ READ ONLY`
   transaction: `READ COMMITTED READ ONLY` takes a fresh snapshot per statement
   and can mix database states across pairs. Treat this as an intentional shadow
   consistency choice, not proof of temporal parity with Python's per-pair reads.
   Add a PostgreSQL concurrency test that changes rows between loader statements
   and proves every pair in one cycle sees the same snapshot. Do not add
   balance/order behavior. Files: `trader_runtime.rs`,
   `trader_state_loaders.rs`, `shadow_runner.rs`, and their PostgreSQL tests.
   Acceptance: same-user second-account and different-user fixtures; null,
   duplicate and wrong-scope refusal; stable multi-pair snapshot; read-only
   pool still rejects writes. Python references: `MultiBotMonitor.get_active_bots`,
   `pair_processor._resolve_strategy`, `pair_processor.process_bot_pair`.

2. **Enumerate configured active bot/product candidates in shadow.** Add
   products without open positions beside current open-position evaluation.
   Keep balance zero so this cannot authorize a buy; preserve neutral/captured
   provenance outside parity pairing. Files: `shadow_runner.rs`, runner PG
   tests, and Python-generated indicator golden only if another case is needed.
   Acceptance: no-position/open-position golden cases; inactive/unsupported
   strategy refusal; exchange scope; closed/forming candle boundary; no partial
   journal on failure. Python references: `IndicatorBasedStrategy.analyze_signal`,
   `should_buy`, `should_sell`.

3. **Add account-scoped balance and shadow admission.** Implement only the
   minimum account balance read needed by the decision, pass it into existing
   `decide_new_position` and `allocate_budget`, and compose the existing entry
   gate. No runner-local budget formula; no reservation survives shadow
   emission. Files: account loader, runtime/shadow composition, loader and
   shadow PG tests, Python-derived goldens. Acceptance: both account isolation
   dimensions, missing/invalid balance fails closed, budget boundary goldens,
   gate allow/block cases, zero writes. Python references:
   `signal_processor.buy_decision._decide_buy`, `_run_new_position_preflight`,
   `IndicatorBasedStrategy.calculate_base_order_size`. The exact Python field
   mapping for Rust `allocate_budget` remains unproven and must be written down
   from fixtures before treating this increment as parity-complete.

4. **Add shadow pretrade authorization only.** Construct a validated catalog
   and exact side bounds for the same account/product, call `check_pretrade`,
   and journal `order_intent` only after approval. Missing catalog, intent, cap,
   or scope is a refusal. Files: shadow composition and pretrade/catalog tests.
   Acceptance: catalog absence; exact cap/minimum/precision edges; account and
   product mismatch; no order, position, or balance writes. Python references:
   `services.order_validation.validate_order_size` and
   `product_precision.floor_to_precision`.

5. **Connect one allowlisted paper execution slice later.** After shadow
   evidence is accepted, connect the existing atomic paper executor for one
   indicator-based spot pair. Keep exchange transport and live accounts out.
   Files: paper execution adapter, runtime composition, focused PG tests.
   Acceptance: Python `buy_executor.execute_buy` and
   `sell_executor.execute_sell` parity; same-user-other-account and
   different-user isolation; replay idempotency; concurrent-fill serialization;
   injected failure rolls every write back.

6. **Schedule and hand over in a separate later task.** Only after decision
   and paper paths are certified, add scheduling/health. Require explicit
   Louis authorization, shared-Redis Python/Rust contention proof, lease-loss
   fencing before every side effect, and one-host-at-a-time deployment.
   Python references: `TradingLeaderLease.acquire`/`release` and the monitor
   scheduling path. Redis is per host; a lease cannot fence two different
   hosts.

## 3. Account isolation and cache keys

- Bots: `trading.bots.account_id = $1`.
- Open positions: `trading.positions.account_id = $1 AND status = 'open'`;
  nested trades are aggregated only through each selected position ID.
- Open orders: join `pending_orders.position_id` to positions and
  `pending_orders.bot_id` to bots; require **both** account IDs to equal `$1`.
  `pending_orders` has no account column.
- Paper proof: `trading.accounts.id = $1`.
- The dispatcher verifies the captured account/bot/product tuple; SQL checks
  uncertain open positions against the requested bot's account.
- Candle history is shared market data selected by exchange/product/timeframe,
  not account-owned data. There is no account-specific cache in these runtime
  modules. Any future cache containing account state must include `account_id`.

Existing loader proof includes
`bots_loader_is_scoped_by_account_within_and_across_users`; paper execution
adds `buy_refuses_same_users_other_account_position_with_no_writes`,
`buy_refuses_position_owned_by_another_user_with_no_writes`, and
`buy_replay_is_scoped_to_the_requesting_account`. New cycle/balance tests must
retain both a second account of the same user and a different user's account.

## 4. Lease boundary and Python ownership

Python acquires `zenith:trading-leader` in `backend/app/main.py` through
`TradingLeaderLease`; it uses atomic `SET key token NX EX` and token-checked
renew/release scripts. Rust uses the same key and compare-token Redis
operations in `trader_leader_lease.rs` (30-second TTL, 10-second renew; Python
uses the same TTL and a 5-second renew interval). Rust tests cover contention,
token-safe renewal/release, expiry and no revival after loss. The Rust skeleton
refuses production by default; only an explicit handover flag with the
canonical key passes config validation. Shadow has no lease path.

This is not yet a cross-language production proof: current tests exercise the
implementations separately. Before handover, add one test where Python and Rust
contend against the same isolated Redis key and exactly one wins; prove that
lease loss prevents subsequent execution. A shared key only fences processes
using the same Redis. Production and failback hosts have separate Redis, so the
old host must be stopped before the new one starts. Until runtime, parity,
cross-account proofs, cross-language lease test, and explicit authorization,
Python remains the only live trader for scheduling, decisions, balances,
budget/admission, validation, exchange calls, fills, and production writes.
Rust remains a development-snapshot shadow reader and journal emitter.

## 5. Open risks and decisions

- The standalone trader binary owns a dev/test lease but no worker loop; lease
  possession is not trading readiness.
- Shadow evaluates current open positions, not the full active bot/product
  universe, and supplies zero balance and empty ordinary inputs. Its RSI/candle
  path is one profile, not broad strategy parity.
- `evaluate_account_bot_product` allows `conditional_dca` and
  `indicator_based`, while the plan calls the dispatcher slice indicator-based
  long spot. Confirm and test this boundary before candidate enumeration grows
  the supported set.
- Shadow loads state, then its one-pair core queries it again. Transaction
  consistency and the loaded-state API should be decided before widening the
  cycle.
- `load_open_orders` exists but has no runtime consumer. DCA/reconciliation
  must not infer that no order is open until it is wired and tested.
- `check_pretrade` needs independent account/product-scoped intent and cap
  authority; a candidate amount alone cannot authorize an order.
- Keep Python pinned until parity, cross-account and cross-language lease
  proof, exact gates, paired review, and Louis's explicit handover are recorded.

## Evidence inspected

Rust: `trader_runtime.rs`, `trader_state_loaders.rs`, `shadow_runner.rs`,
`trader_leader_lease.rs`, `trader_paper_execution.rs`, `entry_gate.rs`,
`pretrade_gate.rs`, `engine/strategy/intent.rs`, both `zenith_*` binaries and
the tests named above. Python: `main.py`, `services/trading_leader.py`,
`monitor/multi_bot_monitor.py`, `monitor/pair_processor.py`,
`strategies/indicator_based.py`, `trading_engine/signal_processor/buy_decision.py`,
`trading_engine/buy_executor.py`, `trading_engine/sell_executor.py`,
`utils/entry_gates.py`, and `services/order_validation.py`.
