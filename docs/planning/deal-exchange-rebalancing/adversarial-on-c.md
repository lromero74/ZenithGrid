# Adversarial Review of Member C — Deal-Exchange Rebalancing

- **Reviewer:** Adversarial Reviewer 2 (design committee). DESIGN ONLY — no code changed.
- **Target:** `member-c.md` (Member C: data / execution / parity / UI).
- **Yardstick (Louis, Dec 19):** config % and max-deals are user-owned and READ-ONLY to
  rebalancing; effective % is derived only, never written back; **the exchange contributes
  NOTHING to sizing** (per-deal size floats with account value through existing math; a
  borrowed deal is indistinguishable in size from an organic one); the exchange only changes
  HOW MANY deals a bot may open; exchanges must be legible/auditable; "keeping it nice and simple."
- **Cross-checks:** `member-a.md`, `member-b.md`, `consumer-trace.md` (same folder),
  `docs/planning/code-quality-review-2026-12-19/FINDINGS.md`, and the code at
  `origin/main @ 725dd39e8` as ground truth. Every code claim below carries file:line evidence.
- **Counts: 4 FATAL, 7 SERIOUS, 3 MINOR.** Attacks 1–4 each independently break the design
  if implemented as written.

---

## Attack 1 — §1.4(d) routes the derived % into sizing. That is the exact coupling Louis abolished

**Claim attacked (§1.4d):**

> "sizing must instead call one helper — `effective_budget_pct(bot, exchange_state)` — which
> returns the *configured* % when there are no open loans for the bot, and the derived %
> (§1.4b) when there are, computed at read time from config + exchange state and **held only
> in memory for that sizing decision**… Every current direct reader of `budget_percentage`
> on a sizing path (signal processor `_calculate_budget`, `batch_analyzer`, indicator
> strategy, `rebalancer_gates.bot_overweight_actual_pct`) must route through that helper."

**Counter-evidence.** This is not a mislabel of the overweight-gate use; as written it is a
sizing change. `_calculate_budget` computes `reserved_balance = bot.get_reserved_balance(
aggregate_value)` (`backend/app/trading_engine/signal_processor/_shared.py:357`), and
`get_reserved_balance` is `aggregate × budget_percentage / 100`
(`backend/app/models/trading.py:315-319`) — the head of the entire sizing chain
(consumer-trace §1, steps 2–5). Substituting the derived % there rescales the borrower's
reserved balance, hence its per-position budget, base order, and safety ladder, on every
exchange — precisely the distortion Louis ruled out and precisely the tracer's Trap T1:
"Do not re-point `get_reserved_balance` (or any sizing read) at an effective-% field…
Effective % lives in the display and in B2's gate allowance, nowhere else"
(consumer-trace §3). The tracer's ONLY legitimate downstream uses of derived figures are
(a) the effective-max **counting** resolver (B1) and (b) the overweight-gate **allowance**
(B2). C's helper is neither: it feeds the money path. "Held only in memory" is no defence —
Louis's invariant is about what sizing *consumes*, not about where the contaminating value
is stored. C even frames the invariant breach as a feature ("the design consequence of the
invariant that most changes existing behaviour") — it changes behaviour in the direction
the invariant forbids.

**Severity: FATAL. Verdict: FAILS.** §1.4(d) must be deleted and replaced with the tracer's
rule: no sizing path ever reads a derived %.

## Attack 2 — The "one choke point" does not exist; C's funnel remedy misses cap sites, sub-clamps, and the soft-ceiling-off path

**Claim attacked (§2.3):**

> "the design must feed `effective_max_deals` (§1.4b) into the funnel as the `user_max`
> argument at this one choke point… every capacity read listed in §2.2 must consult the
> same helper."

**Counter-evidence.** C's own §2.2 lists fragmentation, but the remedy is one funnel
argument plus an unenforceable "every read must consult the helper" — and the actual site
list is longer than §2.2's, with several sites that never pass through `calculate_soft_ceiling`'s
`user_max` at all:

- **Soft ceiling OFF bypasses the clamp entirely:** `calculate_soft_ceiling` returns
  `strategy.config.get("max_concurrent_deals", 1)` directly when the ceiling is disabled
  (`_shared.py:525`), never calling `soft_ceiling_max`. Feeding a new `user_max` into the
  clamp does nothing for the (common) ceiling-off bot.
- **A second clamp inside the same function:** the rebalancer-gated hysteresis anchor
  clamps any recomputed cap down to the last committed `soft_ceiling_effective_max` for
  gated (i.e. rebalancer-participant) bots (`_shared.py:~565-585`). C never mentions it.
  A borrowed +1 recomputed in the funnel is held back by the anchor for exactly the bots
  the exchange serves.
- **A third clamp:** `apply_stored_dynamic_cap` / dynamic-ceiling decay also clamps to
  `user_max` (acknowledged in C §2.2(3) for the soft ceiling generally, but the design
  never says which of the three clamps receives the allowance, or in what order).
- **Sites §2.2 omits or under-specifies:** the preflight wrapper in
  `signal_processor/__init__.py:162-176` (a separate `calculate_soft_ceiling` call that
  persists the result); `market_stream/shadow_evaluator.py:206-207` (raw config max,
  mentioned once as "pruning" but absent from the funnel-change paragraph);
  `bull_flag_processor.py:309-311` **and** its second use of the same raw value,
  `opportunities[:available_slots]` slicing at entry time; `bot_stats_service.py:219-256`
  (raw max drives its insufficient-funds verdict, not just display);
  `speculative_bucket_service.py:294` (sums raw max into group slot accounting).
- **The counting number is also a sizing number at the same sites** — see Attack 4; a
  single "allowance-inclusive cap" helper cannot be dropped into these reads without
  changing divisors.

So the claim is **false as a description of one choke point and incomplete as a remedy**:
it is true only that `buy_decision`'s preflight is the authoritative *admission* gate.
Every other site is a separate edit C has not enumerated, and two of the missed sites
(ceiling-off return, hysteresis anchor) sit *inside* the one function C does name.

**Severity: FATAL. Verdict: FAILS.** Required: an exhaustive, code-verified resolver
call-site list (the tracer's B1 list plus the sites above), with the ceiling-off path,
the dynamic cap, and the gated anchor each given an explicit allowance rule.

## Attack 3 — C's ledger cannot represent Member B's exchange, and its headline invariant contradicts B's arithmetic

**Claims attacked (§1.4c):**

> "One row per borrowed slot… a 2-slot move is two rows, independently returnable"
> "Invariants the pass must assert before commit: per group, `sum(net_slots) == 0`"
> "at most one new loan per (lender, borrower) pair per pass"

**Counter-evidence.** Member B's settled arithmetic is **not** 1:1 in counts. Under B §4–§5,
one borrowed deal for bot A (slice 4.00 pts) covered by bot C (slice 0.50 pts) requires C to
surrender **8 slots** for A's **1**: group allowances go 35 → 28, and B states explicitly
"**Total deal count is NOT invariant**… Any UI or invariant test that assumes a constant
group deal total is wrong under this design" (member-b.md §4). Against that:

- `sum(net_slots) == 0` is **false by construction** under B (the example nets −7). C's
  pre-commit assertion would reject every unequal-slice exchange B designs — or, worse,
  be silently dropped at implementation time, leaving the memo's "asserted" invariant fictional.
- "One row per borrowed slot" has no defined meaning for an 8-for-1 cover: is that 1 row
  (borrower's slot), 8 rows (lender's slots), or 9? The rows' `pct_delta` ("the percentage
  points **this slot** carried") differs per side (borrower +4.00, lender −0.50 × 8), so a
  single per-slot row cannot carry both sides of the event. There is no `event_id` —
  `pass_id` groups *all* moves of a pass, so two unrelated borrows in one pass are
  indistinguishable as events, and B's exact-reversal give-back ("reversing its original
  ledger entry exactly", B §5 Step 2) has no entry to point at.
- "At most one new loan per (lender, borrower) pair per pass" caps a cover at 1 lender
  slot per pair per pass — B's worked example needs 8 from one pair in one event.
- **Dust is missing entirely.** B §6 makes the lender's dust credit a load-bearing part of
  conservation (`eff_L = p_L − k·s_L + dust_L`), with consumption, give-back unwinding, and
  exit write-off rules. C's schema has no dust column, no dust balance, and no place to
  record it; C's §6.5 hand-waves "rounding dust" as a display concern, which is a different
  (and much smaller) thing than B's structural over-cover residue.

**Severity: FATAL. Verdict: FAILS.** The ledger must be redesigned around B's **event**
(one borrower deal; one or more lender legs of `k_L` slots each; per-leg points; dust
created/consumed/unwound), and the conservation assertion must be on **percentage**
(Σ eff = Σ configured), never on slot counts.

## Attack 4 — Feeding the allowance into the funnel's max silently resizes deals in split mode (tracer Trap T2, unaddressed)

**Claim attacked (§2.3):**

> "the deal-open funnel **consumes** the derived effective allowance/% (§1.4d) and never
> initiates an exchange" / "its `user_max` clamp replaced by the persisted exchange allowance."

**Counter-evidence.** The number the funnel computes is not used only for counting.
`buy_decision.py:477-495` passes `bot.soft_ceiling_effective_max` — the funnel's own
persisted result — into `strategy.should_buy(..., effective_max_deals=...)`, and the
bidirectional path divides the per-position budget by exactly that number when the soft
ceiling is on (`backend/app/strategies/indicator_based.py:488`: `deal_divisor =
effective_max_deals`). `_calculate_budget` does the same with its `effective_max_deals`
parameter when `split_budget_across_pairs` is on (`_shared.py:360-375`), and the batch
path divides by `budget_info["max_concurrent_deals"]` in both its budget gate
(`batch_analyzer.py:86`) and its per-position split (`batch_analyzer.py:366-377`), as does
the strategy-config builder (`services/strategy_config.py:18-21`, dividing the percentage
keys by the raw max). Raise the funnel's max by a borrowed slot and every one of these
divisors rises with it: the borrower's per-deal budget shrinks by 1/(max+1) — **sizing
changed because of the exchange**, through the back door, in direct violation of Louis's
invariant. The tracer named this the single most important implementation distinction in
the redesign: "the slot-adjusted max is used ONLY for admission counting (B1) and the B2
allowance" (consumer-trace §3, T2). C never mentions the divisor problem at all — not in
§2, not in §6 Risks. A design that misses the redesign's #1 trap is not safe to implement from.

**Severity: FATAL. Verdict: FAILS.** Required: two explicitly separate numbers —
counting max (allowance-inclusive) and sizing divisor (pre-exchange basis) — named as
such at every site in Attack 2's list.

## Attack 5 — The overweight-gate remedy is aimed at the wrong function; the two real gate sites are never specified

**Claim attacked (§1.4d, §3.3):** `rebalancer_gates.bot_overweight_actual_pct` is listed
among the readers that "must route through" `effective_budget_pct`, and §3.3(ii) asserts
"the funnel's allowance check is a *count* check… independent of the budget fallback."

**Counter-evidence.** `bot_overweight_actual_pct` (`rebalancer_gates.py:163-174`) computes
the **actual** deployed share (`utilization × budget_percentage/100`). It is not the
allowance. Routing it through a derived-% helper would corrupt the *measurement*, not
raise the *limit* — a borrower would be measured against a basis that moves with its own
borrowing. The actual comparisons live elsewhere and C never specifies either:
`scannable_pairs.py:424-457` compares actual against the **live** `budget_percentage` +
tolerance, while `bull_flag_processor.py:~363-366` compares the same actual against the
**target** % + tolerance — a pre-existing basis divergence the tracer flags as part of
breakage B2 ("Both gate sites must use the same basis"). C's design, implemented literally,
leaves both comparisons untouched: the borrower is still marked overweight once its
borrowed deal's deployment exceeds tolerance (default 5.0pp), is restricted to
open-position pairs, and the exchange's benefit is silently clawed back — while the UI
(§4) cheerfully shows the borrowed slot as held. That is the worst failure shape:
display and enforcement disagreeing.

**Severity: SERIOUS. Verdict: FAILS** (as a specification of B2's remedy; the §3.3(ii)
count-check sentence alone is fine but does no work). Required: allowance = configured %
+ derived % of net borrowed slots, applied at both comparison sites, on one basis.

## Attack 6 — Borrow/lend eligibility diverges from Member B and from Louis's trigger, and permits speculative stacking

**Claim attacked (§2.3):**

> "a bot may borrow only while `open_deals >= configured_max`… a lender is the participant
> with the most deals available (`effective allowance − open deals`…)."

**Counter-evidence.** B §7 sets borrower eligibility as (a) `o_i ≥ A_i` — at its
**effective** allowance, not its configured max — **and** (b) **live demand**: "an actual
signal/pending intent to open one more deal now — being at max alone is not enough,
otherwise idle maxed bots would drain the group on speculation." C drops (b) entirely and
replaces (a)'s basis. Consequences C does not address: a maxed bot with no signal borrows
on the tick and squats on the slot (C's only mitigation is the undefined `no_deal_found`
window, which C itself marks UNVERIFIED); and a borrower already holding an unused
borrowed slot still satisfies `open >= configured_max`, so nothing in C's rule stops it
borrowing another slot next pass, and another — one-per-pair-per-pass is not a stack cap.
On the lender side, C's "most available" is `allowance − open`, omitting B's
`− pending_L` term (slots committed to the lender's own pending orders) and the existing
engine's known-utilization requirement (member-a §1.3: unknown utilization ⇒ may borrow,
never lends). C's lender can therefore lend a slot its own in-flight order is about to use.

**Severity: SERIOUS. Verdict: FAILS.** Required: adopt B §7 eligibility verbatim
(effective-allowance basis, live-demand evidence pinned to a concrete monitor state,
pending-aware lendable count, utilization-known lender rule, explicit stack cap).

## Attack 7 — The derived-state table is not load-bearing; its stated justification is contradicted by the funnel's existing cost

**Claim attacked (§1.4b):**

> "the deal-open funnel (§2) is hot and per-pair concurrent; it must read one row, not
> aggregate a ledger under a lock. The ledger is the truth; this table is its rebuildable
> cache, reconciled every exchange pass."

**Counter-evidence.** The funnel already pays, per admission, a DB recount of open
positions under a per-bot lock plus a `calculate_soft_ceiling` that performs exchange
minimum lookups (`buy_decision.py:285-301`; `_shared.py:514-557`). An indexed
`SUM(net slots) FROM loans WHERE bot_id = ? AND status = 'open'` is cheaper than work the
funnel already does, and the pass that would "reconcile" the cache runs on a 300 s
throttle — so between reconciliations the cache can disagree with the ledger for up to a
full throttle interval while the funnel treats it as authoritative, with no stated rule
for which wins on disagreement. Every column of the table is a pure function of config +
open loans (`net_slots` = ledger sum; `effective_max_deals` = configured + net;
`derived_effective_pct` = configured + Σ `pct_delta`), i.e. the table stores nothing that
must exist. Against the repo's KISS/YAGNI rule (AGENTS.md) and Louis's "nice and simple,"
the smallest viable state is: **the ledger alone** (open-loan rows are the state), with
per-bot nets derived at pass time and at funnel read time. What genuinely breaks without
a ledger — audit history, exact-reversal give-backs, lender/borrower pairing after a
return — is carried by the ledger, not by this cache; what breaks without the cache is
nothing C identifies beyond a micro-optimisation the funnel's existing I/O dwarfs. C also
never prices the cache's own costs: a second writer surface, drift/repair logic,
`pass_id`/`computed_at` bookkeeping, and a second place a future bug can make display and
enforcement diverge (the exact disease of FINDINGS cross-area theme 1).

**Severity: SERIOUS. Verdict: FAILS.** Required: delete the derived-state table, or produce
a measured hot-path argument for it. Derivation happens in one function, from the ledger,
at read time.

## Attack 8 — Lifecycle holes: bot deletion, membership change, and the state table's own FK are unspecified where the code forces a choice

**Claims attacked (§1.4b–c, §6.4):** FK policy is specified for the ledger
("SET NULL, plus snapshot columns") and returns are taxonomised (`bot_removed`,
`config_change`, `group_disabled`), but the interactions are not designed.

**Counter-evidence.**

- **The derived-state table's `bot_id` is its PK/FK.** SET NULL is impossible on a PK
  (the repo's own FK test asserts SET NULL only on nullable columns,
  `test_fk_delete_policies.py:106-109`); CASCADE silently erases a bot's net position
  while its counterparties' nets — and the group conservation C wants to assert — still
  include it. C specifies no policy for this table at all.
- **Bot deletion is reachable with loans outstanding.** `delete_bot`
  (`bot_crud_router.py:732-775`) blocks deletion only when the bot has **open positions**.
  A *lender* whose deals have all closed but whose slots are still lent out, or a
  *borrower* holding unused borrowed slots, deletes cleanly. C's `bot_removed` return
  reason is a label, not a mechanism: nothing says deletion triggers returns, blocks on
  open loans, or who runs the reconciliation if the trader is down. Note also that
  DELETE `/api/bots/{bot_id}` is **Rust-served** (`parity/route_ledger.json`: rust true,
  pinned false) — a lifecycle hook C's parity section never mentions (see Attack 9).
- **Membership/config change mid-loan** gets one sentence ("must reconcile loans at the
  next pass"). Next pass can be 300 s away, during which the funnel reads allowance for a
  bot that has left the group; and if the group is disabled while the trader is stopped,
  "next pass" may be never — the rollback story in §1.4(e) ("disabling a group closes
  open loans") assumes a writer that a disabled group, by definition, may no longer run.
- **Account purge** enumerates per-bot runtime fields to null out
  (`account_purge.py:99-100`); two new tables keyed by account/bot are exactly the class
  of state purge routines miss, and C never lists purge, clone, or link/sync as surfaces
  that must exclude or close exchange state (clone copies bot-row fields at
  `bot_crud_router.py:858,978` — a cloned bot must not inherit a net position, and C's
  separate-table choice helps only if the clone path is explicitly tested not to copy
  state rows).

**Severity: SERIOUS. Verdict: PARTIALLY STANDS** (the ledger's SET NULL + snapshots are
right; everything they were meant to protect is unspecified). Required: deletion blocked
or loan-closing at the delete route in both stacks; state-table FK policy stated;
disable/delete/purge/clone semantics with a named executor that does not depend on the
pass running.

## Attack 9 — Parity: the Rust engine question C left "UNVERIFIED" is answerable from the tree, and the rollout window is undesigned

**Claims attacked (§3.1, §3.2(3)):**

> "a Rust signal-engine port exists under `backend-rs/src/engine/signal/` — whether it
> executes live deal-opens in production at this commit is **UNVERIFIED**… If the Rust
> engine ever takes live deal-open duty, its `buy_preflight` / `soft_ceiling` ports must
> read the same persisted allowance."

**Counter-evidence.** The Rust ports are not stubs awaiting a future engine; they are
complete, golden-test-pinned mirrors of the exact decision logic the allowance must enter:
`soft_ceiling.rs:176-183` (the `user_max` clamp and dynamic-cap min),
`buy_preflight.rs:146-157` (ceiling admission), `buy_budget.rs:61-90` (the split divisor
— Attack 4's trap, in Rust), and `strategy/entry.rs:72-84` (an `effective_max_deals`
input that already overrides the raw config max). A design memo that defers this as
UNVERIFIED, when the code is in the same tree it cites elsewhere, leaves the central
parity question — **what value enters Rust's `effective_max_deals` and `user_max` inputs
for an exchange-group bot** — unanswered, and §3.2(4) compounds it by demanding "one
authoritative function **per stack**" for effective %/max while §1.4(b) simultaneously
persists those values from a single Python pass: if the values are stored, Rust needs no
function; if Rust computes them, there are two derivations and the drift class of
FINDINGS Critical #1 (Python F1–F7 never re-ported to Rust) is rebuilt on day one. C
specifies both and reconciles neither. Finally, the **mixed-version window** is absent:
migration + Rust GET (which serves the new fields immediately on deploy) can land before
the Python trader pass that populates them, and a new trader can run against an old web
tier; C gives no rollout order, no "fields null ⇒ feature invisible" rule for the engine
side, and no statement of what an old binary does with a group whose
`deal_exchange_enabled` it does not know (it runs the legacy adaptive pass over it — the
two-writers defect C §6.6 fears, created by the rollout itself).

**Severity: SERIOUS. Verdict: PARTIALLY STANDS** (the route table itself is accurate —
GET rebalancer Rust-served/unpinned and PUT Python-pinned verified against
`parity/route_ledger.json`). Required: pin the Rust engine inputs now; pick stored **or**
computed per stack, not both; specify deploy order and old-binary behaviour.

## Attack 10 — C1/C2 as "prerequisite gates" is scope creep, and C's own design proves it for C2

**Claim attacked (§3.3):**

> "fixing C1 itself… is a **prerequisite gate** for enabling deal exchange on any group"
> "C2's fix… is the second prerequisite gate — deal exchange must not ship as a new
> consumer of a known fail-open money path."

**Counter-evidence.** Dependencies must be argued from what the design actually consumes.

- **C2 (reserved-balance fallback, FINDINGS Critical #2; `_shared.py:~506-509`):** C's own
  §3.3(ii) states the funnel's allowance check is a count check that the fallback "can
  neither create nor destroy." Borrower eligibility is decided in the pass from
  `get_reserved_balance(scoped aggregate) > 0`, also not the fallback. By C's own
  construction, then, deal exchange is **not a consumer of the fallback at all** — the
  fallback is a pre-existing defect of the ordinary buy path, equally present for a bot
  that never borrows. Gating the feature on fixing it couples this design to an unrelated
  (if worthy) money-path fix and delays a count-only feature behind it. (The honest
  residual risk — a bot whose reserved balance later falls to ≤ 0 spending *any* deal,
  borrowed or organic, via the fallback — is a property of the buy path, not of the
  exchange, and should be recorded as a known-risk note, not a gate.)
- **C1 (degraded-budget cache, FINDINGS Critical #3; `account_balance_api.py:803-818`):**
  here there **is** a real dependency, but it is narrower than "fix C1." The pass calls
  `calculate_market_budget(base_currency)` with no bypass (`adaptive_budgets.py:242`) and
  would snapshot a possibly-degraded aggregate into a permanent ledger. What the design
  needs is the completeness signal at its own call site (value + quality, fail closed) —
  requirement (i) in C's own list. The global cache fix (never cache a degraded total,
  for every consumer) is the repo's fix-order item, not this design's prerequisite;
  making it one imports the whole aggregate-caching surface into the exchange's critical path.

**Severity: SERIOUS. Verdict: PARTIALLY STANDS.** Required: C1 demoted to "pass must
refuse an aggregate of unknown completeness" (a local requirement); C2 demoted to a
documented known-risk. Neither is a ship gate for a count-only feature.

## Attack 11 — The UI cannot answer Louis's question, and its one worked example falsifies B's arithmetic

**Claims attacked (§4.2, §4.3):** the tooltip example
"`12.5% configured + 1 deal from NightOwl (+3.2%) = 15.7% effective`", the per-loan
micro-lines ("`⇐ 1 slot from {lender name}`"), and the conservation strip
"`slots conserved (+{a}/−{a})`".

**Counter-evidence.** Ask the yardstick question — *why does bot X have 51 deals and bot
Y 43?* — against §4.2's row: X shows open/allowed, a `+1 deals borrowed` chip, and an
effective %. It does **not** show X's per-deal slice, the lender's slice, how many lender
slots covered X's one deal, any dust, or why X was eligible and Y was chosen as lender.
B §3 sets the legibility bar explicitly: "A user must be able to recompute every effective
percent on screen from three visible numbers: configured %, net deals, and the bot's own
slice. No other formula is permitted for the tick." C's row omits the slice — the one
number that makes the % checkable. Worse, the worked example teaches a false model: under
B §5, "+1 deal from NightOwl" may in fact be **8 slots surrendered by NightOwl**, rendered
by §4.2's micro-lines as eight identical "1 slot from NightOwl" lines under the borrower
(read: borrowed 8?) and a −8 allowance on the lender whose effective-% drop the borrower-
side tooltip attributes to a single deal. And the §4.3 conservation strip asserts slot
conservation ("+a/−a") that B §4 explicitly says does **not** hold — the strip would show
a permanent false alarm (or be "fixed" by hiding real non-conservation, defeating the
audit purpose C claims for it). Dust — a real, user-visible component of a lender's
effective % under B §6 (`+ 1.00 dust credit` in the tick) — appears nowhere in C's UI.

**Severity: SERIOUS. Verdict: FAILS.** Required: show the slice on every row; render an
exchange as one event (borrower +1 deal / lender −k slots / points / dust) identically on
both bots' rows and in the panel; conservation strip reports **percentage** conservation
and slot delta separately, as B defines them.

## Attack 12 — §4.4's premise about config surfaces is false: the funnel persists its result onto the bot row those surfaces read

**Claim attacked (§4.4):**

> "`BotListItem.tsx` shows `budget_percentage%` raw and the soft-ceiling-derived ceiling…
> Under the invariant these surfaces keep showing the user's *configured* values and will
> **not** move with exchanges."

**Counter-evidence.** `soft_ceiling_effective_max` is not a configured value; it is
written by the funnel from its computed cap (`buy_decision.py:301`;
`batch_analyzer.py:80`; `signal_processor/__init__.py:171`). The moment Attack 2's remedy
raises the funnel cap by a borrowed slot, this column — and every surface reading it,
including `BotFormModal`'s `backendEffectiveCeiling` — **does** move with exchanges. That
may even be desirable, but C's §4.4 reaches the opposite conclusion from the code, and its
"implementation plan must list these surfaces" punt inherits the error: the bot editor
would present an allowance-inflated ceiling in a form whose other fields are the user's
own config, recreating a milder version of the config/effective blur the whole redesign
exists to end. C also leaves Rust bot-stats capacity "UNVERIFIED" (§4.4) although the
mirror is in-tree (`backend-rs/src/routes/bots.rs:690-728` reads the raw config max for
its budget math; Python `bot_stats_service.py:219-256` likewise) — the stats/rebalancer
disagreement C worries about is verifiable now, not at implementation time.

**Severity: MINOR** (display-layer, but it corrupts §4.4's design decision).
**Verdict: FAILS.** Required: decide explicitly whether `soft_ceiling_effective_max`
carries the allowance-inclusive cap, and label it as derived wherever it is displayed.

## Attack 13 — Give-back semantics contradict B's exact-reversal rule and invent a clawback B forbids

**Claims attacked (§2.3, §6.3):** give-backs are "evaluated *before* new borrows in the
same pass"; "`lender_reclaim` returns the slot at the next pass when the lender itself
maxes out"; returns are classified by a flat `return_reason` taxonomy.

**Counter-evidence.** B §5/§7 define give-back as **exact LIFO reversal of the original
ledger entry** — same lender, same counts, same points, dust unwound — one borrowed deal
per cycle, original lender first, with defined fallbacks when that lender has left. C's
model has no reversal link (Attack 3), substitutes a reason taxonomy for the reversal
rule, and adds `lender_reclaim`, a trigger B does not contain: under B a lender's slots
come back when the *borrower's* entries reverse, not when the lender maxes — and C's own
§6.3 admits a filled slot cannot be clawed back, so "reclaim" can only ever mean
"prevent the borrower's *next* admission," which is indistinguishable from the allowance
simply being lower and needs no named mechanism. C's give-back trigger sentence is also
internally garbled — "a borrower above configured max whose open count fell" describes
nearly every borrower at all times and does not match B's precise trigger
(`o_i < A_i`: a borrowed slot is idle).

**Severity: MINOR. Verdict: PARTIALLY STANDS** (give-backs-before-borrows ordering is
compatible with B). Required: adopt B's reversal rule and trigger verbatim; delete
`lender_reclaim` or define it as allowance arithmetic, not a return path.

## Attack 14 — Dynamic-max interaction invents a third basis for the slice arithmetic

**Claim attacked (§6.7):**

> "dynamic-max scales targets before the adaptive move today; under exchange it must scale
> the *configured basis* Member B's arithmetic starts from — as an in-memory input to the
> derivation, in the same pass order (scale → exchange → derive)."

**Counter-evidence.** B's slice is defined on the **configured** percent alone
(`s_i = p_i / m_i`, B §2: "a **configured** quantity: it changes only when the user
changes `p_i` or `m_i`. That stability is what makes the exchange auditable"). Feeding a
stress-scaled percent into that arithmetic makes slices float with market stress —
borrow and give-back of the same slot then price at different slices, exact reversal
(B §5) becomes impossible, and ledger snapshots stop being recomputable from anything the
user can see. The tracer's owner-call O3 already frames dynamic max's survival as Louis's
decision, with a recommendation to retire its enforcement; C instead silently specifies
an integration (and an ordering) for it, in a Risks section, without flagging that it
changes B's definitions.

**Severity: MINOR. Verdict: FAILS.** Required: slices derive from configured values only;
dynamic max is either retired for exchange groups or escalated as owner-call O3 — not
integrated by assertion in a risk bullet.

---

## What survives in C (for the record)

The route table (§3.1) is accurate; the invariant framing (§1.1, §1.3's verdict on the
adaptive write-back and the PUT write-through) is correct and well-evidenced; Option A
over Option B (§2.3) is the right execution-point call; the account-scoping section (§5)
is sound; and the fail-closed-on-incomplete-aggregate requirement (§3.3(i)) is a genuine
design need. None of that rescues the sizing helper, the ledger model, the choke-point
remedy, or the divisor omission above.

---

## Surviving attacks — required changes before this memo may be relied on

1. **Delete §1.4(d)'s sizing helper.** No sizing path (reserved balance, per-position
   budget, base/SO sizing, bidirectional sizing) ever reads a derived %. Derived figures
   have exactly two downstream uses: the effective-max counting resolver and the
   overweight-gate allowance. (Attack 1)
2. **Split counting max from sizing divisor, by name, at every site.** The
   allowance-inclusive max is used for admission counting only; every divisor
   (`_calculate_budget`, batch split + `has_budget_for_new`, `indicator_based`,
   `strategy_config` builder, Rust `buy_budget`) stays on the pre-exchange basis.
   (Attack 4)
3. **Replace the "one choke point" remedy with an exhaustive resolver call-site list**,
   including the soft-ceiling-off early return, the dynamic-cap clamp, the
   rebalancer-gated hysteresis anchor, the `__init__` preflight, shadow evaluator,
   bull-flag's two uses, bot stats, and speculative bucket accounting — each with an
   explicit allowance rule. (Attack 2)
4. **Redesign the ledger around B's event model:** one borrow event, one or more lender
   legs (`k_L` slots, per-leg points), dust created/consumed/unwound, a reversal link
   per give-back. Conservation is asserted on percentage (Σ eff = Σ configured), never
   on slot counts; delete `sum(net_slots) == 0` and the one-loan-per-pair cap.
   (Attacks 3, 13)
5. **Specify the overweight-gate remedy at its two real sites** (`scannable_pairs`,
   `bull_flag_processor`) on one basis: allowance = configured % + derived % of net
   borrowed slots. Do not touch `bot_overweight_actual_pct`'s measurement basis.
   (Attack 5)
6. **Adopt B §7 eligibility verbatim:** borrower at effective allowance **with live
   demand**; lender lendable = allowance − open − pending, utilization known; explicit
   cap on stacked unused borrowed slots. (Attack 6)
7. **Drop the derived-state table** (derive per-bot nets from open ledger rows at pass
   and funnel read time), or justify it with measurements against the funnel's existing
   per-admission I/O. One derivation, in one place. (Attack 7)
8. **Close the lifecycle:** state/ledger FK policies for every new table; bot deletion
   blocked or loan-closing in **both** stacks (DELETE bot is Rust-served); group
   disable/delete, account purge, clone, and link/sync explicitly exclude or settle
   exchange state, with an executor that does not depend on the next pass running.
   (Attack 8)
9. **Pin parity now:** state what enters Rust's `soft_ceiling` / `buy_preflight` /
   `buy_budget` / `entry` inputs for exchange groups; choose stored **or** per-stack
   computed derived values, not both; specify rollout order and old-binary behaviour
   for a group with `deal_exchange_enabled` set. (Attack 9)
10. **Demote the prerequisites:** C1 becomes the local requirement "the pass refuses an
    aggregate of unknown completeness"; C2 becomes a documented known-risk of the buy
    path. Neither gates the count-only feature. (Attack 10)
11. **Make the UI recomputable:** every row shows configured %, net deals, **and the
    bot's own slice**; an exchange renders as one event (borrower +1, lender −k, points,
    dust) identically on both rows and in the panel; the conservation strip reports
    percentage conservation and slot delta separately. No derived number without its
    derivation inputs on screen. (Attack 11)
12. **Decide the `soft_ceiling_effective_max` question explicitly** (does the persisted
    column carry the allowance-inclusive cap?) and label it derived wherever displayed;
    verify Rust/Python bot-stats capacity from the code instead of carrying it as
    UNVERIFIED. (Attack 12)
13. **Slices come from configured values only.** Dynamic max is retired for exchange
    groups or escalated as owner-call O3; it is not integrated via a pass-ordering
    sentence. (Attack 14)

*End of adversarial review.*
