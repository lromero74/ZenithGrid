# Adversarial Review 3 — Attacks on Member A (incl. Addendum) and the Consumer Trace

Reviewer 3, ZenithGrid deal-exchange committee. DESIGN ONLY — no code changed.
Yardstick (Louis): config % and max-deals are read-only to rebalancing; effective %
is derived only; the exchange contributes NOTHING to sizing (sizes float with
account value through existing math); the exchange only changes HOW MANY deals a
bot may open. Code in this worktree is ground truth; every code claim below was
re-verified by grep/read, not taken from the memos.

Severity: FATAL = the memo's headline conclusion cannot be relied on as written.
SERIOUS = a consumer, write path, or remedy is missing/wrong enough to change the
design. MINOR = overstated or incomplete, conclusion survives with a correction.

---

## Attack 1 — "No sizing consumer breaks" is dishonest without a migration story for the already-polluted field

- **Claim attacked** (consumer-trace §1, §4): "Under deal exchange that coupling
  disappears by construction IF the redesign keeps its hands off the field:
  `budget_percentage` becomes purely user-configured… sizing is bit-identical to
  a world with no exchange" and "no sizing consumer breaks, and none needs the
  effective figure."
- **Counter-evidence:** The field does not become user-configured by
  construction; it becomes *whatever the last legacy adaptive pass left in it*.
  A itself proves the pass persists its result indefinitely (addendum §4:
  "survives trader restarts indefinitely… no marker distinguishing 'user set
  this' from 'the last adaptive pass set this'"), and Member C states the
  consequence A and the tracer both dodge: "bots whose `budget_percentage` was
  already overwritten by the legacy adaptive pass in production cannot be
  un-overwritten by this design (their original user value is not recorded
  anywhere — UNVERIFIED whether any production bot is in that state)"
  (member-c §1.4e). Sizing reads exactly that field:
  `Bot.get_reserved_balance`, `backend/app/models/trading.py:315-319`. So on
  ship day, for every polluted bot, sizing keeps running on the *old
  rebalancer's* %, not the user's — permanently, unless someone guesses a
  restoration (e.g. resetting to `bot_rebalancer_target_pct`, which is itself a
  judgement call: the write-through at save time means target was the last
  user-intended value only if no adaptive pass ran after the last bot-form
  edit, and the bot form is a second, independent writer — see Attack 4).
  A verdict of "no breakage" that is silent on the state of the field every
  sizing consumer reads is not a trace result; it is an assumption.
- **Severity: FATAL. Verdict: FAILS** (as stated; survives only as "no sizing
  consumer breaks *for bots whose `budget_percentage` was never adaptive-written*,
  plus an owner-approved restoration rule for the rest").

## Attack 2 — Member C's sizing helper directly contradicts the tracer, and neither memo confronts it

- **Claim attacked** (consumer-trace T1 / §1): "Do not re-point
  `get_reserved_balance` (or any sizing read) at an effective-% field…
  Effective % lives in the display and in B2's gate allowance, nowhere else."
- **Counter-evidence:** Member C §1.4d mandates the opposite: "sizing must
  instead call one helper — `effective_budget_pct(bot, exchange_state)` — which
  returns the *configured* % when there are no open loans… and the derived %
  when there are," and requires "every current direct reader of
  `budget_percentage` on a sizing path… must route through that helper." That
  is precisely re-pointing sizing at the effective figure — under C's design a
  borrow *resizes the borrower's deals*, violating Louis's invariant verbatim.
  The tracer traces 28 consumers and never mentions that a sibling committee
  memo specifies a contradictory sizing architecture. The committee currently
  holds two mutually exclusive designs; the tracer's "Stays" verdicts for
  consumers #1–#8 are only true under the tracer's own (unstated) rejection
  of C §1.4d.
- **Severity: FATAL. Verdict: FAILS** (the tracer is incomplete as a committee
  document until it explicitly refutes or absorbs C §1.4d).

## Attack 3 — B1's remedy misses a fifth deal-count gate: the shadow/stream evaluator, which the tracer misclassifies as "Stays"

- **Claim attacked** (consumer-trace #19 and B1): shadow evaluator is a
  "read-only consumer of #17/#18's in-memory overweight flags… no % read of its
  own. Fixed automatically when B2 is fixed"; B1's remedy covers "all four
  sites" (#11–#14).
- **Counter-evidence:** `backend/app/market_stream/shadow_evaluator.py:206-207`
  independently reads the raw config max and suppresses new entries:
  `max_concurrent_deals = max(int(config.get("max_concurrent_deals", 1) or 1), 1)`
  / `if open_position_count >= max_concurrent_deals: return "bot has no capacity
  for a new position"` — *in addition to* the rebalancer-gate predicate two
  lines later (`:209`). Member C §2.2 lists this site explicitly as a pruning
  site; the tracer, which had C's territory in its cross-check set, dropped
  it. Under the tracer's B1 remedy as written, a borrowed slot is admitted by
  the funnel and still suppressed in the stream/shadow path. "All four sites"
  is five.
- **Severity: FATAL** (to B1's completeness claim). **Verdict: FAILS.**

## Attack 4 — A's defect framing is overstated for rebalancer participants: the bot form LOCKS `budget_percentage` for them

- **Claim attacked** (member-a addendum §2): "`budget_percentage`… is the bot's
  primary budget setting, directly editable by the user in the bot form… a
  budget % the user types into the bot edit form is silently replaced by the
  next rebalancer save and by the next adaptive pass."
- **Counter-evidence:** A cited only the >100% warning
  (`BotFormModal.tsx:475,486`). It missed the actual budget input:
  `frontend/src/pages/bots/components/BudgetSection.tsx:43-52` renders the
  field **read-only with a lock** when `rebalancerLocked`, captioned "Managed
  by Bot Budget Rebalancer", and `BotFormModal.tsx:437` passes
  `rebalancerLocked={formData.bot_rebalancer_enabled === true}`. For a
  participating bot — the only bots the adaptive pass can touch
  (`adaptive_budgets.py:225-238` requires `bot_rebalancer_enabled`) — the user
  *cannot* type a competing value into that form at all; the UI already treats
  the slider target (`bot_rebalancer_target_pct`) as the operative config and
  `budget_percentage` as the managed/live field. The defect framing survives
  only in narrower forms A did not state: (a) the value a user set *before*
  enrolling is destroyed by the first write-through with no record; (b) on
  opt-out, the leftover adaptive value silently becomes the user's standing
  budget; (c) non-form writers (API/import, Attack 7) can still set it. Those
  are real, but they are a data-loss-on-transition defect, not the
  "two owners fighting over one live field" picture the addendum paints. The
  distinction matters for the fix: if the field is already UI-designated as
  managed for participants, "give the rebalancer a runtime-only field" is a
  smaller, different change than the addendum's bottom line implies, and the
  redesign must decide what the form shows for participants post-exchange.
- **Severity: SERIOUS. Verdict: PARTIALLY STANDS.**

## Attack 5 — A and the tracer both missed the clone path: a polluted `budget_percentage` propagates cross-account with NO managed-bot skip

- **Claim attacked** (consumer-trace #26): bot-link sync "SKIPS it for
  rebalancer-managed bots… Stays"; (member-a addendum §1–2) the writer
  enumeration for both % fields.
- **Counter-evidence:** The skip exists in *sync*
  (`bot_link_service.py:282-300`) but not in *clone*:
  `clone_bot_to_account` copies `budget_percentage=source_bot.budget_percentage`
  unconditionally at `bot_link_service.py:186`, alongside the target at
  `:195-196` — and this clone is explicitly cross-account ("config twin of
  source_bot on target_account"). The Python CRUD clones do the same
  (`bot_crud_router.py:858,978`). So an adaptive-written live % on a source bot
  is stamped onto a brand-new bot on another account as its *initial configured
  budget*, where no rebalancer group may even exist to ever correct it. That
  is strictly worse than the in-place overwrite A flagged, it falsifies the
  tracer's #26 "Stays" (the row traced sync and stopped), and it interacts
  with Attack 1: even a perfect in-place restoration rule leaves the clones
  polluted.
- **Severity: SERIOUS. Verdict: FAILS** (tracer #26); **A's enumeration FAILS**
  on this path.

## Attack 6 — A's "max deals: clean, no rebalance-adjacent writes" misses sync/clone overwriting `strategy_config` itself

- **Claim attacked** (member-a addendum §3): "The only `strategy_config`
  rewrite on the bot update path is in the user's own bot edit route
  (`bot_crud_router.py:640-642`) — user-initiated, not rebalancing," and the
  headline "no rebalance code writes the configured value — clean."
- **Counter-evidence:** `BOT_SYNC_FIELDS` includes `"strategy_config"`
  (`bot_link_service.py:35-52`), and `sync_bot_config` copies every sync field
  onto linked siblings (`bot_link_service.py:~282-300`) — i.e. a manual sync
  from bot A **overwrites sibling B's `max_concurrent_deals`** (and every other
  strategy key) wholesale. `clone_bot_to_account` deep-copies it too
  (`:186` region, `strategy_config=_copy.deepcopy(...)`), and the Rust mirror
  writes `strategy_config = $4` in `backend-rs/src/routes/bots/sync_to_linked.rs:209`.
  Narrowly, none of these is "the adaptive pass" — but the addendum's ruling
  question was whether configured max is safe from non-owner writes, and the
  honest answer is: safe from the rebalancer, **not** safe from the link/sync
  machinery, which can move a configured max across bots (and accounts, via
  clone) without the sibling's owner editing anything. A's grep scoped itself
  to `services/rebalance/` + the rebalancer router and reported the narrow
  result as the general one.
- **Severity: SERIOUS. Verdict: PARTIALLY STANDS** (rebalancer-only claim
  stands; the "clean" verdict as written FAILS).

## Attack 7 — A's writer enumeration for `bot_rebalancer_target_pct` is incomplete (Rust CRUD + BotUpdate schema)

- **Claim attacked** (member-a addendum §1): "Its only writers in the backend
  are user-initiated: the rebalancer save itself…, a reset to 0.0…, and bot
  clone/link copies."
- **Counter-evidence:** The field is a directly editable field of the general
  bot-update contract: `BotUpdate.bot_rebalancer_target_pct`
  (`backend/app/bot_routers/schemas.py:48`), and the Rust update route
  persists a caller-supplied value (`backend-rs/src/routes/bots.rs:1879`
  `reb_target_v`, written at `:2013` `bot_rebalancer_target_pct = $12`).
  Rust sync also writes it (`sync_to_linked.rs:211,239`). All are arguably
  user-initiated, so the *defect* conclusion for this field is untouched — but
  an archaeology memo whose value is exhaustive writer enumeration missed the
  entire Rust CRUD surface for the very field it cleared. That undermines
  confidence in every other "only writers" claim in the addendum (see
  Attacks 5–6, where the misses were substantive).
- **Severity: MINOR. Verdict: PARTIALLY STANDS.**

## Attack 8 — The tracer missed the speculative bucket: a sizing consumer whose divisor is the summed configured max

- **Claim attacked** (consumer-trace §2/§4): "28 consumers traced… no sizing
  consumer breaks."
- **Counter-evidence:** `backend/app/services/speculative/speculative_bucket_service.py:291-296`:
  `max_concurrent_slots += int(cfg.get("max_concurrent_deals", 1) or 1)` over
  the bucket's bots, then `per_slot_budget_usd = available_usd / remaining_slots`.
  That is a *sizing* derivation (dollars per slot) built directly on configured
  max-deals, and it appears nowhere in the 28 rows. It creates a dilemma the
  tracer never poses: if the bucket keeps reading configured max, its per-slot
  budget disagrees with the exchange-adjusted reality it is budgeting for; if
  it is re-pointed at effective max, a borrow changes a sizing number —
  violating Louis's invariant through a door the tracer didn't know existed.
  Either way "28 consumers, complete" is false.
- **Severity: SERIOUS. Verdict: FAILS** (completeness claim).

## Attack 9 — T2's divisor list is incomplete: `build_effective_strategy_config` is a fourth split-divisor site

- **Claim attacked** (consumer-trace T2): the split-divisor trap is located at
  consumers #2, #7, #15.
- **Counter-evidence:** `backend/app/services/strategy_config.py:18-21`
  (`build_effective_strategy_config`) divides `base_order_percentage`,
  `safety_order_percentage`, and `max_btc_usage_percentage` by raw
  `max_concurrent_deals` whenever `split_budget_across_pairs` is on and
  auto-calculate is off — the config actually handed to strategy analysis.
  It is not among T2's sites, nor is its Rust mirror
  (`backend-rs/src/routes/positions.rs:2410-2422`). Any B1 implementation that
  changes "the" effective-max helper without an exhaustive divisor census
  risks exactly the back-door resize T2 warns about, at a site T2 didn't list.
  The trap section needed a grep for every division by a max-deals value; it
  enumerated three from memory of the sizing chain instead.
- **Severity: SERIOUS. Verdict: PARTIALLY STANDS** (trap is real; its site
  list FAILS as exhaustive).

## Attack 10 — B2's remedy has no arithmetic basis, and the basis it would need contradicts Member B

- **Claim attacked** (consumer-trace B2): "the gate's allowance becomes
  configured % + the % value of net borrowed slots (i.e. the derived
  effective %)."
- **Counter-evidence:** "% value of a borrowed slot" is never defined, and the
  two candidate definitions diverge. (a) *Configured slice*: Member B §2
  defines `s_i = p_i / m_i` and settles the ledger in configured slices only
  (B §3, §8). But the gate's actual-% is computed from *deployed dollars*:
  `bot_overweight_actual_pct = utilization × budget_percentage/100`
  (`rebalancer_gates.py:163-174`) with utilization = deployed ÷ reserved
  (`position_quote.py:25-80`) — i.e. actual deployed ÷ aggregate. A borrowed
  deal deploys at the borrower's *current* floating size `d_i(t)` (B
  Invariant 2; B §9 shows sizes drift from configured slices and, under
  reading (i), shares simply fall out). Whenever `d_i(t)` exceeds the
  configured slice — profit-grown account, split-mode divisor effects, SO
  ladder — the configured-slice allowance under-covers the legitimate
  deployment and B2's break recurs, just later. (b) *Current size*: pricing
  the allowance at `d_i(t)` requires the gate to fetch the aggregate and
  current per-deal size at gate time and target a floating % — reintroducing
  exactly the %-targeting loop Louis's model forbids, and contradicting B's
  "reported, never settled in" rule for `σ_i(t)` (B §2). The tracer and B do
  **not** agree on what the % value of a borrowed slot is; the tracer borrowed
  B's vocabulary without B's definition, and B's definition doesn't fix the
  gate. B2 as written is a remedy sketch, not a remedy.
- **Severity: SERIOUS. Verdict: FAILS** (as a specified remedy; the B2
  *breakage* diagnosis itself stands).

## Attack 11 — The tracer waves through the very defect A flagged: rebalancer save row #24

- **Claim attacked** (consumer-trace #24): rebalancer save "Stays (as
  config)… the user editing sliders is the one writer allowed to move
  configured %. The redesign removes the adaptive write-through's second
  owner, not the user's."
- **Counter-evidence:** The save's write-through (`bot_rebalancer_router.py:235`,
  `bot.budget_percentage = slot.target_pct`) is one of the two writes A's
  addendum brands the DEFECT, and Member C §1.3 rules the same write defective
  ("the PUT must write only rebalancer config fields… and never
  `budget_percentage`") — because it destroys the independently-set bot-form
  value (real for any bot edited before enrolment, Attack 4). The tracer
  reclassifies it as benign user action without engaging either argument.
  Committee documents cannot simultaneously hold "write-through is the defect
  to fix" (A, C) and "write-through stays" (tracer #24). One of them must be
  withdrawn before Louis relies on either.
- **Severity: SERIOUS. Verdict: FAILS** (internal committee contradiction,
  unflagged by both memos).

## Attack 12 — A's production-stack section overclaims: it never established which stack enforces deal-open, and never traced paper bots' enforcement

- **Claim attacked** (member-a §1.6, divergence rows 2 & 7): "all *movement*
  (PUT write-through + adaptive pass) is Python" and the enforcement analysis
  rests on the three Python sites (§3.1).
- **Counter-evidence:** A grepped Rust for "adaptive" and stopped. It did not
  check the Rust signal engine's deal-open path, which contains its own
  soft-ceiling and buy-decision mirrors reading the same configured max
  (`backend-rs/src/engine/signal/soft_ceiling.rs:45-49,176`;
  `buy_decision.rs:275`; `buy_budget.rs:62-90`) — the tracer at least flags
  these as "parity-bound" (#27), and Member C §3.1 marks the Rust engine's
  live role **UNVERIFIED**. A's §1.6 caveat covers only the GET route; its
  flat "runs in the Python trader process" framing invites the committee to
  design B1's remedy for Python only. Likewise, neither memo traces how
  *paper* bots hit the count gates: the tracer's paper row (#10) covers only
  the aggregate mirror (`paper_trading_client.py:840-895`), and A is silent —
  yet paper accounts are where Louis's verification happens and where an
  exchange pilot would first run. Divergence row 7 ("loan cannot create deal
  #max+1") is asserted from Python sites while A itself labels it UNVERIFIED
  inference (§7); with the Rust mirrors unexamined, the row should carry that
  label in the table, not only in the appendix.
- **Severity: SERIOUS. Verdict: PARTIALLY STANDS.**

## Attack 13 — O1 is not an owner call; the gate settles it

- **Claim attacked** (consumer-trace O1): which derived % the UI leads with is
  "pure display. No math depends on the choice."
- **Counter-evidence:** By the tracer's own B2, the slot-derived effective %
  becomes a *gate allowance* — math does depend on that number, and Louis's
  legibility requirement (the tick must show its work; B §3) means the
  headline number a user sees must be the number the gate enforces, or the UI
  will display one allowance while the scanner enforces another — the exact
  two-effective-numbers confusion A §4 documents as today's defect. The
  committee can and should settle this itself: lead with the gate basis
  (slot-derived), demote soft-block. Only the *caption wording* is owner
  taste. Escalating the whole question wastes an owner decision on an
  engineering-consistency answer.
- **Severity: MINOR. Verdict: FAILS** (as an owner call).

## Attack 14 — O2 is half engineering, and the engineering half contradicts the tracer's own B2

- **Claim attacked** (consumer-trace O2): grid/bull-flag participation is an
  owner call; recommendation to exclude both in v1.
- **Counter-evidence:** Bull-flag bots are *already inside* the overweight-gate
  system despite adaptive exclusion: `bull_flag_processor.py:~355-380` applies
  the bot-level gate against target + tolerance (tracer #18, "breaks first and
  hardest"). So "exclude bull-flag from the exchange" does **not** exclude it
  from B2's remedy scope — the gate basis unification must touch that path
  regardless, which is a committee-settleable code fact, not owner appetite.
  Grid is the reverse: grid bots are exempt from the gate
  (`scannable_pairs.py:411`) and excluded from the pass
  (`adaptive_budgets.py:177,235`), and — a gap in *both* memos — no memo traced
  grid sizing at all (`grid_trading_service.py` contains no
  `budget_percentage`/`get_reserved_balance` read; grid sizing lives
  elsewhere and was never located). Recommending an owner decision about grid
  participation before anyone has traced how a grid bot sizes a deal is
  premature. What remains genuinely owner's is only the product question
  "should these bot types ever borrow" — after the committee states the cost.
- **Severity: SERIOUS. Verdict: PARTIALLY STANDS.**

## Attack 15 — O3 is settled by the invariant the committee already accepted

- **Claim attacked** (consumer-trace O3): dynamic max's survival is "genuinely
  his call because it is a product feature decision."
- **Counter-evidence:** Under Louis's ruling, enforcement-mode dynamic max has
  nothing lawful left to scale: it operates by scaling targets inside the
  %-engine (tracer #25), its suggest-only default already makes enforcement
  opt-in (`trading.py:423-438` per A §1.4), and Member C §6.7 already specifies
  the only invariant-compatible form (in-memory scaling of the configured
  basis, never a write). The committee can settle: enforcement retires with
  the adaptive pass; the stress/status computation may persist as display.
  The only residue for Louis is whether he *likes seeing* the stress signal —
  a display preference that blocks nothing. Listing O3 beside genuine owner
  decisions dilutes the ones that matter (e.g. Attack 1's restoration rule,
  which the tracer never escalated at all — the one new owner call this trace
  actually owed Louis).
- **Severity: MINOR. Verdict: FAILS** (as an owner call).

---

## Surviving attacks — required changes before the owner relies on these memos

1. **(Attack 1, FATAL)** Consumer-trace §1/§4 must be reworded and a migration
   item added: state that sizing stays on `budget_percentage` *as it stands*,
   inventory whether production bots carry adaptive-written values, and put
   the restoration rule (reset to target? leave? per-bot owner review?) to
   Louis as an explicit owner call — it is the trace's missing O-item.
2. **(Attack 2, FATAL)** The committee must resolve C §1.4d vs tracer T1 in
   writing: either C's `effective_budget_pct` sizing helper is withdrawn, or
   the tracer's "no sizing consumer" verdict is. Both cannot stand.
3. **(Attack 3, FATAL)** B1's remedy must list five admission sites, adding
   `shadow_evaluator.py:206-207`, and row #19 must be reclassified from
   "Stays" to BREAKS (B1).
4. **(Attack 10, SERIOUS)** B2's remedy must name its arithmetic: configured
   slice (B §2) or current size, with the under-coverage case (deployed >
   configured slice) worked numerically; if neither works, the remedy must
   change form (e.g. gate exemption for deployment attributable to open
   borrowed slots, counted in deals, not %).
5. **(Attacks 5, 6, 8, 9, SERIOUS)** The consumer census must be redone by grep,
   not by chain-of-custody memory: add the clone paths
   (`bot_link_service.py:186`; `bot_crud_router.py:858,978`), sync's
   `strategy_config` propagation, the speculative bucket
   (`speculative_bucket_service.py:291-296`), and
   `build_effective_strategy_config` (`strategy_config.py:18-21`) + its Rust
   mirror, each with an explicit verdict.
6. **(Attack 4, SERIOUS)** A's addendum must incorporate the
   `BudgetSection.tsx:43-52` rebalancer lock and restate the defect in its
   surviving forms (pre-enrolment value destruction, opt-out leftover,
   non-form writers) — the fix's scope depends on which form is being fixed.
7. **(Attack 11, SERIOUS)** Reconcile tracer #24 with A/C on the PUT
   write-through: one committee position, stated once.
8. **(Attack 12, SERIOUS)** A §1.6 and divergence row 7 must carry the
   Rust-engine UNVERIFIED label in-line, and a paper-bot enforcement trace
   must be added before B1's remedy is costed.
9. **(Attacks 13–15)** O1–O3 should be demoted from owner calls to committee
   decisions (with reasons recorded), and replaced on the owner list by the
   Attack 1 restoration question.
