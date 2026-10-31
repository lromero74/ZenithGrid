# Paper positions in delisted products: slice 2 design (T-paper-delisted-positions)

Status: design approved with amendments (orchestrator #7793, base design #7786).
No close-path code exists yet. Code starts test-first after a GO on this note.

## Problem

Paper accounts hold open positions in products Coinbase has delisted. Those
positions can never be priced or sold through the normal path, so they hold
paper balances and keep generating not-found traffic.

## Decisions

1. **Target account, explicit.** Each call takes one `target_account_id`. A
   caller-supplied set of paper accounts is not accepted. Inside one DB
   transaction the target `Account` is read, and it must have
   `is_paper_trading` true and be owned by the requesting user (ownership comes
   from `account.user_id`).
2. **Price from history only.** The reference is the newest stored close from
   `trading.stream_candle_history`, read through
   `candle_history_store.load_history_windows`. The reader is exchange-scoped
   and account-independent. ONE_MINUTE is tried first. The slice-1 validation
   still applies: finite, positive, with a usable source and as-of.
3. **Reference must be fresh.** A reference older than **2 days** (172800 s) is
   rejected. Rejected or missing references leave the position open and log one
   WARNING per position per day.
4. **Close path is not `place_order`.** Paper `place_order` prices itself
   through `get_price`, which returns None for a delisted product. The close
   therefore needs one narrow paper-only method,
   `close_delisted_estimated(position, price, as_of, reason)`. It must call the
   SAME fill and balance code the paper sell uses. No hand-written balance rows
   and no raw SQL. Before any new function is added, the implementer runs
   `python3 scripts/symbol_registry.py --check <name>` and posts the output.
5. **Exit reason.** `exit_reason` is `delisted_paper_estimated`, with the price
   source and as-of appended as text. The model column is `String` with no
   length, so no migration is needed. A test asserts the reason string round-trips.
6. **Trigger is an operator script only.** A script with `--yes` gates writes;
   dry-run is the default. Nothing reachable from the live trader or monitor
   loops may call the close method. A test asserts this by checking that the
   function is referenced only from the script.
7. **Confirmed delisted.** A product counts only when `DeadProductTracker`
   reports it confirmed (5 consecutive not-found cycles) and a fresh not-found
   error is present in the same run, plus a reference that passes decision 3.
8. **Race-safe write.** One transaction does the read and the write. It locks the
   position with `SELECT ... FOR UPDATE`. The `UPDATE` filters on
   `status='open' AND account_id=<target> AND bot.account_id=<target>` (join),
   so a second run or a concurrent run closes nothing. `is_paper_trading` and
   the bot's account are re-checked inside the write transaction, not only at
   selection. A rowcount of 0 is treated as "already closed".
9. **Logging.** One WARNING per closed position with `account_id`,
   `position_id`, `product`, `price_source`, `as_of`.
10. **Prod.** Dry-run output for accounts 5, 7, 8, 9, 11 goes to the reviewer
    first. No prod write happens without an explicit GO, and a
    `pg_dump -Fc` of the trading schema must be taken first.

## Tests before code

- Same user, different account: untouched.
- Different user: refused.
- Real account holding the same product: untouched.
- Other paper account in a still-trading product: untouched.
- Invalid or missing reference, or a reference older than 2 days: untouched.
- Repeat run closes nothing.
- Rowcount-0 race closes nothing.
- Not reachable from the trader or monitor call graph (decision 6).
- `exit_reason` round-trips with its price source and as-of.
