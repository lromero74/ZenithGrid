# Fund-safety plan (2026-10-01, owner: Louis)

Governing invariant: **the sell condition the user specifies must be honored.**
TP-only configs never close at a loss; stop-loss configs exit protectively.
No code path may bypass the bot's own sell decision to close a position.

## What happened (v3.57.21, 2026-10-01)

An auto dust-close trigger defined dust as "remainder below the exchange
minimum" and skipped all sell gates. With ~$1 base orders on a ~$1-minimum
exchange, full deals in 1% dips qualified. 20 deals closed at small losses
across three waves (reopens re-armed the trigger while old code was live).
All reopened, histories restored, full ledger (3,475 closed deals) repriced
to within $0.01. v3.57.22 locked auto-close off, pinned by parametrized
lock tests (`backend/tests/trading_engine/test_dust_remnant.py`).

## Rules for any future autonomous close

1. Lock stays until Louis approves a specific rule. The lock tests are the
   ones that must change first — never silently.
2. Candidates re-enter through `_check_sell_gates` with the bot's resolved
   policy. Never around it. This makes protection per-bot automatically:
   SL exits flow, TP-only deals hold underwater.
3. Dust means leftover crumb after the deal effectively sold out — defined
   against the bot's own order sizes, never absolute minimums alone.
4. Paper-first soak for close-path changes; per-day cap + alerting on
   autonomous closes.
5. Deploy close-watch: first evaluation cycles after any trader deploy are
   checked for unexpected closes (this incident showed in 2 minutes).
6. Fund-safety review: close-path changes get a second reviewer (or Louis)
   with behavior previewed before ship.
