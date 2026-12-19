# Adversarial Review — Coverage-Loss Package, Engine/State Side

**Scope:** Member B (engine), Member C (state/detector), and the coverage
simulations (S0–S7), attacked against DECISIONS.md 15/15b/15c/15d/16/17
and the repo at `canonical clone` (main, v5.0.19 era).
Every challenge below was checked against code or the sim harness.
Verdicts: **design breaks** / **design survives** / **claim overstated**.

---

## 1. The package contradicts itself on the canonical basis — and the add-back rule is only sound on one of the two

Member B §0 names the canonical evaluation "the report-path inputs:
**live balance** + balance-derived projection." Member C §3 names the
canonical input set "the items-list inputs (**latest snapshot balance**
+ 30-day-profit projected income)." These are different bases, and the
synthesis has not reconciled them. Worse, B's basis exists in **no
caller**: the items list reads balance from the latest
`AccountValueSnapshot` (`report_data_service.py:56–73`, delegated by
`reports_generation_router.py:130`), and report generation reads
`end_value` from the closest snapshot on or before period end
(`report_data_gathering.py:86`). There is no live-balance coverage
evaluation anywhere in the codebase.

The contradiction is load-bearing, because B's §5.2 add-back rule —
add matched payments back to `account_balance` before building inputs —
is sound only if the balance input already reflects the payment:

- **On C's snapshot basis**, the balance can pre-date a payment the
  transfer sync already knows (any payment posting after the day's
  snapshot capture, evaluated on a sync trigger or the manual sync
  endpoint, `transfers_router.py` `POST /transfers/sync`). Add-back
  then counts the money twice. B's matcher (amount within 11b
  tolerance + window + unique pairing) is **vintage-blind**: it
  establishes *which* payment an outflow is, never *whether the
  balance already excludes it*. Matching does not prevent the
  double-count.
- **On B's live basis**, the add-back is sound (sync imports only
  completed transfers, `transfer_sync_service.py:107`, so a known
  payment is already out of the live balance) — but the persisted
  state then matches **neither** surface the user reads, and the
  balance input moves with market prices between evaluations, so
  status-boundary crossings (C's event rule, §3) fire on price swings
  alone: a 5% market dip becomes a "diffuse drawdown" flip batch.
  Neither memo prices this churn; Member A's two-evaluation
  confirmation gate (recorded as adopted in decision 15c) appears in
  **neither** B's rule nor C's detector.

A vintage guard is buildable — snapshot rows carry `snapshot_created_at`,
already used for exactly this alignment in the report's accounting
section (`report_data_gathering.py:45–54, 235`) — but **neither memo
specifies one**. As written, the detector's core rule is unsound on
one of the package's own two candidate bases, and the package never
picks one.

**Verdict: design breaks** (unresolved contradiction at the load-bearing joint).

## 2. The "phantom $9,500" is a constructed bound, not a fixture result — but the hazard survives, through doors the sims didn't name

The sims present the $9,500 phantom under verdict (ii) as "quantified
illustration, run through the real function." The harness
(`run_sims_s7.py:129–135`) literally hardcodes `balance=9500.0` with a
comment conceding it is an illustration "where the orderings cross."
On the fixture's **own** tick alignment (snapshot startup+5min, sync
startup+20min), the orderings do **not** cross for the rent: rent pays
Wed 08:00, Thu 06:05's snapshot already reflects it before Thu 06:20's
sync imports it, so a sync-triggered evaluation never sees a
pre-payment balance alongside the payment row. Louis should not be
told the fixture demonstrated $9,500; it demonstrated nothing of the
kind.

The hazard is nonetheless real — through triggers the sims did not
enumerate: the **manual sync endpoint** (arbitrary evaluation time,
up-to-24h-stale snapshot), a **missed or delayed snapshot job**, and
any payment posting in the (snapshot, sync] seam. And per §1, B's
matching cannot close it; only a vintage guard can, and none is
specified.

**Verdict: claim overstated** (as demonstrated); **design breaks**
(no vintage guard in B or C).

## 3. Cause and effect split across detector intervals — decision 15(iii)'s named cause fails in the fixture's own Friday pattern

C §4.1 classifies "the interval since its last run" using
new/changed transfer rows in that interval. Run the fixture's Friday
through C's detector:

1. Fri 06:10 withdrawal posts; Fri 06:20 sync imports it. Detector
   runs: transfer row present, but the balance input is still Fri
   06:05's snapshot ($4,320, pre-withdrawal). No flip. Nothing
   classified, nothing carried forward.
2. Sat 06:05 snapshot captures $3,620. Detector runs: balance fell
   $700, **no new transfer rows in this interval** → classified
   `diffuse`. The user is told "the account's value declined," with a
   decomposition — not "because of this withdrawal," the exact
   sentence decision 15(iii) requires.

Neither memo carries unmatched transfer rows forward as candidate
causes for later balance moves, nor unmatched balance moves forward
as pending effects awaiting a row. The sync's in-place amount
revisions (`transfer_sync_service.py:73–85`, 14-day re-scan) make it
worse: a row's amount can change *after* its interval closed,
retroactively falsifying a classification already notified, with no
re-classification pass specified.

**Verdict: design breaks** (in the common ordering, not an edge case).

## 4. The reverse ordering cries wolf: snapshot-first flips notify before the matcher can clear them

The fixture's rent takes the *other* ordering: Thu 06:05 snapshot
reflects the payment, Thu 06:20 sync hasn't imported it. Any
snapshot-triggered evaluation in that window (C trigger 1; B trigger
3 backstop) sees an unmatched $2,500 balance drop. B's adjusted run
adjusts nothing — there is no row to match — so the flip is declared
**genuine**, persisted, and (per C §7) emailed. Fifteen minutes later
the sync lands, the match appears, and the design's only recourse is
a `coverage_regained` event: a false alarm followed by a correction,
which is decision 15b's cried wolf with extra steps. B's thin-margin
hysteresis covers only flips smaller than the largest matched
payment; this flip is neither thin nor, at evaluation time, matched.
No settle delay, no "await transfer visibility before declaring an
external/diffuse flip," and (per §1) no two-evaluation confirmation
gate anywhere in B or C — despite decision 15c recording that gate
as adopted.

**Verdict: design breaks.**

## 5. The package detects the cliff and the negative reservation. It does not fix them — and the report still prints the false losses

Neither memo proposes any change to `compute_expense_coverage`. All
of the following remain live in the items list and every generated
report after this package ships:

- the one-cent blocked cascade (`expense_service.py:601–610`);
- the gapped target displaying 100.0% (coverage_pct rounds
  99.9987% → 100.0 at `:595–598` — verified, the sims are right);
- the unclamped `min(cap_req, remaining_balance)` producing a
  **−$1,100 reservation** at negative balances (`:555`);
- S6e's priority veto (`:553`) and the zero-boundary label instability.

This matters beyond cosmetics, because decision 15b locates the harm
in **the recomputation the user sees**: "a naive recomputation then
reports other items as no longer covered." B's adjusted run governs
only the *detector's verdicts*. The report and the live list keep
running the raw waterfall, so S3's false losses still print in the
next monthly report — now *without* any notification or explanation,
because the design classifies them as artifacts and stays silent.
The package makes the artifact unannounced, not absent; on 15b's own
terms that is arguably worse than today. Separately, C's state row
stores `covered_amount = dynamic_reserved` (§2.1), which is negative
in S4b conditions — C's own notification copy ("left this item $X
short") inherits a negative covered amount with no clamping rule
specified.

Decision 16 asked where the current implementation *breaks down* and
what segmentation would make *the reporting* accurate. This package
answers a narrower question (how to *announce* flips honestly) and
leaves the reporting math — the thing Louis commissioned simulations
to indict — untouched. That may be a legitimate scoping decision,
but nobody in the package says so, and the price is: **every
user-visible falsehood in the sims' weakness list survives the
design.**

**Verdict: design survives** as a notification layer; **design
breaks** as an answer to 15b/16 as written.

## 6. Two "actually FALSE" verdicts need regrading; Grid A's isolation hides the report caller's second channel

- **Grid A Wednesday is mislabeled.** The sims' own taxonomy calls a
  vintage "stale" if it "was true at its capture instant." Wed's
  $7,000 snapshot *was* the true balance at capture (Wed 06:05; rent
  paid 08:00). By that criterion Wed is stale — in the dangerous,
  flattering direction. What is actually false on Wednesday is the
  *improvement* (Groceries 30.2% → 36.4%): a pre-payment vintage plus
  earmark re-pricing presenting a payment as progress. The current
  label ("the $7,000 balance never coexisted with Wednesday 09:00
  reality") proves too much — no snapshot coexists with its 09:00
  run whenever anything posts in between, including "stale" Tuesday's.
- **Grid A understates the report path.** Grid A holds the annual
  return at 12%, but the report caller derives it from
  `daily_income / account_value` (`report_goal_progress.py:352–358`).
  With income fixed and balance varying, capital_required moves with
  every vintage through the S6d channel — so Grid A's "STALE-but-
  honest" grades for Thu/Fri are grades of an *isolated* system, not
  of the report caller. Disclosed in the sims, but the headline
  grades don't carry the disclosure.
- **Grid B magnitudes are fixture-scale.** The direction is a
  theorem — derived income `balance × f(profit/balance)` is
  monotonically decreasing in balance, so a deposit provably lowers
  it. But the fixture's profit rate (~1.5%/day) yields annualizations
  of 22,814% → 781,256%; at 0.1%/day the same mechanism moves derived
  income by single-digit percents. "Every Grid B income figure is
  FALSE" imports fixture magnitudes into a general verdict. The
  figures are indeed what the endpoint would display — false *as
  income statements* — but Louis should hear the effect size is
  unbounded in the sims and unmeasured at realistic balances.
- One correction **in the sims' favor**: Member C §1.2 claims report
  generation uses "live account value at generation time." It does
  not — `report_data_gathering.py:86` passes snapshot `end_value`.
  C's evidence error matters because C's canonical-basis choice
  (§3) rests partly on its §1.2 input-vintage account.

**Verdict: claim overstated** (Wed label; Grid B magnitudes; Grid A grades), mechanisms verified.

## 7. B's clamp: the in-function placement is mandatory, not optional — and two negative paths survive it

B §3.1 offers two placements for the held subtraction ("subtract
after the per-bot budget is computed, or carry a `holds_applied`
flag") as alternatives to subtracting inside `calculate_market_budget`.
They are not equivalent. `calculate_market_budget` /
`get_reserved_balance` are consumed independently of
`_shared._calculate_budget` by `bull_flag_processor.py:50–65` (its
own sizing path), `position_quote.py:38–41` (existing-deal sizing),
`batch_analyzer.py:71,374`, `bot_stats_service.py:241`, and the
soft-ceiling aggregate at `signal_processor/__init__.py:163`. Only
the in-function placement makes round 1's "all inherit it" true;
the flag placement leaves bull-flag sizing hold-blind. B's core
trace itself is **verified line-for-line**: the `reserved_balance
> 0` gate (`_shared.py:359`), the else branch handing over the full
raw quote balance (`_shared.py:506–510`), the legacy static-balance
branch in `get_reserved_balance` (`trading.py:300ff`), and the
existing `max(0.0, …)` idiom (`account_balance_api.py:735`).

Two survivals B doesn't close:

- The zero-fallback fires for **non-hold zeros too** (a bot whose
  quote market is legitimately empty). A `holds_applied` flag scoped
  to holds changes nothing for them; an unscoped closure changes
  legacy behavior for uninvolved bots. The package never scopes
  which zero it is closing.
- Downstream of the gate, the existing-deal branch returns
  `per_position_budget − total_in_positions` **unfloored**
  (`_shared.py:~407`) whenever `position.max_quote_allowed` is
  unset — a negative quote_balance path that B's clamp, applied at
  the aggregate, does not reach. Pre-existing, not hold-caused, but
  it falsifies any claim that the clamp makes negative budgets
  impossible in this function.

**Verdict: design survives** with the in-function placement mandated; B's either/or framing **breaks**.

## 8. S6d cuts against S1a/S1b: the sims never run the fully-coupled report caller for the deposit question

S0–S5 hold the derived return fixed "to isolate the balance channel"
(disclosed). But the report caller derives that return from
income ÷ balance, so in the real caller a deposit simultaneously
(a) dilutes the earmark ratio (S1a's help) and (b) **raises**
capital_required — S6d measured +81% on a +$25,000 deposit — pushing
the same target toward the gap that triggers the §5 cliff. The net
sign of a deposit in a mixed list under the true report caller is
**indeterminate from the sims as run**; no scenario runs both
channels together. Suspicion (i)'s strong form survives — S1c
(expense-only) is caller-independent, and I verified expenses never
touch the balance pool (`expense_service.py:637–664`). But the
headline "confirmed in strong form" invites a mixed-list reading
that S1a's isolated numbers cannot support.

**Verdict: claim overstated** in scope; the S1c core survives intact.

## 9. Cross-goal balance double-claim: the detector inherits a hole neither memo mentions

Evaluations are per-goal; state is keyed per (item, account). Two
goals bound to the same account each evaluate against the **full**
account balance and income. A payment matched in goal A's adjusted
run is an unmatched drawdown in goal B's — so goal B emits genuine
coverage-loss events and notifications for goal A's rent, and both
goals' state rows simultaneously claim the same dollars as covering
their items. B's matcher is scoped to an item's own goal; C's state
key has no goal dimension in the evaluation basis. Multi-goal
accounts may be rare, but the package doesn't even record the
assumption.

**Verdict: design breaks** for multi-goal accounts (unexamined in B and C).

## 10. C's report-frame banner violates the package's own one-basis rule

Decision 15c's rule: never diff across bases, because cross-basis
diffs manufacture phantom flips. C §6.5's frame banner does exactly
that: it compares the state table (items-list basis) against a report
baked on the report basis (history income + snapshot end_value,
different income *and* different balance vintage). A report whose
own baked numbers already disagreed with the state row on generation
day — routine, given the two bases — will wear a "coverage changed
since this report was generated" banner that attributes a basis
difference to a world change. The config fingerprint guards config
writes; nothing guards this comparison.

**Verdict: design breaks** (one surface violates the package's own doctrine).

---

## Decision 18 stress test (owner ruling, Dec 19 ~00:58 PST)

Decision 18 lays down accounting principles the design must embody:
(i) recording takes **scheduled withdrawals** into account and never
produces outlandish projections merely because the balance changed
(the S7 Grid-B pathology is named as what this forbids); (ii) flows
are **segmented** — spending against covered expenses out of gains
actually made is the system working, **not balance erosion**;
(iii) genuine insufficiency is a **trend** judgment over a month or
two of earnings failing to cover expenses, "not on a single
snapshot"; (iv) **new-expense seasoning** — indicated coverage first,
drawable coverage only once the supporting gains have actually
landed in the account (about a month).

Test applied: does the package — C's state table, the two candidate
bases, B's adjusted evaluation — have anywhere to *represent* a
gains-vs-principal segment, a trend window, or a seasoning state?
Method: full-text search of all three member memos for trend /
season / drawable / indicated / principal / realized gains /
scheduled withdrawal. **Zero hits.** The gaps below are therefore
not matters of emphasis; the concepts do not exist in the design.

## 11. Decision 18(i): the package canonizes the forbidden projection, and scheduled withdrawals appear nowhere

The Grid-B pathology lives in caller formulas —
`daily_rate = (profit/30) / balance` (`report_data_service.py:78`)
feeding `projected = balance × growth` (`reports_generation_router.py:348`).
Per challenge 5, the package proposes no change to any projection
formula. Worse, C §3 selects the items-list input set — the very
basis whose income is balance-derived — as the detector's canonical
basis. The state table would therefore record, as coverage facts,
flips manufactured by the exact mechanism 18(i) forbids ("must never
produce outlandish projections merely because the account balance
changed… projections key off earnings and scheduled flows, not off
a balance snapshot's side effects"). B's canonical basis (§0) is
also a balance-derived projection and has the same disease. And
**scheduled withdrawals**: no caller, and neither memo, nets known
upcoming outflows against projected income or balance — the
evaluation has no input for them, although the trade-hold design
already knows every item's scheduled date. Violates decision 18(i)
on both clauses.

**Verdict: design breaks** — no representation; the chosen measurement basis is itself non-compliant.

## 12. Decision 18(ii): no gains-vs-principal segmentation exists to represent "not erosion"

Segmentation requires knowing whether a covered payment was made
out of gains actually realized or out of principal. The data model
cannot express the question: the balance is one fungible scalar;
`account_transfers` rows carry no source-of-funds attribution;
"projected income" is a forward projection, not a realized-gains
ledger; nothing accumulates closed-position profit against gains
already spent. B's adjusted run is **payment attribution** (which
item an outflow belongs to), not **fund-source segmentation**
(where the money came from) — under B's rule, a rent payment made
after a winning month and the identical payment made after a losing
month are adjusted identically, yet 18(ii) rules the first is the
system working and the second is erosion. C's `basis` enum
(`income | balance_reserve`, §2.1) looks like segmentation and is
not: it records which waterfall pool an item was charged against,
not the provenance of the dollars. Violates decision 18(ii).

**Verdict: design breaks** — no representation.

## 13. Decision 18(iii): the detector has one gear — the single-snapshot verdict 18(iii) forbids

C's event rule is a status-boundary crossing on a single evaluation
(§3); B's flips are single-trigger verdicts (§1.3, §5.2). There is
no trend object anywhere in the package: no rolling earnings-vs-
expenses comparison over one to two months, no "consistently drawn
down" state, no column or event for a trend verdict distinct from an
instantaneous status. The only persistence mechanism in the wider
record — Member A's two-evaluation confirmation gate (decision
15c) — is implemented by neither memo and spans minutes to a day,
not the month-or-two timescale 18(iii) sets. As designed, one bad
snapshot declares `coverage_lost` and emails the user: precisely
the single-snapshot insufficiency verdict 18(iii) prohibits
("on that timescale, not on a single snapshot"). Discrete-withdrawal
flips remain decision 15's case; the package simply has no second,
slower judgment for the insufficiency case, and 18(iii) requires
one. Violates decision 18(iii).

**Verdict: design breaks** — no representation.

## 14. Decision 18(iv): no seasoning state — indicated and drawable coverage are the same row

Seasoning needs two states and a clock: an item whose coverage is
*indicated* by last month's gains, becoming *drawable* only when
those gains have actually landed and raised the balance. C's state
table holds exactly one status per (item, account); its
`last_transition_at` records crossings, not seasoning; nothing
records when an item was added relative to the gains indicating its
coverage, and nothing watches for those gains landing. The
waterfall itself evaluates a brand-new expense against projected
income immediately — it can report "covered" on day one, before a
cent of the indicating gains exists in the account. C's
config-write trigger (§3) dutifully records the new item's initial
status as ordinary state, with no seasoning marker; B's memo never
mentions new items at all. Violates decision 18(iv).

**Verdict: design breaks** — no representation.

---

## What survives intact

- **Suspicion (i), strong form** (S1c): deposits cannot help expenses;
  verified in code — expenses draw only on the income pool.
- **Suspicion (ii)'s mechanism**: earmark re-pricing through
  `income_rate = income_after_tax / account_balance`
  (`expense_service.py:401, 562`) is in the function itself and fires
  under every caller; S3's flips are real outputs of the real code.
- **The cliff, the negative reservation, the blocked cascade, the
  zero-boundary label instability** — all verified line-by-line.
- **B's `_shared.py` fallback trace and the clamp + closure fix**
  (with §7's placement mandated).
- **The three-clocks divergence and the in-place snapshot overwrite**
  (`account_snapshot_service.py:184–202`) — verified; any hold sized
  from snapshot-vintage coverage inherits the delta.
- **B's mid-window rule** (snapshot frozen, `min(H, free)`, re-bind on
  refund, underfunded/refunded events) — no challenge found that
  moves it.
- **C's state-table shape** (per item+account, basis recorded, single
  Python writer, events in the decision-9 log) — survives as a
  record; it is the *detector semantics* on top of it (§§1, 3, 4, 10)
  that break, and the table as specified lacks the states decision
  18 requires (§§11–14: no gains segment, no trend verdict, no
  seasoning state).
