# Member B — Consumer Trace: Who Reads a Bot's Allocation %, and Who Breaks Under Deal Exchange

Committee: ZenithGrid deal-exchange rebalancing redesign (Louis, 2026-12-19)
Scope: DESIGN ONLY. Read-only survey of the worktree at `origin/main @ 725dd39e8`.
No code was changed, nothing was committed or deployed, production was not contacted.
Every claim carries file:line evidence from that tree unless marked UNVERIFIED.
Companion memo: `member-a.md` (current-state archaeology + the addendum proving
today's adaptive pass writes the user-edited `Bot.budget_percentage` column).

**Framing (Louis, Dec 19 ~11:21 PST, supersedes the original brief):** deal sizing
must NOT change because of the exchange. Base order and safety-order sizing are
driven by total account value; the exchange moves deal-COUNT allowances only;
effective % is primarily the derived number the rebalancing tick displays. So this
memo's default verdict for every consumer is **"stays on its current basis,
untouched by the exchange"** — and the real work is (1) verifying that today's
sizing really is account-value anchored, and (2) flagging ONLY the consumers that
genuinely BREAK if they never see an effective figure.

---

## 1. Verification: what actually feeds per-deal sizing today

Louis's premise is **substantially right, with one honest correction**: sizing is
anchored to account value, but it reaches the order through the bot's configured
% slice of that value — it is not computed from account value alone, and it is
not group-% driven anywhere.

The chain, per bot, per deal:

1. **Aggregate = account value in the bot's quote market.**
   `calculate_market_budget(quote)` = free balance in that quote currency +
   current value of open positions in that currency's pairs, account-scoped
   (`backend/app/coinbase_api/account_balance_api.py:646-702`; paper mirror with
   identical semantics at `backend/app/exchange_clients/paper_trading_client.py:840-895`).
   This value moves exactly when Louis says sizing should move: when deals close
   in profit or loss and when balances change. No bot %, group %, or deal count
   enters it.
2. **Bot budget = aggregate × `Bot.budget_percentage` / 100.**
   `Bot.get_reserved_balance` (`backend/app/models/trading.py:315-319`) — the
   single source of truth every sizing path funnels through. The % here is the
   bot's own configured slice of account value.
3. **Per-position budget.** Sequential path: reserved, divided by the
   soft-ceiling effective max only when `split_budget_across_pairs` is on, else
   the full reserved pool (`backend/app/trading_engine/signal_processor/_shared.py:357,360-375`).
   Batch path: same shape (`backend/app/monitor/batch_analyzer.py:71-90,366-386`).
4. **Base order** = a strategy-config percentage (or fixed amount) OF the
   per-position budget handed in, or that budget divided by the full DCA
   multiplier in auto-calculate mode (`backend/app/strategies/safety_order_calculator.py:112-158`).
   The calculator reads no % field itself; it sizes off the balance it is given.
5. **Safety-order ladder** = base × SO% × `volume_scale^(n-1)`
   (`safety_order_calculator.py:161-175`) — derived from the base order only.
6. **At deal open the resulting cap is snapshotted** onto the position
   (`Position.max_quote_allowed`, `backend/app/trading_engine/position_manager.py:376-401`),
   and in-flight SO sizing for an existing deal reads that snapshot, not any
   live % (`backend/app/strategies/indicator_order_sizing.py:92-105`;
   grace expansion in `_shared.py:~440-480`).

Two sizing modes bypass the bot % entirely, in Louis's direction:

- **Manual/fixed sizing** computes a deal's expected budget as
  `aggregate_value × base_order_value%` straight from account value, or as pure
  fixed amounts (`position_manager.py:41-110`).
- **Fixed base-order types** return the configured fixed amount regardless of
  any balance (`safety_order_calculator.py:145-158`).

**Where today's sizing IS percentage-driven in a way an exchange could distort —
the one real hazard:** step 2 reads `budget_percentage`, which today is the
*live* field the adaptive pass overwrites (member-a addendum). So **today, a
%-rebalance silently resizes every future deal** — the exact coupling Louis's
corrected model rejects. Under deal exchange that coupling disappears by
construction IF the redesign keeps its hands off the field: `budget_percentage`
becomes purely user-configured, no consumer changes its read, and sizing is
bit-identical to a world with no exchange. The distortion risk is therefore not
in any consumer — it is in two implementation traps, flagged in §3 (T1, T2):
re-pointing any sizing read at a new effective-% field, or letting a borrowed
slot leak into the step-3 divisor.

**Verdict on the premise:** no sizing consumer needs the effective figure, and
none should get it. Sizing stays on account value × configured % exactly as
today. The rest of this memo checks every other consumer against the same bar.

---

## 2. Consumer table

Verdicts: **Stays** = stays on current basis, verified, exchange-invisible.
**BREAKS** = produces a wrong result under deal exchange if it never sees an
effective figure (detail in §3). **Trap** = correct today, breaks only if a
naive implementation feeds it the effective figure (detail in §3).

| # | Consumer | Reads today (evidence) | Verdict | Reasoning |
|---|---|---|---|---|
| 1 | Bot budget SSOT — `Bot.get_reserved_balance` | Live `Bot.budget_percentage` × aggregate (`models/trading.py:315-319`) | **Stays** | Under exchange the field is never written by rebalancing, so this reads the configured % forever; sizing anchored to account value via the aggregate. This is the field the redesign must NOT re-point at effective %. |
| 2 | Sequential per-position budget — `_calculate_budget` | `get_reserved_balance` output; split divisor = soft-ceiling effective max or raw config max (`signal_processor/_shared.py:346-375`) | **Stays, with Trap T2** | The % input is consumer #1. The divisor is a deal-count input: if borrowed slots ever enter it, SPLIT-mode deal sizes shrink — see T2. |
| 3 | Base order size — `calculate_base_order_size` | The per-position balance handed in + strategy-config sizing fields; reads no allocation field (`strategies/safety_order_calculator.py:112-158`) | **Stays** | Pure function of the budget handed in and the bot's own sizing config; account-value anchored through #1–#2. |
| 4 | Safety-order ladder — `calculate_safety_order_size` | Base order size + config SO% / volume scale (`safety_order_calculator.py:161-175`) | **Stays** | Derived from the base order only; no % field read at all. |
| 5 | In-flight deal SO sizing | `Position.max_quote_allowed` snapshot taken at deal open (`position_manager.py:376-401`; `indicator_order_sizing.py:92-105`) | **Stays** | An open deal's ladder is frozen at open; an exchange mid-deal cannot resize it even in principle. |
| 6 | Manual / fixed expected position budget | `aggregate_value` × config % directly, or fixed amounts (`position_manager.py:41-110`) | **Stays** | The purest form of Louis's model already: account value in, no bot or group % anywhere. |
| 7 | Bidirectional per-deal sizing | `strategy_config`'s OWN `budget_percentage` key (default 10.0) × aggregate, split long/short, divided by effective max deals (`strategies/indicator_based.py:443-495`) | **Stays** | Naming trap: this is a strategy-config field, NOT `Bot.budget_percentage` and NOT the rebalancer target. The exchange has no relationship to it. (Divisor caveat = T2.) |
| 8 | Bull-flag entry sizing — `_resolve_entry_usd_amount` | `get_reserved_balance` (bot % of aggregate), or fixed_usd config mode (`monitor/bull_flag_processor.py:44-68`) | **Stays** | Same SSOT as #1; fixed mode ignores % entirely. |
| 9 | Market aggregate — `calculate_market_budget` (Coinbase) | Exchange balances + open-position values, account-scoped; no % input (`coinbase_api/account_balance_api.py:646-702`) | **Stays** | This IS the account-value anchor. % -agnostic by construction. |
| 10 | Market aggregate — paper mirror | Same semantics on paper balances/positions (`exchange_clients/paper_trading_client.py:840-895`) | **Stays** | Mirror of #9; parity requires it stay % -agnostic too. |
| 11 | Soft ceiling — `calculate_soft_ceiling` | Budget from `get_reserved_balance` (live %); `soft_ceiling_max(budget, required_per_deal, user_max)` clamps the result to the CONFIGURED max (`signal_processor/_shared.py:514-557`; `trading_engine/soft_ceiling_config.py:68-73`) | **BREAKS (B1)** | The budget input stays fine, but the clamp to `user_max` makes a borrowed slot unusable. The clamp — a deal-count consumer, not a % consumer — must read the effective max. See §3. |
| 12 | Deal-count admission — buy decision | `projected_open >= max_deals` where max_deals comes from #11 (or raw config); persists #11's result to `Bot.soft_ceiling_effective_max` (`signal_processor/buy_decision.py:296-301,477-495`; preflight `signal_processor/__init__.py:162-176`) | **BREAKS (B1)** | Same breakage as #11, at the actual admission gate. Fixed by the same remedy: max_deals must be the slot-adjusted effective max. |
| 13 | Deal-count checks — batch & sequential runners | Batch: soft-ceiling effective max else raw config (`monitor/batch_analyzer.py:40,71-90,130-155`); sequential: raw config max (`monitor/bot_runner.py:532-548`) | **BREAKS (B1)** | Three independent count gates exist; ALL must read the same effective max or the exchange works on one path and is silently refused on another. |
| 14 | Deal-count check — bull-flag path | Raw config max, `len(open_positions) >= max_concurrent` (`monitor/bull_flag_processor.py:309-311`) | **BREAKS (B1)** | Fourth count gate, same remedy. (Bull-flag bots are excluded from the adaptive pass today; whether they may join slot exchange at all is owner-call O2.) |
| 15 | Budget-availability gate — `has_budget_for_new` | `available >= min_per_position` AND real balance >= `min_per_position`, where `min_per_position = reserved / effective max` (`monitor/batch_analyzer.py:81-90`) | **Stays, with Trap T2** | Reserved is #1 (configured basis, correct). The divisor is the T2 trap: keep it on the pre-exchange max and this gate is unchanged. |
| 16 | Utilization — `compute_budget_utilization` | Deployed quote ÷ reserved from `get_reserved_balance` (`trading_engine/position_quote.py:25-80`) | **Stays** | A ratio against the configured budget. A borrower running an extra deal reads as >100%-ish utilization of its own budget — which is TRUE and is exactly what consumer #17 must be taught to allow. The ratio itself is not wrong. |
| 17 | Bot overweight gate — scanner path | Deployed account-share = utilization × live `budget_percentage` (`services/rebalance/rebalancer_gates.py:163-174`), compared against LIVE `budget_percentage` + group tolerance, falling back to target (`monitor/scannable_pairs.py:407-457`) | **BREAKS (B2)** | Today "live" is the adaptive-written field, so a %-bump raises the allowance in step. Under exchange nothing writes the field: the borrower's legitimate extra deal pushes its deployed share past configured % + tolerance and the gate marks it overweight, restricting it to open-position pairs. See §3. |
| 18 | Bot overweight gate — bull-flag path | Same actual-% formula (#17's helper), but compared against the TARGET % + tolerance (`monitor/bull_flag_processor.py:~355-380`) | **BREAKS (B2)** | Already inconsistent with #17 today (target vs live basis — pre-existing divergence, not caused by the redesign). Under exchange it breaks first and hardest, since its basis never moves at all. Same remedy as #17. |
| 19 | Shadow/stream evaluator gate | Read-only consumer of #17/#18's in-memory overweight flags (`market_stream/shadow_evaluator.py:82,209`) | **Stays** | Inherits whatever the gates decide; no % read of its own. Fixed automatically when B2 is fixed. |
| 20 | Quote-level overweight gate (portfolio system) | Account currency allocation vs `Account.rebalance_target_*_pct` + over-limit (`services/rebalance/rebalance_monitor.py:90-109`; applied `scannable_pairs.py:363-405`) | **Stays** | System 2 (member-a §0): account currency mix, not bot allocation. A borrowed slot does not change what the account holds; the gate's inputs are untouched by the exchange. |
| 21 | Bidirectional budget validation | `bot.budget_percentage` × USD and BTC aggregates → required reservations (`services/bot_validation_service.py:584-595`) | **Stays** | A config-time sanity check on the user's own configured %; the exchange is a runtime event and has no business in it. |
| 22 | Bot stats — utilization & insufficient-funds display | `get_reserved_balance`; `min_per_position = reserved / raw config max` (`services/bot_stats_service.py:241-260`; route `bot_routers/bot_crud_router.py:1059-1075`; Rust mirror `backend-rs/src/routes/bots.rs:728`) | **Stays** | Reporting only; nothing gates on it. Its per-position figure keeps the configured divisor, consistent with T2. (Display could optionally annotate borrowed slots — cosmetic, not required.) |
| 23 | Soft-block redistribution — GET `effective_pct` | Recomputed on read from TARGETS only; writes nothing (`services/rebalance/soft_block_weights.py:63-112`; `bot_rebalancer_router.py:77-95`) | **Stays** | Already the derived-on-read pattern Louis wants for display. It will coexist with the slot-derived effective % — which number the UI leads with is owner-call O1, display only, no math depends on it. |
| 24 | Rebalancer save — sum validation & write-through | Validates Σ targets ≤ group `max_total_pct`; writes target AND live `budget_percentage` (`bot_rebalancer_router.py:149-165,228-235`) | **Stays (as config)** | This is a USER action, not a downstream consumer: the user editing sliders is the one writer allowed to move configured %. The redesign removes the adaptive write-through's second owner (member-a addendum), not the user's. |
| 25 | Adaptive pass internals — snapshot, utilization conversion, dynamic-max idle cash | Live % read at `adaptive_budgets.py:272`; utilization converted live→target basis `:292-298`; dynamic-max reserved/idle from live % `:348` | **Stays / moot** | These consumers exist to serve the %-moving engine the exchange replaces. If any piece survives (e.g. dynamic max), it reads configured % under the new model and behaves as it does for non-participants today. Dynamic max's future is owner-call O3. |
| 26 | Bot-link sync | Copies `budget_percentage` between linked bots, but SKIPS it for rebalancer-managed bots, anchoring on target instead (`services/bots/bot_link_service.py:129,186,282-300,354,465`) | **Stays** | Config propagation between a user's own linked bots. Its existing skip logic already treats the field as rebalancer-owned runtime for participants; under exchange the field is pure config again and the skip becomes harmless dead caution. UNVERIFIED: whether the skip should be retired — cosmetic, not a breakage. |
| 27 | Rust engine mirrors | `buy_budget.rs` receives reserved as data and mirrors the split math; `soft_ceiling.rs:106-111` mirrors the aggregate-for-ceiling condition; routes mirror #22 (`backend-rs/src/engine/signal/buy_budget.rs:14-18,76-90`; `soft_ceiling.rs`; `routes/bots.rs:728`) | **Stays, parity-bound to B1** | Rust mirrors Python semantics; whatever B1's effective-max remedy is, it must land in both or the two stacks will admit different deal counts for the same bot. |
| 28 | UI displays of % | Rebalancer live-vs-target pill (member-a §4); bot form's `budget_percentage` field + warning (`frontend/src/pages/bots/components/BotFormModal.tsx:475,486`); config summary (`BotConfigSummary.tsx:79`) | **Stays** | Display/config surfaces. The rebalancer display is where the slot-derived effective % belongs (Louis's "number the tick displays"); the bot form keeps showing the configured field, which under the redesign finally means what it says. |

**Count: 28 consumers traced** (rows above; #11–#14 are one breakage across four
sites, #17–#18 one breakage across two sites).

---

## 3. Flagged: genuine breakage and implementation traps

### BREAKS

**B1 — Every deal-count cap clamps to the configured max, so a borrowed slot
can never be used (consumers #11, #12, #13, #14).**
Scenario: bot A is at its configured max of 50 deals; bot B lends it a slot.
Nothing anywhere records or reads "51". The soft ceiling clamps its
budget-derived cap to `user_max` (`soft_ceiling_config.py:68-73`), the buy
decision admits on that clamped number (`buy_decision.py:296-301`), the batch
and sequential runners check the same ceiling or the raw config
(`batch_analyzer.py:130-155`; `bot_runner.py:532-548`), and the bull-flag path
checks the raw config (`bull_flag_processor.py:309-311`). Deal #51 is refused
on every path — the exchange is a display fiction. Note this is a **deal-count**
consumer, not a % consumer: it is the one place an "effective figure" (effective
max deals = configured + borrowed − lent) genuinely MUST flow downstream, and
it is the exchange's own mechanism rather than a sizing input.
Minimal remedy: one authoritative effective-max resolver (configured max +
net borrowed slots, then the existing soft-ceiling/dynamic-ceiling lowering
applied as today), read by all four sites and mirrored in Rust (#27). The
soft ceiling's budget-derived cap continues to be computed from the configured
budget — only the clamp's ceiling changes.

**B2 — The bot overweight gate will misclassify the borrower as overweight
(consumers #17, #18).**
Scenario: borrower takes the extra deal B1 now allows. Its deployed capital —
correctly, by design — exceeds what its configured % funds. The gate computes
deployed account-share from the live budget field and compares it against that
same field + tolerance (`scannable_pairs.py:424-445`; formula
`rebalancer_gates.py:163-174`). Today this works because the adaptive pass
raises the field in step with the extra deployment. Under exchange the field
never moves, so once the borrowed deal's deployment exceeds the group tolerance
(default 5.0pp, `models/trading.py:394-439` per member-a §2.1), the borrower is
marked overweight and restricted to pairs with open positions — the exchange's
benefit is silently clawed back by the gate, and the lender/borrower accounting
the UI shows no longer matches what the gate permits. The bull-flag variant
(#18) compares against the target and breaks identically, sooner. Whether a
given group trips this depends on deal size vs tolerance, so it is a *latent*
break: guaranteed for large deals, dormant for small ones — flagging it as
breaks-with-conditions rather than theoretical, because the condition is a
config value the user can set to 0.
Minimal remedy: the gate's allowance becomes configured % + the % value of net
borrowed slots (i.e. the derived effective % — the ONE downstream math consumer
of it), or equivalently the gate exempts deployment attributable to borrowed
slots. Both gate sites must use the same basis (fixing today's live-vs-target
divergence between #17 and #18 in the same stroke).

### TRAPS (correct today; break only if the implementation feeds them)

**T1 — Do not re-point `get_reserved_balance` (or any sizing read) at an
effective-% field.** The whole sizing chain (§1) hangs off consumer #1 reading
`Bot.budget_percentage`. If the redesign stores effective % in a new column and
"helpfully" makes the SSOT prefer it, every deal in the group resizes on every
exchange — precisely the coupling Louis ruled out. Effective % lives in the
display and in B2's gate allowance, nowhere else.

**T2 — Do not let borrowed slots enter the per-position split divisor**
(consumers #2, #7, #15). In SPLIT mode per-position budget = reserved ÷
effective max. If the B1 remedy implements effective max by simply raising the
number these divisors already read, the borrower's per-deal budget shrinks by
1/(max+1) on every borrow — sizing changed because of the exchange, violating
the invariant through the back door. Minimal remedy: the divisor stays on the
pre-exchange soft-ceiling max (configured-budget basis); the slot-adjusted max
is used ONLY for admission counting (B1) and the B2 allowance. This split —
counting max vs sizing divisor, two numbers that are one number today — is the
single most important implementation distinction in the redesign.

---

## 4. Owner-call items (genuine ambiguity only)

- **O1 — Which derived % the rebalancer UI leads with.** Two derived effective
  percentages will exist: soft-block redistribution (#23, from targets) and the
  slot-derived effective %. No math depends on the choice; it is pure display.
  Recommendation: lead with the slot-derived figure (it is the exchange's
  accounting, and Louis's framing names it "the number the tick displays");
  keep the soft-block figure as the secondary `runs %` caption it already is.
- **O2 — May grid and bull-flag bots participate in slot exchange?** Both are
  excluded from the adaptive pass today (member-a §1.3; #14). Nothing in the
  model forbids them, but bull-flag's count gate and sizing are separate code
  paths, so including them widens B1's remedy. Recommendation: v1 excludes
  both, matching today's participation boundary; revisit once the main paths
  are proven.
- **O3 — Does dynamic max survive the redesign?** It is a group-% stress cap
  that scales targets inside the old %-engine (#25). Under deal exchange its
  enforcement would have to scale something — and the only things left to scale
  are configured values it must not write. Recommendation: retire enforcement
  with the adaptive pass; keep the stress/status computation as a display if
  Louis wants the signal. Genuinely his call because it is a product feature
  decision, not a correctness one.

Everything NOT listed in §3–§4 — all 28 consumers — either stays on its current
basis verified, or is config/display surface the exchange never touches. In
particular, Louis's expected simple outcome holds for sizing: **no sizing
consumer breaks, and none needs the effective figure.**

## 5. UNVERIFIED

- UNVERIFIED: which binary (Rust :8200 vs Python :8100) serves any given
  production request on fedora (carried from member-a §7) — irrelevant to the
  verdicts, since B1/B2 remedies are specified for both stacks (#27).
- UNVERIFIED: B2's trip condition in production groups (deal size as % of
  aggregate vs the 5.0pp default tolerance) — no production data was read;
  the breakage is proven from code + config defaults, its frequency is not.
- UNVERIFIED: bot-link sync skip retirement (#26) — cosmetic either way.
