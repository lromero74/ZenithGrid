# FINAL SYNTHESIS — Trade Holds, Learning, Calendars, Coverage Loss, Seasoning

**Status:** the committee's final say on the whole design program
(decision 20's scope: everything discussed and not yet implemented).
One integrated plan, not a stack of summaries. Where the corpus
conflicts, §1 states the resolution and which document yields.
Design only; no code was changed by any part of this process.

**Inputs reconciled:** DECISIONS.md 1–20; round-1 SYNTHESIS;
round2-synthesis (decision 12 settled); round3-synthesis (12-R);
holiday-calendar-mechanism; auto-release-confidence; coverage-loss
members A/B/C; adversarial reviews (user side, engine side);
simulations S0–S8; coverage-loss-seasoning-review.

---

## 1. The one architecture

Everything in this program hangs off **one canonical coverage
evaluation, three bases, and one event log.** Most of the corpus's
internal conflicts dissolve once those three sentences are fixed.

### 1.1 One canonical evaluation

There is exactly one coverage evaluation, used by the report, the
items list, the detector, and the window-open test: the report-path
inputs (snapshot balance + projected income), **after** the §3 math
fixes land — flow-segmented, payment-adjusted, with projections
derived from the income flow's own history rather than from the
balance. The goal-snapshot path (realized-profit income, no balance
input, `goal_snapshot_service.py:263`) never feeds state diffs; it
either adopts the canonical inputs or stays a display aggregate.
This adopts decision 15c's rule and resolves the corpus's
load-bearing contradiction:

- **Member B §0 ("live balance") yields to Member C §3 (snapshot
  inputs).** Engine adversarial §1 verified no caller evaluates
  coverage on a live balance; B's named basis does not exist in the
  codebase. The canonical basis is C's — snapshot balance + the
  report path's income derivation, as fixed in §3.
- **Evaluations are account-level, not per-goal** (engine §9).
  Two goals bound to one account evaluate once against the full
  account; a payment matched in one goal is attributed in the
  account evaluation, so it can never appear as another goal's
  unexplained drawdown, and no two state rows claim the same
  dollars. State stays keyed per (item, account); the *evaluation*
  is per account.
- **Vintage discipline is part of the evaluation, not an
  afterthought** (engine §§1–4): balance snapshots become
  append-only and immutable (no in-place overwrite —
  `account_snapshot_service.py:194` is fixed); every evaluation
  records its input vintage; the payment add-back fires only
  against a balance vintage known to pre-date the payment
  (the `snapshot_created_at` guard the report's accounting section
  already uses, `report_data_gathering.py:45–54`); unmatched
  transfer rows and unmatched balance moves are **carried forward**
  as pending causes/effects across detector intervals, so a cause
  and its effect landing in different intervals still meet (engine
  §3's Friday case); and no external/diffuse flip is declared until
  transfer visibility has had its chance — a snapshot-first drop is
  held as *pending attribution* until the next sync or one detector
  cycle, whichever is first, so the matcher can clear it before
  anyone is told (engine §4). Member A's two-evaluation
  confirmation gate (decision 15c) is **not** adopted as a blanket
  gate — adversarial-user Challenge 2 priced it at up to ~48h of
  standing silence, against Louis's priority principle. The
  pending-attribution hold above is narrower: it delays only the
  flips a pending transfer could still explain, and only until
  that transfer's visibility resolves. Everything else notifies at
  first detection (§5, ruling item 5).

### 1.2 Three bases (from the seasoning review, adopted whole)

1. **Live basis — safety.** The trader's budget path, the hold
   subtraction, Member B's clamp. Real funds, unseasoned, always.
   No code that sizes, clamps, or gates a trade ever reads a
   seasoned or snapshot figure.
2. **Event basis — the record.** Detection, cause classification,
   audit events, notification. Fires on real observed outflows at
   sync latency. The item's **status of record** lives here and
   flips immediately; nothing is ever left standing on stale math.
3. **Planning basis — verdicts.** What the report prints as an
   item's standing coverage, and the covered test at window open.
   This is the basis §3's fixes make honest, and the only basis
   seasoning (§2) is allowed to touch.

### 1.3 One event log

Decision 9's append-only log (`reporting.trade_lock_events`, with
Member C's `detail` JSON column) carries everything: hold
engagements/releases, the 12-R settlement events, the auto-release
band events, coverage flips (with a `basis` field:
`event` | `seasoned`), calendar changes, proposal transitions.
One log, one writer discipline (Python writes state and events;
Rust reads both as plain data and never diffs — Member C §2.2,
round-2 doctrine).

### 1.4 The feature set, as one design

- **Trade holds (decisions 1–11, 7b, 9b).** "Hold from trading,"
  never "reserve." Arm is user config with provenance, excluded
  from link-group sync, bound explicitly to the account the report
  ran against (goals with no bound account are ineligible).
  Armed ≠ holding: the hold engages inside the window only if the
  item is covered at window open **on the planning basis** (§2.4),
  for the covered portion (decision 2), snapshotted and frozen for
  the window. Windows are per-side business days (default 3/3,
  global default + per-item override) over the account's locale
  calendar (§1.5). Enforcement is subtractive inside
  `calculate_market_budget` before per-bot percentages — **in the
  function, not via a flag** (engine §7: five other consumers call
  it independently; only the in-function placement makes "all
  inherit it" true) — with the aggregate clamped at zero and the
  `_shared.py:506–510` full-raw-balance fallback closed **for
  zeros arising from holds** (the closure is scoped to hold-zeros;
  the pre-existing unfloored existing-deal branch at
  `_shared.py:~407` is a separate fix item in §3, not silently
  swept into this one). Sells/exits/stop-losses never gate. DCA
  safety orders **do** gate (decision 1), and gated deals carry
  the decision-9b badge. Percent-of-income items are eligible on
  their window-open projected snapshot (decision 7); items
  carrying the explicit reinvestment flag are exempt (decision
  7b). Fail open, loudly, on stale or erroring coverage data.
  Expenses only in v1; savings targets keep their planning
  earmark and stay out of holds — but they are full citizens of
  the coverage-loss design (§1.6), where their basis is the
  balance pool.
- **Windows, calendar-true (12-R, amending 3/4/10).** (a) baseline
  anchor ± N. (b) nominal date on a weekend/holiday **and**
  shift rule of default provenance → the window spans both
  candidate pull dates; user-set or learned-accepted anchors are
  never widened. (c) any holiday inside a side's span (after side
  measured through a +2bd posting horizon) extends that side by
  1bd. (d) settlement-aware release (§1.4 next). (e) scope as
  settled, subject to ruling item 2.
- **Settlement and release (12-R(d) as narrowed by the
  auto-release policy).** Release at window end only if settled:
  confirmed hint, manual release (any time, unchanged), or an
  observed posted match **inside the exact-signature band** — all
  five conditions (exact-to-the-cent amount; ≥2 prior
  user-confirmed occurrences and 0 rejected pairings; posting on
  the expected pull date or the first business day after; unique
  pairing both ways; observable channel). The band, not the 11c
  percentage, is the gate. Auto-release never marks paid (state:
  `released-unconfirmed`), never teaches the matcher, never
  releases before window end. Unsettled occurrences on observable
  channels extend 1bd at a time to a +2bd cap, then release loudly
  flagged "released without a confirmed payment." A post-release
  Reject suspends that item's band eligibility until re-earned.
  Round 3's sentence "the tail never releases on inference" is
  struck; the auto-release memo's replacement sentence is the
  record.
- **Payment hints (11/11b/11c).** Amount+date matching against
  visible outflows (cardspend is the precise source; the 10e probe
  settled that no merchant data exists — 8 fields, nothing more).
  Hint shows the amount difference when drifted and the real
  computed confidence (11c). Confirm attests (marks paid, may
  early-release, teaches the baseline); Reject kills that pairing
  permanently. Nothing acts on inference alone; tolerance widens
  offers, never assumptions.
- **Learning and proposals (decision 12, as settled in round 2).**
  Config governs until acceptance; predictions display-only.
  Per-facet evidence bars (shift: 2 agreeing informative
  observations, 0 contradictions, same condition class; cadence:
  3 consistent intervals under the series-level test on
  de-shifted dates; +1 when correcting a user-set value;
  cadence materiality ≥1 day). Contradiction machinery with no
  time decay (1 suspends, 2 consecutive in a new direction retire
  and reseed). Provenance (user-set / default / learned-accepted)
  stored and displayed on every learnable field, one-tap revert,
  per-item reset. Three data homes: config on `ExpenseItem`;
  append-only `expense_payment_observations` (confirm AND reject,
  with snapshots — transfer sync upserts in place, so snapshots
  are mandatory); learned profiles per (item, account), single
  Python writer. Proposals: own table, config snapshot at
  generation, compare-and-swap accept, supersede-on-any-config-
  change, `edited` first-class, one open proposal per item,
  controls only in the items list; the report shows display-only
  prediction + a baked "suggestion pending" pointer. Backfill
  ships last and demoted: per-row offers only, `source=
  'backfill_hint'`, never sufficient alone for any bar.
  Withdrawal series out of v1. Honesty rails stand (observation
  language, evidence-as-confidence for proposals, full record
  shown, matcher-bias disclosure, fatigue rules).
- **Disclosure (14/14b).** The arm-time statement on every surface
  where the switch lives (add-item flow, items list, report
  frame), short form standing on armed rows: the payment is
  recognized by amount and timing because Coinbase's API data
  carries no merchant names — a fact about the data, blame in no
  direction — so covered funds are hands-off and the account's
  debit card is not for everyday spending. Plus Member A's
  arm-time clause (a withdrawal can leave an item uncovered; you
  will be told which items and why; paying a covered bill itself
  never counts against you). The second clause from
  adversarial-user Challenge 6 is ruling item 7.

### 1.5 Calendars (13/13b + mechanism memo, adopted as designed)

PostgreSQL tables are the only runtime calendar truth; both stacks
implement one small `is_business_day` over identical rows, so
parity is structural. A Python generator materializes the tables
from python-holidays (MIT, ~250 locales) plus the holiday-cn
overlay for China's make-up workdays; a bundled baseline
(year−1…year+2) ships with the app; a weekly refresh pulls from
machine-readable sources when the host has network; no AI anywhere
in the loop. Nager.Date is disqualified on its own data (AE absent,
CN 6 entries, RU missing Jan 8). One calendar binds per account
(user profile holds the default: US, tracking ON); set-level
holiday selection plus a per-date override layer that survives
refreshes; no per-item calendar. The calendar governs window math
**and** learning classification. Mid-stream changes never shorten
an engaged hold, stale-mark learned facets, and supersede pending
proposals via their calendar-keyed snapshots. Past a locale's
coverage end, unknown weekdays count as non-business (over-hold,
the cheap direction), holds are never refused, and staleness is
flagged in the audit log and shown to the user.

### 1.6 Coverage loss (15/15b/15c/15d, as corrected by both
adversarial reviews)

- **State.** Member C's `reporting.expense_coverage_state`, one
  row per (item, account): status, covered amount, **basis**
  (`income` | `balance_reserve`), the exact input vintage, config
  fingerprint — extended per §2.5 with the seasoned columns.
  Single Python writer (a detector service in the trader
  process); Rust reads, never diffs.
- **Detection.** Three triggers (Member B §1.3): the trader-path
  clamp (arithmetic, immediate, not detection); flip evaluation on
  transfer-sync insertion of a `WITHDRAWAL_TYPES` row (≤24h,
  names the cause); the daily snapshot as backstop for non-outflow
  causes (trading losses). Plus Member C's synchronous run on
  manual transfer entry and on config writes. Reports are pure
  reads and never trigger evaluation (15c).
- **Genuineness.** A flip is a coverage-loss event **iff it
  appears in the payment-adjusted run** (Member B §5.2): matched
  covered payments added back (under the §1.1 vintage guard),
  the matched occurrence marked settled and removed, projection
  derived from the adjusted balance by the same formula. Raw-run-
  only flips are artifacts: no event, no notification, no state
  change. Attribution reuses the settled matcher (11b tolerance +
  window + unique pairing); an ambiguous outflow adjusts nothing.
  Basis separation holds inside the rule: stock-basis items
  (savings targets) are judged on real capital, flow-basis items
  (expenses) on the adjusted projection (15b(ii)).
- **Classification before declaration** (Member C §4): the
  interval is classified first — `item_payment`,
  `external_withdrawal` (≥80% of the delta from identifiable
  transfer rows), `diffuse` (cardspend aggregate + a labeled
  trading/valuation residual), `config_change` (recorded, not
  pushed) — with §1.1's carry-forward so classification survives
  interval boundaries. Cascades carry `proximate_cause =
  'gated_by_savings_gap'` and are grouped under the savings
  target in presentation: one cause, stated once.
- **The `item_payment` correction (adversarial-user Challenge 1 —
  the package's most important self-correction).** Member C's
  "never push" table entry is **rejected as written**. It was
  true only of the segmented math, not of the waterfall that
  exists; the simulations proved a covered payment produces real,
  basis-test-positive losses on neighbours (S3, S2a). The rule
  that ships: an `item_payment` interval that also produces
  basis-test losses on other items **is pushed**, in Member A's
  Rule-3 shape — the notice leads with the payment ("Rent was
  paid — that's the $2,500 withdrawal") and attaches the alarm
  only to the real loss. §3's segmentation fix is what retires
  this class over time; until a given loss class is actually
  fixed in the math, its notices fire. The classifier may never
  be used to suppress a loss the system's own math still
  produces.
- **Mid-window.** Member B's rule, unamended by any review:
  snapshot frozen; effective subtraction `min(H, free)`, free
  clamped at 0; never releases early on underfunding; re-binds
  automatically if funds return inside the window;
  `hold_underfunded` / `hold_refunded` events; the notification
  says the true thing (the hold cannot un-withdraw).
- **Re-coverage.** Automatic, symmetric in state, asymmetric in
  volume: `coverage_regained` is audit-logged and announced
  quietly in-app, appended to any standing notice; a window that
  opened while uncovered stays missed (round 1); arms never need
  re-arming because they never disarmed.
- **The arm never flips.** What turns off is the covered *claim*,
  not the user's switch (Members A §2, C §6.1). The row shows
  three facts separately — Armed / Covered / Holding — with date
  and cause on a flip ("Armed — not covered since Dec 18 — the
  Dec 18 withdrawal of $1,200 left this item $340 short"). The
  rendered presentation of the switch itself is ruling item 4.
- **The picker is rejected** (Members A §6, C §9; adversarial-user
  Challenge 5 upholds the rejection on the interim-state argument
  alone: a pending picker violates 15(ii) while it waits). The
  "list order IS your selection" comfort is **struck as
  unverified** for never-reordered lists, and flip notices for
  such lists must not lean on it. Flip-time agency in the shipped
  design is: dismiss, or reorder for the next evaluation. That
  cost goes to Louis as ruling item 3, not assumed.
- **Surfaces.** The baked report is never rewritten; decision 8's
  live frame carries the banner — **but keyed to event-basis
  flips whose `occurred_at` postdates generation, never to a
  numeric diff against the baked numbers** (engine §10: the
  report is baked on a different basis, and a basis difference
  must not be presented as a world change). The next generated
  report bakes the flip history inside the period. The causing
  withdrawal's own row on the Transfers page carries its
  consequence permanently. Manual transfer entry shows the
  consequence in the same response — the only honest
  pre-commit surface, since real withdrawals happen at Coinbase
  where we cannot speak.

---

## 2. Seasoning — the committee's final position

**Position: seasoning SHIPS, in the review's wrapped form, with
two additions this synthesis makes on the S8 evidence — a
tightened shock-break trigger and flow netting. It does not ship
flat, and it does not ship alone.**

The review (adopt-with-modifications: planning basis only, shock
break, immediate event-basis flip) and the simulations (a latency
trade, not a correctness fix) are not in conflict once each is
read at its own scope. The review designed *where* seasoning may
bind; S8 measured *what it costs* where it binds. The synthesis
prices each S8 harm against the review's mitigations, one by one:

**S8c — the emergency price (29 days of healthy print against
$600 real; free_balance overstated by $4,904.88; decision 15's
notice arriving day 31). ANSWERED by the three-basis split plus
the shock break — with the trigger tightened here.** The split
means the *notice* was never delayed: detection, classification,
and the status of record flip on the event basis at sync latency,
and the live basis (trader clamp, hold subtraction) never sees a
seasoned figure, so no trade is ever sized on the phantom $5,504.
What seasoning delays is only the planning verdict. The shock
break then collapses even that: the review's trigger ("outflows
that zero an armed item's unseasoned coverage, or drop free
balance below engaged holds") is tightened to the scale the
review itself proposed — **an outflow larger than an armed
item's covered amount collapses that item's seasoned basis to
live immediately.** S8c's $5,400 outflow exceeds every covered
amount on its list, so every item collapses on day 1–2 and the
29-day healthy print never happens. The honest residue: an
outflow *just under* an item's covered amount still seasons for
that item — bounded by the item's own size, disclosed on the
item, and the event-basis notice has already told the user the
money left. That residue is accepted; it is the price of the
damping Louis asked to test, and it is now a bounded price
instead of an unbounded one.

**S8cR — the refill phantom (money back day 10; the display
shows the emergency on days 31–39 anyway). NOT answered by the
review. Closed here by flow netting.** New rule: **offsetting
flows pair.** When an inflow restores funds within one maximum
period of a prior outflow, the two are paired as tranches and
their *net* is what seasons — a fully offsetting pair nets to
zero and neither leg ever enters the seasoned basis separately,
so no phantom emergency matures. Pairing is conservative: it
requires the inflow to post after the outflow, within the
window, and to match the outflow's amount within the 11b-style
tolerance; ambiguous pairings (two candidate outflows, partial
offsets beyond a clean remainder) net only the unambiguous
portion or not at all, and every pairing is recorded in the
audit log so the basis stays reproducible. A partial refill nets
partially; the remainder seasons normally. With netting, S8cR's
days 31–39 print never occurs, and S8a's replay loses its
largest single step (the rent/withdrawal legs that reverse).

**S8a — the deferred replay (days 31–34 walk S7's outputs in
sequence, a month later, detached from their causes). PARTLY
answered; the remainder is fixed elsewhere in this plan, and
what still remains is disclosed.** Three layers: (1) netting
removes the reversing legs. (2) The replay's *artifacts* — the
Grid-B income inversion, the earmark re-pricing — are not
seasoning's to fix and are not left standing: §3 fixes the
projection formula and segments the flows in the canonical
evaluation itself, so what matures on day 31 is the *fixed*
math's verdict on a real flow, not the indicted math's artifact.
(3) The detachment from cause is a copy obligation, adopted from
the review §4 and strengthened: **every seasoned-basis flip
notice names the flow that aged in** ("the $700 withdrawal of
Dec 19 now counts against Groceries"), with each item's own
effective date. What genuinely remains after all three: real,
non-reversing flows still land one period late, all at once.
That is the definition of the instrument Louis proposed; it is
accepted and disclosed on every surface that prints a seasoned
figure ("coverage on seasoned figures — deposits and withdrawals
count after one billing period").

**S8e — the dual-balance display (a mixed list prices different
items off different months of the account's life, days 15–49 in
the fixture). NOT closed by any mechanism; accepted and
disclosed, because it is 19b itself.** Louis specified per-item
periods; a biweekly item *must* judge sooner than a monthly one,
or 19b means nothing. The mitigation is presentational honesty:
each item's row carries its basis and its seasoned vintage date
(the state model's `seasoned_vintage_date`, §2.5 of the review),
so the two balances on one screen are labeled as what they are
rather than presented as one number. The committee does not
pretend this away; it is recorded as a known, accepted property
of the owner's own refinement, surfaced rather than hidden.

**S8b — trend delay (erosion declared month 4 instead of month
3). Accepted, bounded, and not seasoning's job to cure.** Nothing
is permanently masked; the bases converge exactly once flows
stop. The trend verdict proper belongs to decision 18(iii)'s own
object (§4, Phase 7), which runs on the event basis and is not
seasoned — seasoning delays the *planning* picture of erosion by
one period per item, and the trend object is where "you're
working with less" is actually said.

**S8d — the deposit that stays (30 days of understated
coverage, then one clean step that holds). Accepted as the
instrument's best case** — the cheap direction under Louis's
asymmetry, and the one place seasoning is unambiguously
well-behaved.

**What seasoning is not** (the review's mapping stands and is
adopted): it supplies 18(iv) wholly in effect (indicated →
drawable on a per-item clock; aging as the implementable proxy
for the gains-landing event). It serves 18(i) partly (damping
only — the formula fix and scheduled-withdrawal netting are
separate owed items, §3/§4). It serves 18(iii) partly (a
persistence gate, not the trend verdict; sub-monthly horizons are
shorter than 18(iii)'s floor, which is exactly why the trend
object is separate). It does **not** supply 18(ii) at all —
seasoning ages dollars, it does not attribute them; Member B's
payment-adjusted evaluation remains the precise instrument for
15b, and the realized-gains ledger remains a separate build item.
Seasoning never substitutes for the adjusted run, the formula
fix, or segmentation.

**State model** (review §5, adopted): C's table extended, not
replaced — dual `status` / `seasoned_status` and covered amounts
per row, per-item seasoned vintage columns, `seasoning_period_
days`, `drawable` + `seasoning_completes_at`; events gain a
`basis` field; the shock break records `proximate_cause =
'seasoning_collapse'`; netting pairings are audit facts.
Prerequisites are hard, not advisory: immutable balance vintages
(Phase 0) and the adjusted evaluation (Phase 5) land **before**
seasoning (Phase 6). A cadence change restarts that item's
seasoning clock; learned cadence governs only once accepted
(decision 12's config-governs rule). Tranches freeze when they
age in, so the transfer sync's in-place amount revisions cannot
retroactively rewrite an aged tranche (S8 closing's inheritance
warning).

---

## 3. The waterfall: what gets FIXED, not merely detected

Engine adversarial §5 is upheld in full: the member package as
written detected the cliff and the negative reservation and fixed
neither, leaving every false loss printed in every report — on
15b's own terms arguably worse than today, because the design
would have classified them as artifacts and stayed silent. This
synthesis answers it with a fix list that is part of the build,
sequenced in §4. **Detection without fixing is not the plan.**

**Fixed in the math (canonical evaluation, both stacks, parity
tests mandatory):**

- **F1 — Negative reservation.** `dynamic_reserved` is clamped
  at ≥ 0 (`expense_service.py:555`'s unclamped `min()` produced
  −$1,100.00 in S4b). A negative covered amount can never be
  stored, printed, or fed to copy. (Also closes C's state row
  inheriting a negative `covered_amount`.)
- **F2 — The one-cent cliff and the lying 100.0%.** Two parts.
  (a) A gapped savings target never displays 100.0%: the
  `:595–598` rounding that prints 100.0% for a 99.9987% target
  with a real gap is fixed to show the true figure and the gap.
  (b) The hard cascade (`:601–610`: any `capital_gap > 0`
  blocks the entire tail at 0%) is replaced: items below a
  gapped target are **gated, not zeroed** — each still receives
  its own income-basis verdict, displayed alongside the gate, so
  the report shows "blocked by Buffer's gap — would be covered
  on income" instead of a flat false 0%. The gate still governs
  what a hold may claim (the reservation's priority is real);
  what ends is the printed falsehood that seven items lost
  everything over one cent. The exact gated-status semantics are
  pinned by failing tests written from S5b/S5c before the change
  (decision 17).
- **F3 — Earmark re-pricing / flow segmentation.** The sims'
  closing specification (§§1–5 of coverage-simulations.md) is
  adopted as the canonical evaluation's contract: flows stay
  distinct (payment, deposit, trading profit, snapshot are
  different events with different timestamps); **a settled
  occurrence's payment is debited to its own item's allocation
  and is invisible to other items' evaluations** — the
  payment-adjusted run of Member B §5.2 stops being a
  detector-only shadow and becomes the evaluation the report and
  the list also print. This is the fix that retires S2a/S3's
  false losses at the source rather than explaining them
  forever. Every input carries its vintage; snapshot rows are
  immutable (Phase 0).
- **F4 — The balance-derived income inversion.** Projected
  income is derived from the income flow's own history
  (realized-profit run-rate), never from a balance denominator:
  `daily_rate = (profit/30) / balance` (`report_data_service.
  py:78`) and the report caller's income÷balance return
  derivation (`report_goal_progress.py:352–358`) are replaced,
  killing the Grid-B inversion (a deposit lowering income; a
  payment raising it; the 781,256% return) and S6d's
  deposit-raises-the-requirement paradox. Known upcoming
  outflows — every armed item's scheduled debits — are netted
  against the projection (decision 18(i)'s scheduled-withdrawal
  clause, which no prior document represented). Headline
  `coverage_pct` / `shortfall` are recomputed so balance-side
  events are no longer invisible in the summary a user watches
  (weakness #3), with the composition disclosed.
- **F5 — The label instability at the zero boundary.** The
  `account_balance > 0` branch discontinuity (`:601`; S6b: $1
  of balance flips seven items between vocabularies; S4b's
  `uncovered`-not-`blocked` at negative balances) is removed:
  one status vocabulary across the boundary, defined by tests
  from S4b/S6a/S6b.
- **F6 — The priority veto (S6e).** `has_uncovered_expense_above`
  zeroing a savings target's reservation (`:553`) even when the
  balance plainly covers it is re-examined as part of F2's gated
  semantics: a target's reservation is a balance-basis fact and
  is reported as one; the income-side failure above it gates
  claims in priority order but does not erase the reservation
  from the record. (If the build's tests show a case where the
  veto is load-bearing, it comes back to the committee with the
  case — it does not survive by default.)
- **F7 — The `_shared.py` survivals (engine §7).** The fallback
  closure is scoped to hold-arising zeros as in §1.4; the
  unfloored existing-deal branch (`per_position_budget −
  total_in_positions` when `max_quote_allowed` is unset) is
  floored as its own named fix, pre-existing and not
  hold-caused, recorded so no one claims the clamp made
  negative budgets impossible.

**Detection-only, by design (and honestly labeled as such):**
diffuse drawdown decomposition; the in-place sync amount
revisions (frozen tranches mitigate; the sync itself is
Coinbase's behavior); posting lag and settlement timing (12-R
prices it; nothing detects it away); the residual in-band
auto-release coincidence (shrunk, audited, self-suspending —
accepted in the auto-release policy, not fixed).

**Decision 18's remaining objects** (not seasoning, not
detection): the realized-gains ledger (18(ii)) and the rolling
trend aggregate — one row per account per month carrying
realized gains, covered outflows, and net — from which the
18(iii) verdict ("you're working with less") is computed
(18(iii)). Both are build items (Phase 7), specified here so
the record never again mistakes C's `basis` enum for
segmentation: `basis` records which pool an item was charged
against, never the provenance of the dollars.

---

## 4. Build phasing

Decision 17's standards apply to **every** phase, without
exception: failing tests first (red before green); test-heavy,
smoke tests where possible; non-masking tests (a test that
cannot fail, swallows errors, or mocks away the behavior under
test does not count); no live calls to rate-limited externals
in tests (mock them); complete coverage of new code. On top of
the repo's standing gates: zero failures, zero warnings on the
final SHA, `select_tests.py --run`, ponytail review, feature
branches only, per-`account_id` scoping, Python/Rust parity
tests wherever both stacks compute.

- **Phase 0 — Foundations.** Immutable append-only balance
  vintages; the `snapshot_created_at` vintage guard; one
  canonical evaluation basis adopted by all state consumers;
  account-level evaluation for multi-goal accounts.
  *Entry:* Louis's start signal. *Exit:* S7's Friday-again case
  is reproducible — two runs in a day, both auditable after the
  fact.
- **Phase 1 — Waterfall math fixes.** F1–F7 (§3), including the
  flow-segmented canonical evaluation (F3) and the projection
  fix (F4). Python first, Rust parity second, golden fixtures
  shared. *Entry:* Phase 0. *Exit:* S2a/S3/S5b/S6d/Grid-B
  scenarios, encoded as failing tests at phase start, pass;
  the sims' weakness list items 1–9 are each either fixed or
  explicitly carried as detection-only in §3's list.
- **Phase 2 — Trade holds core (decisions 1–11).** Arm config +
  provenance + account binding; window evaluation (Mon–Fri
  business days until Phase 3 lands calendars); enforcement in
  `calculate_market_budget` with clamp + scoped fallback
  closure; DCA gating + 9b badge; decision-9 audit log;
  surfaces (add-item form, items list, report-frame toggles per
  decision 8's exact-alignment criterion); payment hints
  11/11b/11c; disclosure 14/14b at arm time. *Entry:* Phase 1
  (holds must read fixed math). *Exit:* the round-1 panel's v1
  acceptance shape, verified end-to-end on a paper account.
- **Phase 3 — Locale calendars (13/13b).** Tables, generator,
  bundled baseline, weekly refresh, override layer, config
  surface; window math and learning classification switch to
  `is_business_day` over the tables. *Entry:* Phase 2 (window
  math exists to convert). *Exit:* the mechanism memo's
  golden-fixture trap dates pass identically in both suites
  (CN 2026-10-10 business, JP 2026-05-06 holiday, AE weekend
  changeover, RU 2026-01-08 holiday).
- **Phase 4 — 12-R + learning (decision 12).** Calendar-true
  spans, cluster extension, settlement-aware release with the
  exact-signature band; observations table + hint-verdict
  recording; learned profiles; proposals lifecycle + items-list
  surfaces; backfill queue last, behind its own review.
  *Entry:* Phases 2–3. *Exit:* B's dated escapes (E-1, L-1, L-2)
  land on the extended boundary in tests; a proposal's full
  lifecycle (generate → accept by compare-and-swap → supersede
  on config change) is test-covered.
- **Phase 5 — Coverage-loss witness layer (15/15b/15c/15d).**
  State table, detector with the three triggers, classification
  with carry-forward and pending-attribution, the adjusted-run
  genuineness rule (already the canonical evaluation from
  Phase 1 — this phase wires it to events), notifications per
  ruling item 5, frame banner keyed to post-generation flips,
  Transfers-page consequence lines. *Entry:* Phases 0–2;
  notification specifics gated on ruling items 4 and 5.
  *Exit:* the fixture week (engine §§3–4 orderings) produces
  exactly one correctly-caused notice per real flip and none
  for the artifacts.
- **Phase 6 — Seasoning (19/19b, per §2).** Planning-basis
  seasoning with per-item periods, indicated/drawable states,
  the tightened shock break, flow netting, aged-tranche
  freezing, cause-carrying maturity notices. *Entry:* Phases
  0, 1, 5 live (immutable vintages, fixed math, adjusted
  evaluation are hard predecessors); ruling item 1 answered.
  *Exit:* S8a–S8e encoded as tests; S8c's print collapses on
  day 1–2 via the shock break; S8cR shows no phantom days.
- **Phase 7 — Decision-18 completions.** The realized-gains
  ledger (18(ii)) wired into classification (gains-funded
  covered spending distinguished from principal erosion in the
  record, not just in principle); the rolling trend aggregate
  and the 18(iii) verdict surface; scheduled-withdrawal netting
  completed across items (F4 nets the account's own schedule;
  this phase completes the cross-item picture). *Entry:*
  Phase 5. *Exit:* a two-month erosion fixture produces the
  trend verdict on the trend timescale, and no single snapshot
  anywhere in the system can produce it sooner.

---

## 5. Ruling items for Louis

Each item: the question, the committee's recommendation, and the
price of each option. Nothing else in this plan waits on Louis.

1. **The 15(ii) question — does the immediate flip bind every
   verdict, or only the status of record?** *Recommendation:*
   status of record (the seasoning review's three-basis
   reading). The loss is flipped, noticed, and audited at
   detection; the planning verdict is deliberately lagged by
   seasoning and labeled as such. *Prices:* under this reading,
   after §2's shock break and netting, the residual price is
   narrow — a sub-trigger outflow can leave a *planning* figure
   reading "covered (seasoned)" for up to one of the item's own
   periods, always beside an event-basis record that already
   told the user the truth (S8c's unbounded version of this —
   29 days against $600 — is closed by the tightened trigger,
   which fires on any outflow larger than the item's own
   covered amount). If 15(ii) binds every verdict instead:
   withdrawal-side seasoning comes out, only addition-side
   seasoning ships, and diffuse drawdowns go back to flipping
   planning coverage at snapshot speed — the S7 disease, damped
   only for payments.
2. **12-R(e) — do items with NO observable payment channel also
   get the settlement tail?** *Recommendation:* keep B's scope —
   they release at window end per 12-R(a)–(c). *Prices:*
   extending the tail to them costs up to +2bd of idle capital
   on every occurrence of every bank-paid item, forever, in
   exchange for protection against a settlement delay the
   system has no signal for; keeping the scope accepts that a
   bank-paid item's late-posting pull can land after release —
   the exposure round 3 already priced and bounded by the
   cluster extension.
3. **The picker — accept the rejection and its cost?**
   *Recommendation:* accept. Flip-time agency is dismiss-or-
   reorder; the calm-time "protect first" pin is recorded as a
   named fast-follow Louis can call up. *Prices:* accepting
   means the flip notice is a verdict with a settings link, not
   a decision point — for a user who never reordered their list,
   the triage order is an accident of creation sequence, and
   the design will not claim otherwise. Rejecting the rejection
   means building the picker and accepting that, while it waits
   for an answer, items stand covered on math that no longer
   supports them — a direct 15(ii) violation in the interim.
4. **The arm toggle's rendered presentation.** *Recommendation:*
   the committee model (the switch never moves; the covered
   claim turns off) **with** the switch rendered greyed/inactive
   while the item is uncovered — the minimum visible change that
   makes "toggled off in effect" true on the screen. To be ruled
   on rendered versions, not descriptions. *Prices:* the
   committee model costs the user a second line of reading (the
   switch alone no longer tells the story); the literal
   switch-off costs re-arm homework after every temporary dip
   and silently unprotects the next occurrence — the failure
   15(iv) exists to forbid.
5. **Notification channel, timing, and damping — as one
   decision.** The package contained two contradictory designs
   (A: in-app primary, notice after two-evaluation confirmation;
   C: email at detection, primary). *Recommendation:* C's
   channel with Challenge 2's timing and Challenge 4's damping,
   reconciled: **email at first detection is primary** (SES/SMTP,
   the scheduled-report transport; Telegram opt-in second;
   WebSocket toast bonus-only; in-app banner + rows the
   persistent record), **first notice at first detection** for
   every classified, basis-tested flip (the confirmation gate is
   rejected — it spends up to ~48h of silence to save the cheap
   error), and **damping**: the first flip of an item in a
   rolling window emails immediately; repeat flips of the same
   item inside that window update the in-app record and append
   to the standing notice, with a single digest line if they
   accumulate. Regains stay quiet and in-app (one flag if Louis
   wants symmetry). The fatigue doctrine is answered in one
   sentence, as Challenge 4 required: a proposal is the system
   asking for attention it hasn't earned; a coverage loss is a
   fact about the user's money that already happened.
   *Prices:* email-at-detection costs inbox presence on
   genuinely volatile weeks (damping bounds it; it does not
   zero it); the in-app/confirmation design costs exactly the
   failure Louis named — a user who doesn't open the app for
   days learns of a real loss from the failed bill instead of
   from us.
6. **Diffuse-cause fallback copy.** When no single withdrawal
   carries ≥80% of an interval's delta, Louis's sentence
   ("because of this withdrawal…") cannot honestly be written.
   *Recommendation:* the decomposition copy — "the account's
   value declined" with the cardspend total, other transfers,
   and the labeled trading/valuation residual shown — never an
   invented culprit (decision 10's hygiene). *Prices:* the
   decomposition is honest but less actionable than a named
   cause; the alternative (attribute to the largest withdrawal
   whenever one exists) risks naming the wrong cause in the
   user's own money record, which this program has refused at
   every prior decision point.
7. **Decision 14's second clause.** *Recommendation:* add it —
   the arm-time disclosure gains the sentence that covered is a
   current check against a moving balance and projected income,
   can change without the user doing anything wrong (including
   when other covered bills are paid), and that when it changes
   the system will say what changed and why. *Prices:* without
   it, decision 14 overpromises — a user who follows every
   instruction and still watches items flip meets "that's not
   how I expected this to work," the exact failure Louis has
   guarded against all night; with it, the disclosure is one
   clause longer and every flip notice lands as its fulfillment
   instead of its contradiction.
8. **The $0-pricing fallback.** Holdings missing from the
   Coinbase bulk price list are silently valued at $0 today (13
   of the demo account's ~267 currencies; ~$100–300 undercount
   observed Dec 18). *Recommendation:* add an Exchange-price
   fallback for missing symbols, with the price source labeled
   wherever the figure is shown. *Prices:* the fallback costs a
   second price path to keep honest (a stale or thin-market
   price can overstate instead); refusing it keeps a known,
   silent understatement inside every balance the coverage math
   and the holds read from.
9. **NEW — the seasoning shock-break trigger and netting rule
   (§2).** *Recommendation:* ratify both as committee judgment
   already applied: collapse at an outflow larger than the
   item's own covered amount; netting only for unambiguous
   offsetting pairs, recorded in the audit log. *Prices:*
   without the trigger, S8c's 29-day false "covered" is the
   design's behavior, not an edge case; without netting,
   S8cR's phantom emergency (days 31–39 against money already
   back) ships as designed. Tightening the trigger further
   (any unmatched outflow collapses) would effectively repeal
   withdrawal-side seasoning one exception at a time.
10. **NEW — transfer-sync cadence.** Detection latency is
    bounded by the 24h sync + 24h snapshot clocks (both
    timestamps are recorded, so the lag is never hidden).
    *Recommendation:* leave the cadence at 24h for v1; the
    trader-path clamp already protects funds at trader speed,
    and the notice's honesty does not depend on the cadence.
    *Prices:* tightening the sync for accounts with armed
    items buys fresher notices at real load cost on the
    Coinbase API; leaving it means a coverage-loss email can
    legitimately arrive up to ~a day after the money left —
    stated in the notice itself via `occurred_at` vs
    `detected_at`.

---

## 6. Coder-ready handoff

**What is settled enough to build now, without further
rulings:** Phases 0, 1, 2, 3, and 4 in full — foundations, the
waterfall fixes, the holds core, the calendars, and 12-R +
learning — are specified to the level of named functions,
tables, columns, events, and acceptance scenarios drawn from
the simulations. Phase 5's machinery (state, detector,
classification, adjusted-run genuineness) is likewise settled;
only its notification presentation waits on ruling items 4
and 5. Phase 6 waits on ruling item 1 (and ratification of
item 9). Phase 7 waits on nothing but Phase 5.

**What blocks Phase 1:** nothing in the design. Phase 0/1
need only Louis's start signal. The ruling items do not gate
the foundations or the math fixes — deliberately: every ruling
above concerns presentation, scope, or a later phase, and the
committee's judgment calls (account-level evaluation, the
vintage guard, carry-forward, pending-attribution, the gated
cascade semantics, the in-function enforcement placement) are
recorded in this synthesis as decisions taken, with their
evidence, so a coder never has to re-derive them from the memo
pile.

**The state of the design, in one paragraph.** Holds are a
windowed, calendar-true, settlement-aware sizing lock over a
coverage evaluation that — after Phase 1 — no longer lies in
the specific ways the simulations enumerated; learning proposes
and never assumes; coverage loss is witnessed on an event basis
the moment it is detected, judged genuine only after matched
payments are backed out, and announced with its cause or an
honest decomposition; seasoning, when it lands, damps the
planning verdict on each item's own clock, inside a shock break
and a netting rule that close the two ways S8 showed it could
print a falsehood; and every one of those behaviors writes to
one audit log, so "why did my money move" always has an answer.
The committee is ready to engage coders on this plan under
decision 17's standards.

---

*Record of yields, for the coder's protection: Member B's
"live balance" canonical basis yields to Member C's snapshot
basis (engine §1). Member C's `item_payment` "never push" table
entry is rejected (adversarial-user Challenge 1). Member A's
two-evaluation confirmation gate is not adopted as a blanket
gate (Challenge 2); its pending-attribution residue survives in
§1.1. Round 3's "the tail never releases on inference" is
struck (auto-release memo §3). The round-2 synthesis's
absorption rationale remains struck (round 3). The claim "the
list order IS the user's selection" is struck as unverified for
never-reordered lists (Challenge 5). The sims' "phantom $9,500"
is recorded as a constructed bound, not a fixture result
(engine §2) — the hazard it names is closed by the vintage
guard, not by the number.*
