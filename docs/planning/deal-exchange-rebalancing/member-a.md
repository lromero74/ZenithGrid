# Member A — Current-State Archaeology: Percent Rebalancing Today

Committee: ZenithGrid deal-exchange rebalancing redesign (Louis, 2026-12-19)
Scope: DESIGN ONLY. Read-only survey of the worktree at `origin/main @ 725dd39e8`.
No code was changed, nothing was committed or deployed, and production was not contacted.
Every claim below carries file:line evidence from that tree unless marked UNVERIFIED.

---

## 0. First, a naming trap: there are TWO different "rebalancers"

The word "rebalance" names two unrelated systems, and only the first is Louis's subject:

1. **Bot Budget Rebalancer** (bot-group system) — sliders assign each bot a target
   percentage of a quote-currency group; an optional "Adaptive allocation" pass moves
   budget percentage between bots in the group. Router:
   `backend/app/bot_routers/bot_rebalancer_router.py`; engine:
   `backend/app/services/rebalance/adaptive_budgets.py`; UI:
   `frontend/src/components/account/BotBudgetRebalancer.tsx`.
2. **Portfolio Rebalance Monitor** (account-currency system) — per-account targets for
   USD/BTC/ETH/USDC/USDT (`backend/app/models/trading.py:82-97`), drift detection
   (`backend/app/services/rebalance/rebalance_planning.py:65-84`,
   `needs_rebalance`), and actual exchange trades planned/executed to restore the
   currency mix (`backend/app/services/rebalance/rebalance_monitor.py:133-147,181-186`;
   status math in `rebalance_basis.py:222-256` and `rebalance_service.py:41-111`).
   This system trades real currency between buckets. It never touches bot-group
   percentages and is out of scope for the redesign except as a gate input (see §4.3).

Louis's model is about system 1. The rest of this memo is about system 1, with system 2
flagged where the two interact.

---

## 1. How it works today (end to end)

### 1.1 The configured state is a percentage, full stop

- The user drags sliders in the UI. The slider value is the bot's **target percentage**
  (`BotBudgetRebalancer.tsx:39-45` — `BotSlotState.target_pct`; `:85-93` — slots are
  built from `bot_rebalancer_target_pct`).
- Saving calls `PUT /api/bots/rebalancer`. The router validates that the sum of enabled
  targets does not exceed the group's `max_total_pct` (1–300)
  (`bot_rebalancer_router.py:149-165`), upserts the `BotRebalancerGroup` row
  (`:167-209`), and for every enabled bot writes **both** the target and the live
  budget: `bot.bot_rebalancer_target_pct = slot.target_pct` and, write-through,
  `bot.budget_percentage = slot.target_pct` (`:228-235`).
- So with Adaptive off, target % and live % are the same number by construction. The
  design doc states this plainly: "Saving writes the target straight into the bot's
  live `budget_percentage`" (`docs/ADAPTIVE_REBALANCER.md`, intro).

### 1.2 What a percentage means in money

- A bot's total budget is `aggregate × budget_percentage / 100`, explicitly "the TOTAL
  budget for the bot, not divided by max_concurrent_deals"
  (`backend/app/models/trading.py:315-319`, `Bot.get_reserved_balance`).
- The aggregate is `calculate_market_budget(quote_currency)` = free balance in that
  quote currency + current value of open positions in that currency's pairs, strictly
  account-scoped (it raises if `account_id` is None)
  (`backend/app/coinbase_api/account_balance_api.py:646-683,695-702`; interface contract
  at `backend/app/exchange_clients/base.py:153-173`).
- The adaptive pass fetches exactly this aggregate once per group pass and fails the
  pass if it is unknown/zero (`adaptive_budgets.py:242-245`).

### 1.3 The Adaptive pass — the only automatic mover, and it moves percentage points

Triggering (two paths, one 300-second per-(account, currency) throttle,
`adaptive_budgets.py:43-44,147-158`):

- every monitor-loop iteration scans all due adaptive-enabled groups
  (`backend/app/monitor/multi_bot_monitor.py:580-597` →
  `run_due_adaptive_passes`, `adaptive_budgets.py:389-440`), and
- each member bot's own cycle offers a pass (`backend/app/monitor/bot_runner.py:402-406`
  → `maybe_run_adaptive_pass`, `adaptive_budgets.py:166-196`; grid bots, inactive bots
  and non-participants are skipped).

Preconditions: group exists, `enabled`, and `adaptive_enabled` is on
(`adaptive_budgets.py:211-215`); participants are active, rebalancer-enabled, non-grid
bots with target > 0 whose quote currency matches the group (`:225-238`).

Per-bot snapshot (`AdaptiveBotState`, `adaptive_budgets.py:60-73`), built at
`:257-307`:

- `target_pct` — from `bot_rebalancer_target_pct` (`:271`).
- `open_deals` — count of active positions (`:262,302`).
- `effective_max` — capacity **judged at the target budget**: if the soft ceiling is
  enabled, `soft_ceiling_max(aggregate × target/100, required_per_deal, user_max)`,
  else the configured `user_max`; then lowered by any stored dynamic-ceiling cap
  (`:280-291`). Judging at target is deliberate: at the live (loan-inflated) budget the
  loan would be handed back every other pass (`:281-283`).
- `required_per_deal_pct` — one deal's cost as % of aggregate:
  `largest_quote_minimum(...) × get_total_multiplier(config)`, converted at `:279,304`.
- `utilization` — deployed fraction, reported against the live budget and converted to
  the target basis at `:292-298`. Unknown utilization ⇒ may borrow, never lends
  (`:71-73`).

The pure engine, `compute_adaptive_allocations` (`adaptive_budgets.py:86-144`):

- **Borrower** = `open_deals >= effective_max` (`:109`).
- **Lender** = `open_deals < effective_max` **and** utilization known (`:110-113`).
  Note: "idle" is not "most spare deals" — it is any below-capacity bot with known
  utilization. There is no ranking, no richest-lender-first selection.
- Lender floor: `min(target_pct, required_per_deal_pct × reserve_deals)` (`:117`).
- Lender spare (in **percentage points**): `target_pct × (1 − utilization) − floor`
  (`:118-121`).
- Borrower need (in percentage points): `required_per_deal_pct × ask_deals` (`:122`).
- The moved total is `give = min(total_need, total_spare)` (`:128`); borrowers are
  topped up **pro-rata by need** (`:129-130`) and lenders are drawn down **pro-rata by
  spare** (`:131-133`) — all borrowers and all lenders participate simultaneously,
  fractionally. Adjustments < 0.05pp snap back to target (`:135-139`; constants
  `:39-48`). Group total is conserved by construction (`:141-143`).
- Nothing is remembered between passes: "every pass recomputes from targets, so a
  borrower holds at most its ask above target" (`docs/ADAPTIVE_REBALANCER.md`,
  "How much moves"; engine docstring `adaptive_budgets.py:3-5`).

Persistence: the pass writes only `Bot.budget_percentage = round(effective, 2)` for
bots that moved > 0.05pp, then commits (`adaptive_budgets.py:371-386`). **No deal-count
field is written anywhere. `max_concurrent_deals` is never modified by any rebalance
code** (see §3).

### 1.4 Dynamic max — a second, independent percentage scaler layered in front

Before the lender/borrower move, the same pass optionally scales **all** targets
pro-rata to fit a stress-derived group cap:

- `effective_max = floor + (ceiling − floor) × (1 − stress)`, stress = mean
  safety-order depth over the group's planned open deals
  (`dynamic_max.py:1-22,120-145`).
- Tightening is immediate; loosening needs 3 consecutive calm passes (stress ≤ 0.2)
  **and** idle cash > 1.0 currency unit (`dynamic_max.py:32-45,170-224`).
- Suggest-only by default: status is computed, stamped on the group row
  (`dm_*` columns) and surfaced, but scale stays 1.0 unless enforcement is flipped
  (`adaptive_budgets.py:337-370`; model fields `trading.py:423-438`).
- Targets in the DB are never rewritten by this either (`dynamic_max.py:18-22`).

### 1.5 Soft-block redistribution — a third "effective %", computed on read

Separately, when soft-block is on, bots whose pairs are **all** soft-blocked get zero
weight and their target share redistributes pro-rata to survivors
(`soft_block_weights.py:24-50` in file-local lines — `apply_soft_block_redistribution`;
service wrapper `get_effective_rebalancer_weights` at `:63-112`). This one is
**read-only**: it mutates nothing, it only changes the `effective_pct` the GET route
returns (`bot_rebalancer_router.py:77-95`). It does not feed the adaptive pass.

### 1.6 Which stack runs it in production

- **The adaptive engine is Python-only.** It runs in the Python trader process
  (monitor loop + per-bot cycle, §1.3). A grep of `backend-rs/src` for "adaptive"
  finds only the GET/PUT route mirror's field handling
  (`backend-rs/src/routes/bots.rs:4199-4200,4361-4362,4443-4444,4498-4713`) and the
  soft-block weight mirror (`bots.rs:4274-4337`, explicitly "Mirrors
  `get_effective_rebalancer_weights`"). There is **no Rust counterpart** of
  `compute_adaptive_allocations`, `dynamic_max`, or the pass runner.
- **Routes are split.** `parity/route_ledger.json` (the file the nginx route map is
  generated from, `deployment/nginx-zenithgrid-lightsail.conf:16-23`):
  `GET /api/bots/rebalancer` → `rust: true, pinned: false` (Rust may serve it);
  `PUT /api/bots/rebalancer` → `rust: false, pinned: true` (Python serves it).
  The documented pin reason is real: Rust's `save_rebalancer` lacks the
  `require_permission(BOTS_WRITE)` check the Python route has
  (`docs/RUST_ROUTE_CLASSIFICATION.md:107`; Python check at
  `bot_rebalancer_router.py:130`).
- Caveat: the in-repo nginx config is the Lightsail file (header
  `nginx-zenithgrid-lightsail.conf:1-9`); per `AGENTS.md` the production host is
  fedora.local with nginx routing mapped APIs to Rust web (:8200) with Python (:8100)
  fallback. Which binary actually answered any given production GET is therefore
  **UNVERIFIED** from this tree — but it does not matter for the redesign: both GET
  implementations read the same DB fields and the same soft-block weights, and all
  *movement* (PUT write-through + adaptive pass) is Python.

---

## 2. Storage & sizing facts

### 2.1 Where the numbers live

| Fact | Storage | Evidence |
|---|---|---|
| Live budget % | `Bot.budget_percentage` (Float, default 0.0) | `models/trading.py:207` |
| Slider target % | `Bot.bot_rebalancer_target_pct` (Float, default 0.0) | `models/trading.py:211` |
| Group membership flag | `Bot.bot_rebalancer_enabled` (Bool, default False) | `models/trading.py:210` |
| Last computed soft-ceiling max | `Bot.soft_ceiling_effective_max` (Int, nullable) | `models/trading.py:213` |
| Dynamic-ceiling trailing cap | `Bot.soft_ceiling_dynamic_max` + `dynamic_ceiling_recomputed_at` | `models/trading.py:215-218` |
| **Max deals** | **Not a column.** Inside the JSON `Bot.strategy_config`: `max_concurrent_deals`, legacy fallback `max_concurrent_positions`, default 1 | `trading_engine/soft_ceiling_config.py:26-37` |
| Group settings | `BotRebalancerGroup`, unique on (account_id, base_currency): `max_total_pct` (100.0), `overweight_tolerance_pct` (5.0), `enabled` (True), `adaptive_enabled` (False), `adaptive_intensity` ("medium"), `max_floor_pct` (None), `dynamic_max_enabled` (False), `dynamic_max_suggest_only` (True), `dm_*` status columns | `models/trading.py:394-439` |
| Portfolio (system 2) targets | `Account.rebalance_target_{usd,btc,eth,usdc,usdt}_pct`, drift thresholds, check interval | `models/trading.py:82-97` |

There is **no ledger, loan record, or deal-slot field anywhere**: no table or column
records that bot A lent anything to bot B. The only trace of a loan is that
`budget_percentage ≠ bot_rebalancer_target_pct`, plus an info log line
(`adaptive_budgets.py:381-385`).

### 2.2 How a per-deal slice is derived (base order + safety-order ladder)

Chain, per bot:

1. Total budget = `calculate_market_budget(quote)` × `budget_percentage` / 100
   (`trading.py:315-319`).
2. Per-position budget: in the batch path, `min_per_position = reserved_balance /
   max_concurrent_deals(effective)` (`monitor/batch_analyzer.py:71-90`); when
   `split_budget_across_pairs` is on, `per_position_budget = total_bot_budget /
   max_concurrent_deals` (`batch_analyzer.py:366-386`). Note step 2 divides by the
   **effective** (soft-ceiling) max when the soft ceiling is on, else the raw config
   max (`batch_analyzer.py:40,72-80`).
3. Base order from the per-position budget: `calculate_base_order_size(config,
   balance)` — percentage mode: `balance × base_order_percentage/100`, or, with
   auto-calculate, `balance / get_total_multiplier(config)` so base + all safety
   orders exactly fill the per-position budget
   (`strategies/safety_order_calculator.py:112-158`).
4. Safety-order ladder: `calculate_safety_order_size` = base × SO% (percentage mode)
   or the fixed/auto-calc base, each rung × `volume_scale^(n−1)`
   (`safety_order_calculator.py:161-175`+; multiplier series at `:56-91`).
   Worked example in `docs/AUTO_CALCULATE_BUDGET_LOGIC.md`.

**The rebalancer's own per-deal price is a different, cruder quantity** than the
sizing chain above: `required_per_deal = largest_quote_minimum ×
get_total_multiplier(config)` (`adaptive_budgets.py:274-279`) — i.e. the *minimum*
viable full DCA cycle (every rung at the exchange minimum), not the bot's actual
configured base-order size. Two bots with identical minimums but very different
configured order sizes are priced identically by the adaptive engine. This matters
for Louis's STEER (§5).

### 2.3 Soft ceiling — the bridge between money and deal count

`soft_ceiling_max(total_budget, required_per_deal, user_max) =
max(1, min(floor(budget / per_deal), user_max))`
(`trading_engine/soft_ceiling_config.py:68-73`). The live choke point is
`calculate_soft_ceiling` (`trading_engine/signal_processor/_shared.py:514-557`): it
derives the budget from the **live** `budget_percentage` via `get_reserved_balance`,
then clamps to `user_max`, then applies dynamic-ceiling decay. The clamp is the
single most important sizing fact for this redesign — see §3.2.

---

## 3. Enforcement points

### 3.1 Max-deals at deal-open time (three independent checks, all count-based)

1. Batch analyzer: `open_count >= max_concurrent_deals` ⇒ only pairs with open
   positions are analyzed; new entries are never considered
   (`monitor/batch_analyzer.py:130-155`). The max used is the soft-ceiling effective
   max when enabled, else raw config (`:40,72-80`).
2. Sequential runner: same raw-config check, `open_count >= max_concurrent_deals`
   ⇒ pairs without positions are dropped (`monitor/bot_runner.py:532-548`).
3. Bull-flag path: `len(open_positions) >= max_concurrent` ⇒ scan skipped
   (`monitor/bull_flag_processor.py:309-311`; also `:177-194`).

Plus two budget gates that can block a new deal even below the count cap:
`has_budget_for_new` requires both allocation room and actual balance ≥
`min_per_position` (`batch_analyzer.py:86-90`), and the overweight gates below.

### 3.2 The consequence nobody states in the doc

Because `soft_ceiling_max` **clamps to `user_max`** (`soft_ceiling_config.py:73`) and
the non-soft-ceiling paths check the **raw config max** (`bot_runner.py:532`), **no
amount of lent budget can ever let a bot open deal number `user_max + 1`.** An
adaptive loan to a "full" borrower therefore cannot create the extra deal the design
doc says it asks for ("one more soft-ceiling-sized deal above its target",
`docs/ADAPTIVE_REBALANCER.md`). What the loan actually buys the borrower today is:
(a) more deployable capital per existing deal slot (larger per-position budget via
§2.2 step 2 when the effective max is budget-bound below `user_max`), and
(b) overweight headroom (§3.3). When the borrower is at `user_max` with the soft
ceiling off, the loan buys nothing at deal-open time at all. This is an inference
from the three enforcement sites above, not a statement found in any doc — flagged
here as the committee's problem to confirm, not as a doc claim.

### 3.3 Overweight gates (where the live % bites)

- Bot-level gate: deployed actual % = `utilization × budget_percentage/100`
  (`rebalancer_gates.py:163-174`, file-local lines) is compared against the **live**
  budget + group `overweight_tolerance_pct` (default 5.0); exceeding it marks the bot
  overweight and restricts it to pairs with open positions
  (`monitor/scannable_pairs.py:407-457`). Comparing against live (not target) is
  deliberate — an adaptive bump raises what the bot may deploy
  (`scannable_pairs.py:424-435`; same rationale in
  `docs/ADAPTIVE_REBALANCER.md`, "Coherence with the overweight gate").
- Quote-level gate (system 2 feeding system 1): if the account's currency allocation
  is overweight vs its portfolio target + over-limit, all bots in that quote are
  gated (`rebalance_monitor.py:90-109`, `quote_is_overweight`;
  applied at `scannable_pairs.py:363-405` and `bull_flag_processor.py:323-332`).
- Gate state is in-memory only, resets on restart, with a 6-hour stale-release
  (`rebalancer_gates.py:21-35,52-88`).

### 3.4 What "lend strength" (Light / Medium / Heavy) actually moves

Stored per group as `adaptive_intensity` (`trading.py:418-422`; validated on save,
`bot_rebalancer_router.py:186-193`; UI hints at `BotBudgetRebalancer.tsx:24-28,759-775`).
It moves **percentage points only**, by changing two integers in the engine
(`adaptive_budgets.py:50-55`):

| Level | Borrower ask (`ADAPTIVE_ASK_DEALS`) | Lender reserve (`ADAPTIVE_RESERVE_DEALS`) |
|---|---|---|
| Light | 1 deal's worth of % | 2 deals' worth of % |
| Medium | 1 deal's worth of % | 1 deal's worth of % |
| Heavy | 2 deals' worth of % | 1 deal's worth of % |

"Deal's worth" = that bot's own `required_per_deal_pct` (§2.2). Unknown values fail
closed to Medium (`adaptive_budgets.py:80-83`). It does **not** move deal counts,
does not change any bot's max, does not execute trades, and does not transfer cash —
the only write is the recomputed `budget_percentage` (§1.3). The doc's own wording
agrees: lenders "give down to a floor", borrowers "ask for one more deal" — both
denominated in budget share (`docs/ADAPTIVE_REBALANCER.md`, "Lend strength").

---

## 4. The UI's "effective percentage" — there are three, and none is deal-derived

`BotBudgetRebalancer.tsx` displays, per bot:

1. **Live %** — literally `bot.budget_percentage` as returned by the GET. Shown as the
   headline number when it differs from target by ≥ 0.05pp, with a white tick on the
   slider track, a `tgt x` caption, and a `+x.x` / `−x.x` pill whose delta is
   `budget_percentage − target_pct` (`:71-82,875-888,932-999`). Tooltips call it
   "Adaptive boost: idle bots lent this bot extra budget" / "Adaptive lent: this bot
   gave unused budget to a full bot" (`:940-947`). This is the closest thing to
   Louis's "effective %" — but it is computed **by the percentage engine** (§1.3),
   i.e. it is the *output of targeting percentages*, not a derivation from any deal
   exchange. No deal counts, lender identity, or exchange history are shown or stored.
2. **Soft-block effective %** — `bot.effective_pct` from the GET
   (`bot_rebalancer_router.py:92-94`), shown as a muted `runs x.x` caption only when
   it differs from target (`BotBudgetRebalancer.tsx:877-885,962-969`). Computed from
   soft-block redistribution of **targets** (§1.5) — again percentage-first, and
   unrelated to the live % sitting next to it. Two different "effective" numbers can
   be on screen for the same bot at once, computed by two different mechanisms from
   two different bases.
3. **Group effective max %** — dynamic-max status (`effective_max_pct`, stress,
   calm streak) returned per group (`bot_rebalancer_router.py:97-121`) and kept in UI
   state (`BotBudgetRebalancer.tsx:61-68`): a cap on the group total, not a per-bot
   effective share.

The header badge is `Adaptive • live` when any bot's live ≠ target
(`BotBudgetRebalancer.tsx:523-525,568-581`).

---

## 5. Divergence table — Louis's model vs current behavior

| # | Louis's model (spec) | Current behavior | Evidence |
|---|---|---|---|
| 1 | Exchange unit is the **deal slot**, like carbon credits | Exchange unit is the **percentage point**. Deals appear only as a *pricing unit* to size a % move | `adaptive_budgets.py:7-16,118-133` |
| 2 | Borrower = bot at its configured max (e.g. 50/50) | Borrower = `open_deals >= effective_max`, where effective_max is a **budget-derived** soft-ceiling number at target budget (can be < configured max), or the config max if soft ceiling off | `adaptive_budgets.py:109,284-291` |
| 3 | The bot with the **most deals available** gives up one deal | **All** below-capacity lenders give simultaneously, pro-rata by spare %; no ranking, no single richest lender, no one-deal-at-a-time step | `adaptive_budgets.py:110-113,128-133` |
| 4 | Repeat exchange until no more exchanges possible | One fractional pass every ≥ 300 s recomputes the whole allocation at once; loans never stack and never iterate slot-by-slot | `adaptive_budgets.py:43-44,86-144` |
| 5 | Borrower **inherits extra percentage by virtue of the extra deal**; % is derived | % is moved **directly** and is the primary quantity; the extra deal is the *justification*, never an accounted object | `adaptive_budgets.py:122-133,371-377` |
| 6 | Lender loses percentage **by virtue of giving up a deal** (its slot count drops) | Lender's % drops toward a reserve floor; its **max-deals and slot count never change** — it loses money-share, not a slot | `adaptive_budgets.py:117-121`; §2.1 (no slot field exists) |
| 7 | Borrower can actually run **above its configured max** (50/50 → 51) | **Impossible today**: soft ceiling clamps to `user_max`; raw paths check the config max directly. The loan cannot create deal #max+1 | `soft_ceiling_config.py:68-73`; `bot_runner.py:532-534`; `batch_analyzer.py:148` |
| 8 | Mean reversion: borrowed deals are **given back one at a time** as deals close / aren't found, trending to configured settings | Reversion is **memoryless and total**: every pass recomputes from targets; when contention ends the *entire* loan vanishes in one pass (sub-0.05pp snap aside). No gradual one-at-a-time return, no per-loan state to return | `adaptive_budgets.py:3-5,135-139`; doc "Reversibility" |
| 9 | STEER: with unequal allocations the borrow must be **sized in % so the extra % is covered by the deals borrowed**; counts need not be 1:1 | Partial echo only: each borrower's *ask* is priced in its **own** per-deal % (`need = own required_per_deal_pct × ask`), but each lender's *give* is priced in the **lender's** spare %, and the two sides are reconciled only by pro-rata scaling of unmatched totals (`give = min(total_need, total_spare)`). There is no per-exchange conservation identity tying a specific lender's slots to a specific borrower's % — and per-deal % uses the exchange-minimum DCA cost, not the bot's actual deal size, so "covered by the deals borrowed" is not checked anywhere | `adaptive_budgets.py:118-133,274-279` |
| 10 | Effective % in the UI is **computed from the deal exchange** and the exchange is **legible** | UI live % is the engine's % output; the soft-block `runs %` is a second, unrelated effective %. No lender/borrower pairing, slot counts, or exchange events are stored or displayed — only a ± pill and a tooltip | §4; `BotBudgetRebalancer.tsx:940-947` |
| 11 | Configured max is the anchor a bot returns to | Configured max is only an input to capacity math; the anchor the system actually returns to is the **target %**. Max itself is invisible to the rebalancer's state (it lives in strategy JSON) | `soft_ceiling_config.py:26-37`; `adaptive_budgets.py:280` |
| 12 | (Implicit) an exchange is an event with a before/after | No event, no history, no audit row. A loan exists only as a transient inequality between two Float columns + one log line | §2.1; `adaptive_budgets.py:381-385` |

### Where Louis's description is already accurate about today

- A borrower really must be **full** and a lender really must have **spare capacity**
  before anything moves; no contention ⇒ no-op (`adaptive_budgets.py:109-115`).
- Group totals really are **conserved** and can never exceed `max_total_pct` by
  construction (`adaptive_budgets.py:141-143`) — the conservation *instinct* in
  Louis's STEER already exists, just denominated in % rather than in slots.
- Reversion toward configured settings really is automatic and structural
  (row 8) — Louis's direction is right; only the granularity (one-at-a-time,
  stateful) is missing.

---

## 6. What already resembles deal exchange and could be reused

1. **`required_per_deal_pct` — a working "price of one deal" per bot.**
   `largest_quote_minimum × get_total_multiplier`, shared with the soft ceiling so
   there is one formula for what a deal costs (`adaptive_budgets.py:273-279,304`;
   `soft_ceiling_config.py:40-65`). This is exactly the conversion rate a slot
   exchange needs to turn "1 slot from A" into "% gained by B" under Louis's STEER —
   with the §2.2 caveat that it prices the *minimum* deal, not the bot's configured
   deal size.
2. **Capacity judged at target, not live** (`adaptive_budgets.py:281-291`) — the
   anti-flap insight (a loan must not justify its own recall) transfers directly to
   slot accounting: borrowed slots must not count when deciding whether the borrower
   is still "at max".
3. **The borrower/lender eligibility skeleton** — full vs below-capacity, fail-closed
   on unknown pricing/utilization, grid exclusion, account scoping, 300 s throttle,
   best-effort never-break-the-cycle wrapper (`adaptive_budgets.py:166-245,389-440`).
   A slot engine can sit in the same pass shell.
4. **Dynamic max (`dynamic_max.py`)** — not a slot mechanism, but it is the existing
   precedent for (a) scaling a group quantity pro-rata while conserving the total,
   (b) tighten-fast / loosen-slow hysteresis with a calm streak and an idle-cash
   gate — a ready-made template for Louis's *gradual* mean reversion, which today
   exists nowhere — and (c) suggest-only rollout with persisted status surfaced in
   the GET (`trading.py:430-438`; `bot_rebalancer_router.py:97-121`).
5. **Dynamic ceiling decay** (`trading_engine/dynamic_ceiling.py:100-119`,
   `apply_stored_dynamic_cap`): a per-bot, persisted, clamped cap that only ever
   lowers effective max — proof the codebase already tolerates an *effective* max
   that differs from the *configured* max, with the configured value preserved.
   A borrowed-slot count would be a second, additive instance of the same pattern.
6. **Soft-block redistribution** (`soft_block_weights.py`) — a pure
   targets→effective mapping, recomputed on read, targets never mutated. It is the
   existing template for deriving a displayed effective % from a state change
   without persisting it — the shape Louis wants for "effective % computed FROM the
   exchange", if the exchange state itself is persisted elsewhere.
7. **UI vocabulary already in place**: live-vs-target tick, ± pill, `tgt` caption,
   `Adaptive • live` badge (`BotBudgetRebalancer.tsx:875-999`). A slot exchange can
   be made legible with the same furniture (e.g. pill driven by slots, % derived),
   rather than inventing a new visual language.

---

## 7. UNVERIFIED / open items for the committee

- **UNVERIFIED**: which binary (Rust :8200 vs Python :8100) serves production
  `GET /api/bots/rebalancer` requests on fedora — the repo's route ledger says Rust
  is eligible; no production host was contacted, per the brief.
- **UNVERIFIED (inference, §3.2)**: that an adaptive loan can never produce deal
  #`user_max`+1 follows from reading the three enforcement sites; no test in the
  surveyed files asserts it directly, and no runtime experiment was run.
- The stream/shadow evaluator also consults rebalancer overweight state
  (`market_stream/shadow_evaluator.py:82`) — noted, not archaeologized; it is a
  read-only consumer of the same in-memory flags.
- `rebalance_planning.py` / `rebalance_monitor.py` / `rebalance_basis.py` /
  `rebalance_service.py` belong to system 2 (portfolio currency rebalancing);
  they were read to establish the boundary in §0 and the gate interaction in §3.3,
  not exhaustively catalogued.

---

## Addendum — does rebalancing mutate configured allocation?

Follow-up investigation for Louis's ruling (2026-12-19): configured percent
allocation is user-owned and must be read-only to rebalancing. Same tree
(`origin/main @ 725dd39e8`), read-only, no code changed.

### Verdict: (c) mixed — the slider config is safe, but the field the adaptive pass writes IS a user-configured field. That is a DEFECT under Louis's ruling.

There are two distinct percent fields, and the answer differs per field:

| Field | Who configures it | Does rebalancing write it? |
|---|---|---|
| `Bot.bot_rebalancer_target_pct` | The user, via the rebalancer sliders | **No** — never written by any rebalance pass |
| `Bot.budget_percentage` | The user, via the bot create/edit form — AND the rebalancer | **Yes** — overwritten by the rebalancer save (write-through) and by every adaptive pass |

### 1. The slider's configured field is NOT mutated by rebalancing

- The field behind the UI sliders is `Bot.bot_rebalancer_target_pct`
  (`backend/app/models/trading.py:211`, comment: "Slider value set by
  rebalancer").
- Its only writers in the backend are user-initiated: the rebalancer save
  itself (`backend/app/bot_routers/bot_rebalancer_router.py:232`), a reset to
  0.0 when a bot edit changes its quote currency
  (`backend/app/bot_routers/bot_crud_router.py:648`), and bot clone/link
  copies (`bot_crud_router.py:870`; `services/bots/bot_link_service.py:195`).
- A repo-wide grep for assignments to `bot_rebalancer_target_pct` finds **no
  writer in any rebalance service** — `adaptive_budgets.py`,
  `rebalance_service.py`, `rebalance_planning.py`, `rebalance_monitor.py`,
  `dynamic_max.py`, and `soft_block_weights.py` never touch it. The adaptive
  engine reads it as its anchor input only
  (`adaptive_budgets.py:271` — `target_pct = float(bot.bot_rebalancer_target_pct)`).
- On this field, Louis's rule already holds: no defect.

### 2. DEFECT: the adaptive pass persists its results into `Bot.budget_percentage`, which is ALSO a user-configured field

- `budget_percentage` is not a dedicated runtime column. It is the bot's
  primary budget setting, directly editable by the user in the bot form
  (`frontend/src/pages/bots/components/BotFormModal.tsx:475,486` — the form
  carries `formData.budget_percentage` and warns the user about its value)
  and written by the bot create/update routes from user input
  (`backend/app/bot_routers/bot_crud_router.py:196` create;
  `:626-627` update — `bot.budget_percentage = bot_update.budget_percentage`).
  Model: `backend/app/models/trading.py:207`.
- The rebalancer save deliberately overwrites that user field with the slider
  value (write-through): `bot.budget_percentage = slot.target_pct`
  (`bot_rebalancer_router.py:235`; the route's own docstring admits it at
  `:136`). The Rust route mirror does the same
  (`backend-rs/src/routes/bots.rs:4815` — sets both
  `bot_rebalancer_target_pct` and `budget_percentage` to the same value).
- The adaptive pass then overwrites it again with its computed result:
  `bot.budget_percentage = round(effective, 2)`, committed, for every bot
  that moved more than the 0.05pp epsilon
  (`backend/app/services/rebalance/adaptive_budgets.py:376-378`). The module
  docstring states this openly: the caller "persists the result into
  `Bot.budget_percentage` (the live field — the slider target lives in
  `bot_rebalancer_target_pct`)" (`adaptive_budgets.py:19-20`).
- Consequence: `budget_percentage` has two owners. For a rebalancer
  participant, a budget % the user types into the bot edit form is silently
  replaced by the next rebalancer save and by the next adaptive pass; and an
  adaptive result sits in the field the bot form presents as the user's own
  setting. There is no separate runtime-only column for the rebalanced %.
  **Under Louis's ruling this is the defect to fix in the redesign: the
  rebalancer's output must land in a field the user does not configure, and
  `budget_percentage` must stop being both config and runtime scratch.**

### 3. Max deals: no rebalance code writes the configured value — clean

- Configured max deals lives in the JSON `Bot.strategy_config`
  (`max_concurrent_deals`; §2.1 of the memo above).
- A grep for `strategy_config` assignments across
  `backend/app/services/rebalance/` and `bot_rebalancer_router.py` returns
  **zero writes**. The adaptive pass only reads it:
  `config = bot.strategy_config or {}` (`adaptive_budgets.py:270`) and
  `user_max = get_configured_max_concurrent_deals(config)` (`:280`).
- The only `strategy_config` rewrite on the bot update path is in the user's
  own bot edit route (quote-currency application,
  `bot_crud_router.py:640-642`) — user-initiated, not rebalancing.
- Dynamic max likewise writes only status columns on the group row
  (`dm_effective_max_pct`, `dm_stress`, `dm_calm_streak`, `dm_state`,
  `dm_computed_at` — `dynamic_max.py:307-311`), never the group's configured
  `max_total_pct`. Soft-block weights write nothing at all (§1.5).
- System 2 (portfolio) files contain no bot-config writes either; the only
  model-field assignments found there are a housekeeping timestamp,
  `account.dust_last_sweep_at` (`rebalance_monitor.py:859,910`).

### 4. Persistence lifetime and feedback: the written % survives restarts and IS re-read as an input

- `budget_percentage` is a persisted DB column, so an adaptive result
  survives trader restarts indefinitely — it stays in force until the next
  adaptive pass, the next rebalancer save, or a manual bot edit overwrites
  it. Nothing restores the user's value on restart.
- It is re-read as an input on the next pass. The pass snapshots
  `live_pct = float(bot.budget_percentage or 0.0)` into `live_by_id`
  (`adaptive_budgets.py:272,307`), and that derived value feeds three places:
  (a) the write-epsilon comparison that decides whether to write again
  (`:376`); (b) the dynamic-max reserved/idle-cash computation
  (`:348` — `reserved = sum(aggregate × live / 100)`); and (c) the
  utilization conversion to the target basis
  (`:292-298` — `target_util = (utilization/100) × live_pct / target_pct`).
- One mitigating fact: the allocations themselves are recomputed from
  `target_pct` every pass (§1.3), so the derived % does not compound into
  the next allocation — the feedback is into utilization, idle-cash, and
  write-suppression, not into the anchor. But outside the pass, the persisted
  live % is consumed as if it were the bot's budget by sizing
  (`Bot.get_reserved_balance`, `models/trading.py:315-319`) and by the
  overweight gates (§3.3), across restarts, with no marker distinguishing
  "user set this" from "the last adaptive pass set this" other than its
  inequality with `bot_rebalancer_target_pct`.

### Bottom line for the committee

- `bot_rebalancer_target_pct` (the rebalancer slider config): read-only to
  rebalancing today. No defect.
- `max_concurrent_deals` (configured max): read-only to all rebalance code.
  No defect.
- `budget_percentage`: **defect** — a dual-purpose field that the user
  configures in the bot form and that the rebalancer save and adaptive pass
  both overwrite and persist. The redesign should give the rebalancer a
  runtime-only effective-% field (or derive effective % on read, as
  soft-block weights already do) and leave both user-configured fields
  untouched.
