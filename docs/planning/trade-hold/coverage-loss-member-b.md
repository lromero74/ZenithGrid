# Coverage Loss on Drawdown — Member B (Engine / Math)

**Item:** Decision 15 + 15b (DECISIONS.md). Investigated against the code
first; every load-bearing claim below carries a file:line citation.
Repo state read: `canonical clone`, `main` (v5.0.19 era).
The trade-hold feature is not built yet, so "the hold" below means the
round-1/round-2 design (held total subtracted inside
`calculate_market_budget` before per-bot percentages); where I trace
"what happens," I trace it through the budget code that exists today,
which is the code the subtraction will land in.

---

## 0. The ground fact: coverage has no state today

`compute_expense_coverage`
(`backend/app/services/expense_service.py:370`) is a **pure, stateless
function**. It takes items + projected income + account balance and
returns statuses. Nothing persists a per-item coverage result, nothing
diffs two runs, and there is no caller that runs it continuously. Its
only production callers are request- and schedule-driven:

- Report generation: `backend/app/routers/reports_generation_router.py:328-360`
  (also `backend/app/services/reports/report_goal_progress.py:360`).
- The items-list endpoint, live per HTTP request:
  `reports_generation_router.py:317-360` (`GET /goals/{goal_id}/expenses`
  runs the waterfall so each row shows live `waterfall_status`).
- Goal snapshots: `backend/app/services/goal_snapshot_service.py:263` and
  `:480`, `:584` — invoked from the daily account-snapshot job (below).

So today a "coverage flip" is not an event anywhere in the system. The
same balance can be rendered covered at 09:00 and uncovered at 09:05 and
the system notices nothing, because noticing requires a stored prior
state and a comparison, and neither exists. **Decision 15's entire
detection problem is: choose the moments at which we run the waterfall,
persist the result per (goal, item), and diff.** Everything else in
this memo is about choosing those moments honestly and defining what a
diff means.

A second ground fact, easy to miss: the two callers do not even feed
the waterfall the same inputs.

- The report/items path derives projected income **from the balance**:
  `projected_monthly = account_balance * monthly_rate`
  (`reports_generation_router.py:348`), with `account_balance` read from
  the latest `AccountValueSnapshot` row
  (`backend/app/services/reports/report_data_service.py:55-70`) — i.e.
  from the daily snapshot job, up to ~24h stale, not from the live API.
- The goal-snapshot path derives income from **realized profit**
  (`goal_snapshot_service.py:255-258`, daily profit × period days) and
  calls the waterfall with **no `account_balance` at all**, so it runs
  the `account_balance=0` branch (`expense_service.py:377` default) and
  never exercises the savings-reservation model.

The trade-hold design must name ONE canonical coverage evaluation (the
report-path inputs: live balance + balance-derived projection) and run
detection against that one. Diffing across the two input bases would
manufacture flips out of methodology, which is decision 15b's trap in a
second costume.

---

## 1. Detection point and latency (Question 1)

### 1.1 How the system observes a withdrawal today — three clocks

**(a) The transfer ledger: ~24h clock.** Withdrawals become rows in
`reporting.account_transfers` (`backend/app/models/reporting.py:404`)
only via transfer sync. The sync job is registered at
`backend/app/monitor/scheduler.py:119-127`: `run_transfer_sync_once`
on a **24-hour interval**, first run 20 minutes after startup. There is
a manual trigger (`POST /transfers/sync`,
`backend/app/routers/transfers_router.py:73-88`) and the sync is
incremental-capable (`sync_transfers(..., since=...)`,
`backend/app/services/transfer_sync_service.py:96`), but nothing calls
it more often. Withdrawal types are `{"fiat_withdrawal",
"exchange_withdrawal", "cardspend"}` — note `cardspend` is a
withdrawal type, so an ordinary card purchase is indistinguishable in
kind from an emergency withdrawal at this layer
(`backend/app/coinbase_api/transaction_api.py:24`).

**(b) The balance snapshots: ~24h clock.** `run_account_snapshot_once`
runs every 24h, first run 5 minutes after startup
(`scheduler.py:130-138`); it captures goal snapshots
(`backend/app/services/account/account_snapshot_service.py:264-265`),
which is the only place a coverage result is ever persisted — and even
there only as goal-level totals, not per-item statuses. The report
path's balance input comes from these snapshots (§0), so the report
itself can be a day behind the real balance.

**(c) The trader's budget path: the only near-real-time clock.** On
every signal evaluation, `_calculate_budget` calls
`exchange.calculate_market_budget(quote_currency, bypass_cache=True)`
(`backend/app/trading_engine/signal_processor/_shared.py:346-355`),
which reads the raw currency balance from the Coinbase API
(`backend/app/coinbase_api/account_balance_api.py:706-711` via
`get_currency_balance`, `:311`). The aggregate cache is bypassed; the
per-currency balance cache is 60s (`BALANCE_CACHE_TTL = 60`,
`backend/app/constants.py:124`; cache set at
`account_balance_api.py:341`). So the trader sees a **posted**
withdrawal within ~60 seconds plus one signal cycle. But the trader
never runs the waterfall, knows nothing of coverage, and (today) has
no holds to defend.

### 1.2 Realistic detection latency, stated plainly

A Coinbase withdrawal is invisible to every clock until Coinbase posts
it (posting lag is outside our control and outside the feed — round 3's
finding). After it posts:

| Detection hook | Latency after posting |
|---|---|
| Trader budget path (new) | ≤ ~60s + one signal cycle |
| Transfer-sync insertion hook | up to 24h (scheduler interval) |
| Daily snapshot backstop | up to 24h |

Any design that hangs decision-15 notification solely on the transfer
ledger is a design that can tell the user "your rent is no longer
covered" a full day after the money left — and a full day after the
trader, trading on live balances the whole time, has already had the
chance to spend the remainder. The notification would be accurate and
useless.

### 1.3 Recommended detection architecture

Three triggers, one canonical evaluation, one persisted state:

1. **Safety clamp in the trader path (no waterfall needed).** The
   budget path already reads fresh balance every cycle. The engaged-
   hold subtraction (§3) is clamped there, locally, so the trader can
   never trade money that is not there regardless of notification
   latency. This is arithmetic, not detection, and it is never allowed
   to wait for the 24h clocks.
2. **Flip evaluation on transfer-sync insertion.** When a sync inserts
   a new `WITHDRAWAL_TYPES` row for an account that has armed items,
   run the canonical evaluation for that account's goals, diff against
   persisted per-item state, and emit decision-15 events for genuine
   flips (§5's rule decides "genuine"). This is the notification-grade
   trigger: the ledger row is also the **cause** the notification must
   name (decision 15(iii)), with amount and date attached.
3. **Daily snapshot as backstop.** The snapshot job already computes
   coverage daily; diffing there catches anything the sync hook missed
   (e.g., a balance drop caused by trading losses rather than an
   outflow — no transfer row exists for that cause, and decision 15's
   notification must then name "account balance decline," not a
   withdrawal).

Optionally, the sync interval for accounts with armed items can be
raised (the `since=` parameter makes incremental syncs cheap), but
that is an optimization, not a correctness leg; I do not rest the
design on it.

**Persisted state required:** per (goal_id, item_id): last coverage
status, last covered amount, last evaluation timestamp, and the
evaluation basis (balance + projected income used). A flip is a
transition of the persisted status, never a single raw recompute —
this is also what makes §5's anti-artifact rule implementable.

---

## 2. Flip order: exactly what a $X drop does to the waterfall (Question 2)

Items are processed in one pass, in list order. In `custom` sort mode
(the mode the report path uses, `reports_generation_router.py:353-356`)
expenses and savings targets interleave by `sort_order`
(`expense_service.py:515-527`). Two pools are consumed as the pass
descends:

- `remaining_balance` — the balance pool, consumed ONLY by savings
  targets (`_apply_savings_target_entry`).
- `current_income` — the income pool, consumed by expenses and shrunk
  by savings earmarks.

A balance drop ΔB reaches the waterfall through **two channels at
once**, because of how the caller builds the inputs:

- **Channel 1 (balance pool):** `remaining_balance` starts ΔB lower.
- **Channel 2 (income pool):** projected income is `account_balance ×
  monthly_rate` (`reports_generation_router.py:348`), so the income
  pool shrinks by `ΔB × monthly_rate × (1 − tax_pct/100)` per period
  (`income_after_tax`, `expense_service.py:397`). The per-unit
  `income_rate` is a ratio and does not change (`expense_service.py:401`),
  so earmark proportions are stable; the pools themselves are smaller.

Walking the pass after a drop, the flips occur in strict list order,
and the flip set is always a **suffix phenomenon with at most two
frontiers**:

**Frontier 1 — the savings gate.** Each savings target reserves
`dynamic_reserved = min(capital_required, remaining_balance)`
(`expense_service.py:555`). The first target whose `capital_required`
exceeds the reduced balance at its position goes `partial`
(`coverage_pct = dynamic_reserved / capital_required`,
`expense_service.py:591-598`), sets `state.blocked = True`
(`expense_service.py:610`), and **every item below it — expenses and
later savings targets alike — is forced to `blocked` at 0%**
(expenses: `expense_service.py:644-650`; savings targets below reserve
0 and report `blocked`: `expense_service.py:548-555`, `:585-588`).
One savings target crossing its threshold therefore flips the entire
tail below it in a single step. This is the cascade Louis's Dec 18
walkthrough already produced (the Zoho Mail "Blocked" line), and it is
the dominant flip mechanism for balance drops, because savings targets
consume the balance pool dollar-for-dollar while expenses consume the
income pool at `monthly_rate` cents per balance dollar.

**Frontier 2 — income exhaustion.** Expenses consume `current_income`
in order (`_apply_expense_entry`, `expense_service.py:637`). The first
expense the reduced income cannot fully pay becomes the run's single
`partial` item: `coverage_pct = current_income / amount`, `shortfall`
recorded, `current_income = 0`, `has_uncovered_expense_above = True`
(`expense_service.py:652-660`). **Every expense below it becomes
`uncovered` at 0%** (`expense_service.py:661-667`). At most one expense
in any run is partial; the partial frontier is exactly one item wide.

**Interaction between the frontiers.** A partial/uncovered expense
sets `has_uncovered_expense_above`, which forbids any savings target
below it from reserving at all (`dynamic_reserved = 0`,
`expense_service.py:548-555`) even if balance remains — income failure
above starves capital reservation below. Conversely a blocked savings
target zeroes the expenses below it regardless of income. Whichever
frontier is hit first, in list order, determines the shape of the
loss; everything below the first frontier is lost with it. **There is
no proportional sharing and no re-ranking: the user's own list order
is the triage order.** (This is also the honest answer to Louis's
floated alternative in decision 15 — letting the user pick which items
lose coverage: the waterfall already encodes a user-chosen priority,
their sort order. A per-event picker would ask the user to re-litigate
their own standing priority at the worst moment, mid-emergency. My
recommendation: the waterfall order decides, the notification names
what it decided, and the user can re-order the list afterward, which
re-decides the next event. Flagged for the synthesis; it is a Louis
call, not a math result.)

**The partially covered item and decision 2.** When an item is
partial, the waterfall reports `coverage_pct` and `shortfall` fresh on
every run; nothing is stored. Under round 1, the hold's amount is the
covered portion **snapshotted at window open and frozen for the
window**. A mid-window recompute that lowers the item's covered
portion must therefore NOT re-snapshot the engaged hold downward
(§3.3). The recompute changes the item's *status record* and its
*next* occurrence; the engaged occurrence keeps its snapshot.

---

## 3. The hard case: engaged hold, then a withdrawal (Question 3)

### 3.1 Tracing the math through today's budget code

Round 1's enforcement: subtract the summed held total from the
free-balance component inside `calculate_market_budget`
(`account_balance_api.py:646`), before per-bot budget percentages, so
Python trader, soft ceilings, and the Rust strangler inherit it. The
paper mirror is `paper_trading_client.py:840` (same shape; paper
balances are an internal ledger, so a paper "withdrawal" is an in-app
act visible immediately — no sync lag, same clamp requirement).

Say the summed snapshot is H and the post-withdrawal free balance is
B′ < H. The naive subtraction gives free = B′ − H < 0. Follow a
negative aggregate downstream:

1. `Bot.get_reserved_balance(aggregate)` returns `aggregate ×
   budget_percentage / 100` — negative in, negative out
   (`backend/app/models/trading.py:300-320`). (Its legacy branch is
   worse: with `budget_percentage == 0` it returns the static
   `reserved_usd_balance`/`reserved_btc_balance`, ignoring the
   aggregate entirely.)
2. `_calculate_budget` gates on `if reserved_balance > 0:`
   (`_shared.py:359`). A negative or zero reserved balance falls into
   the `else` at `_shared.py:506-510`: **`quote_balance = await
   trading_client.get_quote_balance(product_id)` — the FULL raw
   portfolio balance.** This is the fallback round 1 flagged, and in
   the over-held case it is catastrophic and silent: the more the
   account is over-held, the more completely the hold evaporates, and
   the bot trades the entire remaining balance — the exact dollars the
   engaged hold exists to protect, in Louis's expensive direction,
   with no error anywhere.
3. Even short of the fallback, the split paths assume non-negative
   inputs: FULL mode clamps an exhausted pair pool to 0
   (`_shared.py:424-443`), but SPLIT mode takes
   `min(per_position_budget, reserved_balance)` (`_shared.py:406`)
   with no floor, so a negative reserved balance would propagate a
   negative quote balance into order sizing.

**Non-negotiable build constraints that fall out of this trace:**

- The held subtraction clamps at zero: `free = max(0.0, raw − H)`.
  The codebase already speaks this idiom in the same function:
  `total_value = max(0.0, total_value - base_held)`
  (`account_balance_api.py:735`).
- The `_shared.py:506-510` fallback must be closed **for the holds
  path**: a zero that arises because holds consumed the free balance
  is a hard zero (no new risk), never a license to use the raw
  balance. If the subtraction is implemented by reducing the aggregate
  upstream of `get_reserved_balance`, the fallback triggers exactly
  when holds bind hardest — so either subtract after the per-bot
  budget is computed, or carry a `holds_applied` flag that suppresses
  the fallback. (Independently of holds, that fallback deserves the
  committee's attention: any path that zeroes `reserved_balance`
  silently upgrades a bot to the full portfolio balance.)

### 3.2 What the engaged hold cannot do

It cannot block the withdrawal. Withdrawals are initiated at Coinbase,
outside the app; by the time any of our three clocks sees one, the
money is gone. It also cannot distinguish, from the ledger alone,
between (a) the user withdrawing to pay this very bill from their bank
(decision 6's expected path — the withdrawal IS the hold succeeding),
(b) an emergency withdrawal that endangers the bill (decision 15's
case), and (c) an unrelated cardspend (a `WITHDRAWAL_TYPES` member).
The matcher (§5) plus decision 11's confirm flow is what separates
(a) from (b)/(c), after the fact.

### 3.3 My mid-window rule

**The engaged hold keeps its snapshot; its effective subtraction is
`min(H, available free balance)`; it never releases early, never
shrinks permanently, and re-binds automatically if funds return
before window end.**

- *Keeps its snapshot:* the snapshot is the accounting truth of what
  the user armed and what the window promised. Shrinking it mid-window
  would free exactly the dollars the bill needs, in the expensive
  direction, and would make the audit log lie about what was held.
- *Effective subtraction clamps:* a hold can only hold money that
  exists. `min(H, free)` is not a policy choice, it is arithmetic —
  the alternative is the negative-aggregate trace in §3.1.
- *No early release on underfunding:* release conditions stay exactly
  the settled set (window end per 12-R, confirmed payment, manual
  release). An underfunded hold whose funds return mid-window — a
  deposit, a profitable close — re-binds to the full snapshot with no
  user action, because the subtraction is recomputed from the live
  balance every cycle. Protection is a function of state, not a latch
  that a bad hour breaks.
- *The shortfall is an auditable state, not a silent one:* when
  `free < H` at any evaluation, write a `hold_underfunded` event
  (decision 9 log) with H, free, and the shortfall; when it clears,
  `hold_refunded`. These events are what decision 15's notification
  attaches to when the cause is a withdrawal (via §1.3 trigger 2) —
  and the notification must say the true thing: "the funds for
  <item> were withdrawn on <date>; the hold cannot restore them; the
  item is no longer covered," never implying the system failed to
  hold money it never had the power to keep.

Under Louis's asymmetry this is the only coherent posture: the hold's
job mid-window is to stop the *trader* from making the hole deeper
(clamp does that from the first post-withdrawal cycle), to preserve
the claim on any money that returns (re-bind does that), and to make
the loss loud (events + notification). Everything else would be
theater.

---

## 4. Re-coverage: what comes back when funds return (Question 4)

Because the waterfall is stateless, the **math is perfectly
reversible**: the next evaluation after a deposit restores statuses,
`state.blocked` clears (it is per-run state, rebuilt at
`expense_service.py:425-430`), the partial frontier moves back down
the list, and a savings target's `capital_gap` returns to 0. Nothing
in the computation is lossy. The losses live entirely in the state
layer the new design adds, and they are avoidable if the state model
keeps three things separate that decision 15's phrasing ("unchecked /
  toggled off") tempts us to merge:

1. **Arm (user config, provenance-tagged).** NEVER touched by a
   coverage flip. If a flip literally disarmed the item, re-coverage
   would not restore the hold — the user would silently lose
   protection on the next occurrence for having once been poor. That
   is the one genuinely lossy design available here, and it is the
   one to refuse. Louis's "toggled off in effect" is satisfied by the
   status, not the switch: the item *shows* uncovered and *behaves*
   uncovered (no engagement, no subtraction) while the arm stays on.
2. **Coverage status (computed, persisted for diffing).** Transitions
   both ways are events: `coverage_lost` and `coverage_restored`,
   each with cause. A restoration notification matters as much as the
   loss — a user who was told "rent is no longer covered" and is never
   told "rent is covered again" will act on stale fear (Louis's
   criterion: behavior matching expectation, in both directions).
3. **Engagement (per-occurrence).** Re-coverage before an occurrence's
   window opens restores full eligibility automatically. Re-coverage
   *inside* an engaged window re-binds per §3.3. Re-coverage after
   the window closed does nothing for that occurrence — it is settled
   history, and the audit log keeps it that way.

Two honest caveats. First, the daily goal snapshots persist only
goal-level totals (`goal_snapshot_service.py:263` returns
`income_after_tax` and `total_expenses`), so a loss-and-restoration
that begins and ends between snapshots leaves no trace in snapshot
history; the decision-9 hold-events log is the only faithful record,
which is another reason flips must be events there, not derivations
from snapshots. Second, a deposit that restores coverage may itself
arrive via the 24h sync clock; the *status* restoration is only as
prompt as the detection trigger that observes it (§1.3). The trader-
path clamp, by contrast, un-clamps the moment live balance returns —
protection recovers at trader speed even if the notification lags.

---

## 5. Decision 15b: the projection artifact, walked through the code

### 5.1 The trap, mechanically

Louis's scenario: rent ($2,500) is covered and armed. Rent's payment
posts (a `fiat_withdrawal` or the user's own withdrawal to pay from
the bank — decision 6). A recompute now runs. What flips, and why?

The payment reduces the balance by $2,500. Through the caller's input
construction, that single fact strikes the remaining items **three
times**:

1. **Balance pool:** `remaining_balance` starts $2,500 lower
   (Channel 1, §2). A savings target near its threshold flips partial
   and blocks the tail.
2. **Income pool:** projected income is *derived from the balance*
   (`projected_monthly = account_balance * monthly_rate`,
   `reports_generation_router.py:348`), so the income pool shrinks by
   `2500 × monthly_rate × (1 − tax)` — every period, permanently,
   until the balance recovers. The marginal expense at Frontier 2
   flips partial; everything below it flips uncovered.
3. **The paid item is still in the list.** The waterfall has no
   occurrence or settled concept; rent's row still consumes its full
   share of the (now smaller) income pool in the same run that already
   charged rent's payment against the balance. **The payment is
   counted twice against everyone else: once as money gone, once as
   a claim still standing.**

Strike 3 is the pure artifact — it vanishes the moment the paid
occurrence is marked settled (decision 11's confirm already creates
exactly that fact). Strike 2 is subtler and survives strike 3's fix:
the projection model says "income is what the current balance
generates," so paying ANY covered bill mechanically lowers every
later item's projected support, even though the remaining items were
covered on the basis of income arriving over *their* horizons and the
balance step-down was the system working as designed — money left
because a covered bill was paid with it, which is the feature's
purpose. Judging the survivors at the instant after a large covered
payment is judging them at the one moment the model's own arithmetic
is maximally stacked against them. Louis's (iii) is not a plea for
leniency; it is a correct observation about when the measurement is
valid.

Note the boundary of the trap: it is specific to the balance-derived
projection (report path). The snapshot path's realized-profit income
(`goal_snapshot_service.py:255-258`) does not shrink when the balance
drops — one more reason §0's canonical-evaluation rule matters:
detection must run on the report-path basis, where the trap lives,
with the trap disarmed, not on whichever basis happens to be handy.

### 5.2 The flip-detection rule

**No flip is genuine unless it survives the payment-adjusted
evaluation.** Concretely, on each detection trigger (§1.3), run the
canonical waterfall **twice** over identical inputs except as noted:

- **RAW run:** current balance, current projection, all items as
  configured. (This is what the report shows; it is never, by itself,
  an event source.)
- **ADJUSTED run:** (a) every outflow observed since the last
  evaluation that **matches a covered item's own expected payment**
  is added back to `account_balance` before inputs are built — the
  payment is treated as what it is, the item's own money leaving on
  schedule, not a shock to everyone else's basis; (b) the matched
  item's current occurrence is marked settled and removed from the
  run, so it stops consuming pool share for a payment already made;
  (c) projected income is then derived from the adjusted balance by
  the caller's own formula, keeping the two runs methodologically
  identical except for the attribution.

**Rule:** an item's status transition is a *coverage-loss event*
(notify, persist, audit) **iff it appears in the ADJUSTED run** —
i.e., the item is uncovered (or materially less covered) even after
every matched covered payment is backed out. A transition that
appears only in the RAW run is a projection artifact: no event, no
notification, no state change; it is logged at debug level for
diagnosability and nowhere else. Symmetrically, `coverage_restored`
is judged on the adjusted run too, so an item cannot "recover" merely
because a payment artifact rolled off.

**Attribution (what counts as "matched"):** an outflow row
(`account_transfers`, types per `transaction_api.py:24`) matches an
item's expected payment iff amount is within the decision-11b drift
tolerance of the item's expected amount AND it posted inside the
item's window (12-R bounds, tail included) AND the pairing is unique
(the auto-release band's condition 4 discipline — an ambiguous
outflow matches nothing, and therefore adjusts nothing; it flows into
both runs identically and any flip it causes is genuine). This reuses
the settled matcher wholesale; 15b adds no second matching logic.

**Basis separation (Louis's (ii)):** the adjusted run is also where
the two coverage bases are kept distinct, as he required:

- **Stock-basis items** (savings targets — covered by capital reserved
  today) are legitimately judged against today's balance; a genuine
  balance loss *is* a coverage loss for them, and the adjusted run
  still shows it (adding back a matched expense payment does not
  resurrect capital that an *unmatched* withdrawal took).
- **Flow-basis items** (expenses — covered by projected income over
  their horizon) are judged against the projection built from the
  adjusted balance. An expense whose only "loss" is that another
  covered bill was paid out of the balance has, on its own basis,
  lost nothing: the income stream it was covered by is the stream the
  adjusted projection describes.

**Timing (Louis's (iii)):** the two runs execute in the same
evaluation pass, atomically, off the same observed state — there is
never a persisted intermediate in which the payment has landed but
its attribution has not. Additionally, a flip whose adjusted-run
margin is thin (the item flips by less than the largest single
matched payment in the same evaluation) is held as *suspect* and
re-judged at the next trigger before notifying — one cycle of
hysteresis, applied only at the artifact's own scale, so a genuine
large loss is never delayed by it. And per §4, when in doubt the
notification that does go out names its cause from the ledger
("withdrawal of $X on <date>"), so the user can see the same evidence
the system acted on.

### 5.3 What this rule does to Louis's three requirements

(i) A drawdown matched to a covered item's own payment cannot produce
a coverage-loss event for the remaining items — by construction of
the adjusted run. (ii) Each item is judged on its coverage basis —
stock items on capital, flow items on the adjusted projection — in
one rule, not two code paths. (iii) There is no "immediately after"
judgment to fear: the first evaluation that can see the payment
already sees it attributed, and thin-margin flips get one extra
cycle. The emergency withdrawal — unmatched by construction — passes
through both runs untouched and flips exactly what the waterfall says
it flips, loudly, per decision 15. The trap is disarmed without
blunting the real alarm.

---

## 6. Summary of my positions for the synthesis

1. **Detection:** persisted per-item coverage state, diffed on three
   triggers — trader-path clamp (arithmetic, immediate), transfer-sync
   insertion hook (notification-grade, ≤24h, names the cause), daily
   snapshot backstop (catches non-outflow causes). One canonical
   evaluation basis (report-path inputs); never diff across bases.
2. **Flip mechanics:** strict list order; two frontiers (savings gate
   cascade at `expense_service.py:610`, single-partial income frontier
   at `:652-667`); the user's sort order IS the triage — recommend
   against a per-event picker (Louis's call).
3. **Mid-window rule:** snapshot frozen; effective subtraction
   `min(H, free)` with `free` clamped at 0; the `_shared.py:506-510`
   raw-balance fallback closed for the holds path;
   `hold_underfunded`/`hold_refunded` audit events; automatic re-bind
   if funds return inside the window; the hold never releases early
   and never pretends it can un-withdraw.
4. **Re-coverage:** math fully reversible; arm never auto-disarms
   (status flips, switch doesn't); restoration is a notified event,
   symmetric with loss.
5. **15b rule:** genuine flip = flip in the payment-adjusted run.
   Raw-run-only flips are artifacts — no event, no notification, no
   state change. Attribution reuses the settled matcher; ambiguous
   outflows adjust nothing.
