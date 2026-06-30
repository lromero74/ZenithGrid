# PRP: US Perps Bull-Flag 2R Bot (backtest + paper-trade)

**Status:** Draft for review
**Author:** Eli (Claude) + Louis
**Date:** 2026-06-30
**Feature:** A leveraged perpetual-futures "setup" bot that enters on a bull-flag
breakout, risks a defined stop (1R = entry − pullback low), targets 2R with a
trailing take-profit, and trails a stop the rest of the way — runnable in
**backtest** and on the **paper-trading account** before any real money.

---

## Context & Goal

### The problem
Louis wants a bot that targets **2R** (twice the risked amount) per trade with a
hard stop and trailing take-profit. On **spot** this is impractical — capturing
2R on a tight stop requires the asset itself to move a large %, and deals take
forever to close. **Leveraged perpetual futures** solve this: with 5–10x leverage
a ~4–5% adverse move is 1R, and a 2R win is a healthy return on margin without
the coin needing to moon.

As of **2025-07-21**, US retail can trade **CFTC-regulated perpetual futures via
Coinbase Financial Markets (CFM)** — `BTC-PERP` / `ETH-PERP`, up to 10x leverage,
through the Advanced Trade API. Louis's account is **confirmed enabled and funded**
($40.03 in the CFM futures account).

### What already exists (verified in code, 2026-06-30)
The 2R bull-flag setup logic **is already live for spot**:
- `app/strategies/bull_flag_scanner.py::detect_bull_flag_pattern` — finds pole →
  flag (pullback) → confirmation; computes `stop_loss = pullback_low`,
  `risk = entry − stop_loss`, `take_profit_target = entry + risk × reward_risk_ratio`
  (**default 2.0 = 2R**). Returns `pattern_data` = `{entry_price, stop_loss,
  take_profit_target, risk, reward, risk_reward_ratio, ...}`.
- `app/trading_engine/trailing_stops.py` — the R-engine: `setup_bull_flag_position_stops`
  (sets `entry_stop_loss`/`entry_take_profit_target`), `check_bull_flag_exit_conditions`
  (TTP activates at 2R then trails from peak by 1R; TSL trails up by 1R until TTP
  activates). **Long-only today.**
- `app/monitor/bull_flag_processor.py::process_bull_flag_bot` — the live loop:
  scans, opens spot positions, calls `setup_bull_flag_position_stops` on entry and
  `check_bull_flag_exit_conditions` each tick.
- Perps **plumbing** exists: `Bot.market_type ∈ {spot, perps}`, `perps_executor.py`
  (`execute_perps_open`/`close`), `perps_monitor.py`, `Position` has `leverage`,
  `perps_margin_type`, `liquidation_price`, `entry_stop_loss`, `entry_take_profit_target`,
  `trailing_*`. Order placement (`create_perps_order` → `order_api.create_bracket_order`)
  uses **venue-neutral** standard brokerage endpoints.

### The three real gaps
1. **R-engine is not wired to the perps path.** `execute_perps_open` sets a *fixed*
   exchange bracket from static `tp_pct`/`sl_pct` and never calls
   `setup_bull_flag_position_stops`; `perps_monitor` never calls
   `check_bull_flag_exit_conditions`. So a perps position gets **no 2R / no trailing**.
2. **Backtest engine can't run bull-flag and knows no leverage.** `run_backtest`
   instantiates a *registered* `TradingStrategy` and exits via `strategy.should_sell`.
   Bull-flag is **not registered** and its exits live in the monitor/trailing_stops.
   `SimulatedBroker` is spot, long-only, single-position, no leverage/funding/liquidation.
3. **Paper-trading client has no perps.** `paper_trading_client.py` is a pure spot
   simulator — no `create_perps_order`, leverage, margin, funding, or liquidation.

### Venue note (deferred)
The perps **read/account** layer (`coinbase_api/perpetuals_api.py`, the
`link_perps_portfolio` flow) is hard-coded to the **INTX** namespace
(`/api/v3/brokerage/intx/...`, `BTC-PERP-INTX`), which is **closed to US persons**.
US CFM uses different read endpoints + `BTC-PERP`/`ETH-PERP` symbols. **This is
Phase 3 (live) only** — Phases 1–2 (backtest + paper) have zero venue dependency.

### Goal / definition of done (this PRP covers Phases 0–2)
- Backtest BTC-PERP / ETH-PERP bull-flag-2R over historical candles, with leverage
  and liquidation modeled, producing a performance report.
- Run the same bot on the **paper account** with simulated perps (leverage, margin
  reservation, liquidation, 2R/trailing exits) end-to-end.
- Live US-CFM trading (Phase 3) is scoped here but **not built** until paper proves out.

---

## Implementation Blueprint

### Phase 0 — De-risk research (no code; ~½ day)
- Confirm **nano contract sizing vs the $40 balance**: nano = 1/100 unit; with the
  10-USDC min notional and 1–10x leverage, compute the smallest viable position for
  BTC-PERP vs ETH-PERP. (Likely ETH-PERP only at small size — document it.)
- Confirm whether the existing spot bull-flag bot is **actively running** for any
  account (so we don't disturb it) — `process_bull_flag_bot` dispatch in
  `multi_bot_monitor`.
- Lock the bot config schema (below).

### Phase 1 — Backtest the strategy under leverage (the edge check)
A dedicated bull-flag backtest path (the generic registry replay can't express
monitor-driven exits). **Single source of truth:** reuse `detect_bull_flag_pattern`
and the `trailing_stops.py` math — do **not** re-implement the 2R/trail formulas.

- New `app/backtesting/bull_flag_backtest.py`:
  - Replay candles; at each step feed the trailing window to `detect_bull_flag_pattern`.
  - On a detected pattern → open a simulated leveraged position (entry, `stop_loss`,
    `take_profit_target` straight from `pattern_data`).
  - Each subsequent candle → run the **same** TSL/TTP transition logic as
    `trailing_stops.py` (extract the pure decision math into a sync helper both the
    live async functions and the backtest call, to keep one implementation).
  - P&L = `(exit − entry)/entry × leverage × margin` (long); model **liquidation**
    (price where loss = margin → forced close at a loss) and **fees**; funding is
    optional/approximated for backtest (flag it).
  - Produce a `BacktestResult` (reuse the existing dataclass / `to_dict`).
- Expose via `backtesting_router.py`: accept `market_type="perps"`, `leverage`,
  `reward_risk_ratio`, products `[BTC-PERP, ETH-PERP]`. Add a `BacktestRequest`
  variant or a dedicated `/backtest/bull-flag` endpoint.
- Frontend: a minimal backtest config + result view (or reuse the existing backtest
  UI if it can pass the new params).

### Phase 2 — Paper perps simulation (run it on the paper account)
- Wire the R-engine into the perps path so it's identical live/paper:
  - `execute_perps_open`: when the bot is bull-flag, accept `pattern_data` and call
    `setup_bull_flag_position_stops(position, pattern_data)` (set 1R/2R fields) instead
    of only static bracket pct. Thread `pattern_data` through `buy_decision.py:552`.
  - `perps_monitor`: call `check_bull_flag_exit_conditions` each cycle and
    `execute_perps_close` on trigger.
- Add a **paper perps path** to `paper_trading_client.py`:
  - `create_perps_order` / `close_perps_position` mirroring the real client's
    interface, against a simulated **USDC margin** balance.
  - Simulate: margin reservation (`notional / leverage`), `liquidation_price`,
    leveraged realized P&L on close, optional funding accrual. No `/intx/` calls.
  - `exchange_clients/factory.py`: a paper account with `market_type=perps` bots
    resolves to this path.
- Create the bot **stopped** on the paper account (CLAUDE.md rule 8); Louis starts it.

### Phase 3 — Live US CFM venue adapter (SCOPED, NOT BUILT here)
- Repoint `perpetuals_api.py` `/intx/` reads → CFM balance-summary/positions endpoints.
- CFM futures-account "link/detect funded account" flow (replaces INTX portfolio UUID).
- `perps_monitor` position-sync source → CFM positions.
- Drop `-INTX` symbol suffix (`BTC-PERP`/`ETH-PERP`); order placement already works.
- Tiny live size after paper proves out.

### Bot config schema (locked in Phase 0)
```jsonc
{
  "strategy": "bull_flag",
  "market_type": "perps",
  "products": ["ETH-PERP"],          // BTC-PERP if sizing allows
  "leverage": 5,                      // 1–10
  "margin_type": "ISOLATED",          // bounded loss per position
  "reward_risk_ratio": 2.0,           // the 2R target
  "min_pullback_candles": 2,
  "max_pullback_candles": 10,
  "budget_mode": "fixed_usd_amount",
  "fixed_usd_amount": 10.0,           // >= 10 USDC min notional
  "max_concurrent_positions": 2,
  "candle_granularity": "..."         // confirm scanner's expected granularity
}
```

---

## Files Created / Modified

**Phase 1 (backtest)**
- `backend/app/backtesting/bull_flag_backtest.py` (new)
- `backend/app/trading_engine/trailing_stops.py` (extract pure TSL/TTP decision
  helpers; no behavior change — parity-tested)
- `backend/app/routers/backtesting_router.py` (perps/leverage params)
- `backend/tests/backtesting/test_bull_flag_backtest.py` (new)
- frontend backtest config/result (minimal)

**Phase 2 (paper)**
- `backend/app/exchange_clients/paper_trading_client.py` (perps simulation path)
- `backend/app/trading_engine/perps_executor.py` (accept + apply `pattern_data`)
- `backend/app/trading_engine/signal_processor/buy_decision.py` (thread `pattern_data`)
- `backend/app/services/perps_monitor.py` (run `check_bull_flag_exit_conditions`)
- `backend/app/exchange_clients/factory.py` (paper perps routing)
- `backend/tests/...` (paper perps open/close/liquidation, R-engine-on-perps)

**DB:** Phases 1–2 likely need **no migration** — `Position` already has every perps
+ R field, and paper balances are JSON (simulate a USDC margin balance). Confirm in
Phase 0; if a paper-margin field is needed, idempotent migration + setup.py + tests.

---

## Validation Gates
```bash
# Python lint
backend/venv/bin/python3 -m flake8 --max-line-length=120 <changed files>
# Tests (TDD — write first)
cd backend && ./venv/bin/python3 -m pytest tests/backtesting/test_bull_flag_backtest.py -v
cd backend && ./venv/bin/python3 -m pytest tests/ -v   # full suite green, zero warnings
# Parity: extracted TSL/TTP helper == live trailing_stops behavior (known cases)
# TS check (if frontend touched)
cd frontend && npx tsc --noEmit
# Symbol registry (new functions)
python scripts/symbol_registry.py --check <new_fn>; python scripts/symbol_registry.py --write
```
**TDD musts:** 2R target math == `entry + risk×2`; long TSL trails up only;
TTP activates at 2R then trails by 1R; liquidation forces a −margin close;
leverage multiplies P&L correctly; account-scoping (paper account isolation);
`reward_risk_ratio` other than 2.0 still correct.

## Commercialization Check
- [x] Works for multiple users (account-scoped; per-bot config)
- [x] Credentials unaffected (paper has none; live reuses encrypted account creds)
- [x] Would users pay — leveraged, risk-defined setup bot is a premium tier
- [x] Differentiates from the DCA/grid bots already shipped

## Rollback Plan
- Phases 1–2 are additive (new backtest path, new paper code path, new stopped bot).
  Revert the branch; no schema change to undo (confirm in Phase 0).
- The bot is created **stopped**; nothing trades until Louis starts it, and it's
  paper-only — no real funds at risk in this PRP's scope.
- `pg_dump -Fc` before any migration if Phase 0 finds one is needed.

## Quality Score
**8/10** for one-pass on Phases 1–2. The strategy math and perps fields already
exist and are reused (high confidence). Main unknowns: exact nano-contract sizing
(Phase 0), and how cleanly the TSL/TTP math extracts into a shared sync helper
without disturbing the live async path (parity tests cover it). Phase 3 (live CFM)
is intentionally deferred and would warrant its own ~7/10 PRP after paper validates.
