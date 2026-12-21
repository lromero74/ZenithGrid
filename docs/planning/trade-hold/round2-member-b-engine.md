# Committee Memo — Member B (Engine / Prediction Lens), Round 2

**Question (decision 12, proposal from Louis, Dec 19 2026):** confirmed payment
hints (decision 11) build a per-item history of actual pull dates and amounts.
Learn each merchant's weekend/holiday shift behavior, detect cadence mismatches
(configured monthly vs. observed 30-day cycle), predict actual pull dates, feed
predictions into trade-hold window placement, and propose config corrections
for user approval. Nothing rewrites config silently.

**Scope of this memo:** design only. The prediction/learning engine: what it
consumes, how it infers from sparse data, when it may speak, and how its output
touches the hold machinery from round 1.

**Code read at:** the canonical clone —
`backend/app/models/reporting.py` (ExpenseItem), `backend/app/services/
expense_service.py`, `backend/app/services/reports/report_generator_service/
expense_schedule.py`. Plus DECISIONS.md (all), round-1 memos, SYNTHESIS.md.

---

## 1. Ground truth: what exists today, and what the learner consumes

**Schedule representation (ExpenseItem, reporting.py).** `frequency`
(daily/weekly/biweekly/every_n_days/monthly/quarterly/yearly; the coverage
code also handles semi_monthly and semi_annual), `frequency_n`,
`frequency_anchor` (string `YYYY-MM-DD`), `due_day` (1–31, −1 = last day;
**dual meaning** — day-of-week 0–6 for weekly/biweekly), `due_month`. There is
**no `account_id` on the item** (the goal carries a nullable one) — round 1's
contamination rule applies to everything below.

**Date math.** The only occurrence logic is in `expense_schedule.py` and it is
display-scoped to the current month (`_get_upcoming_items`), with reusable
primitives (`_next_biweekly_date`, `_next_every_n_days_date`, month-end
clamping for due_day). There is **no general `next_occurrence(item, from)`**
and — verified by grep — **no business-day or holiday calendar anywhere in
either stack**. Decision 4 already requires building both. The learner must
build on those same two components, not grow its own: one nominal-date
generator, one calendar, or the learner, the hold windows, and the report will
eventually disagree about the same item.

**The observation record (new surface, created by decision 11).** Each
user-confirmed hint becomes one observation row:

- `item_id`, **`account_id`** (explicit, from the account whose outflow was
  matched — never inferred from the user), `outflow_id` (the transfer/cardspend
  row it was confirmed against),
- `nominal_date` — the occurrence date **as computed from the config in force
  at that occurrence**, stored, not recomputed later. Config will change
  (that's the point of decision 12); deltas measured against a moving config
  are meaningless.
- `actual_date` — the outflow's date, **normalized to a local date in the
  account's timezone (America/Los_Angeles) at write time**, stored as a date.
  Coinbase timestamps are UTC; a 6 p.m. Pacific pull is "tomorrow" in UTC.
  Skip this and the learner sees phantom +1-day shifts on evening payments.
  This is the cheapest bug in the whole feature and the easiest to ship.
- `actual_amount`, and `source` ∈ {cardspend, withdrawal} — see §6; the two
  sources are different kinds of evidence and are never pooled.

The learner is then, like round 1's window evaluation, a **pure function** of
(config, observation log, calendar, now). Learned state is a small derived
record per (item, account): standing hypothesis, informative-observation
counts, confidence tier, user disposition. It can be recomputed from the log
at any time; nothing about it is a state machine that can get stuck.

## 2. Learning the shift rule: a 3-way classification, not a regression

Decision 4 already fixes the hypothesis space: when the nominal date is not a
business day, the merchant pulls the **prior business day**, the **next
business day**, or (rarely) on the day itself. Learning is therefore a
classification over a 3-element set, which is the only reason sparse data has
any chance at all.

**Informative observations are rare, and the design must admit it.** A shift
is only *exercised* when the nominal date falls on a weekend or holiday. If
the nominal date is an ordinary business day and the pull lands on it, that
observation is consistent with every hypothesis and teaches nothing about
shift. For a monthly item, the nominal date lands on a weekend in ~2/7 of
months and on a weekday holiday a few times a year: roughly **3–5 informative
observations per year**. Quarterly items get ~1–2; yearly items effectively
never learn. Thresholds must therefore be denominated in *informative
observations*, never in elapsed time or total payments.

**Minimum evidence.** One observation is an anecdote (Louis's own words in the
proposal) — it may inform internal prediction (§4, Tier 1) but is never
proposed. **Propose after 2 informative observations that agree** (same
calendar condition class, same signed business-day offset); treat 3 agreeing
as settled-grade confidence. Two is defensible here only because the
hypothesis space has 3 members and the observations are user-confirmed facts,
not sensor readings.

**Merchant rule vs. noise — the discriminator is explainability.** For each
observation, compute the signed offset of actual vs. nominal in business days,
and ask: *is the actual date exactly what some rule in the hypothesis space
predicts from this nominal date and the calendar?* If yes, it is a vote for
that rule. If no — nominal was a plain Wednesday and the pull posted Friday,
+2 with no calendar reason — the observation is **noise** (late posting,
one-off delay, a retry after a failed first attempt) and is excluded from
shift learning. It stays in the log (it still counts for amount history and
for the after-window's reason to exist), but it casts no vote. A rule is
inferred only from votes; noise can delay learning but cannot corrupt it,
because a one-off delay almost never masquerades as a calendar rule twice.

One more noise source, structural: the observed date for a cardspend is the
*posting* date in Coinbase's feed, which can lag the merchant's pull by a day
on weekends. This is precisely why §4 never lets a single observation move a
window, and why predictions carry the union rule in §5.

## 3. Cadence inference: de-shift first, then measure what is stable

Cadence hypotheses: calendar-monthly (also quarterly/semi-annual/yearly),
semi-monthly, every-N-days for the observed N (30 is the case Louis named,
28 — the 4-week cycle that drifts through the calendar — is the classic
trap), biweekly (14). Items already configured `every_n_days` with an anchor
need no cadence learning; their cadence is exact by construction. Cadence
learning matters for items configured as calendar frequencies whose merchant
actually runs a fixed interval.

**Order of operations matters: normalize before measuring.** Weekend/holiday
shifts inject ±1–3 calendar days of jitter into raw intervals. Inferring
cadence from raw actual dates will read a monthly item with two shifted pulls
as "irregular." So: map each actual date back through the standing shift
hypothesis to its nominal-equivalent date, and run cadence inference on the
de-shifted series. Shift learning (§2) uses calendar explainability and is
robust first; cadence consumes its output.

**The discriminator is which quantity is stable.** For consecutive
de-shifted occurrences compute both (a) the interval in days and (b) the
day-of-month. Calendar-monthly ⇒ (b) is constant (modulo month-end clamping)
and (a) varies 28–31. A 30-day cycle ⇒ (a) is constant at 30 and (b) walks:
−1 after a 31-day month, +2 after a non-leap February, and so on. Whichever
series has ~zero variance against the other is the answer; this is a
comparison of two integers' spreads, not a model fit.

**How long to be sure.** Two intervals (3 observations) can coincide by luck:
monthly across Mar 15 → Apr 15 → May 15 gives intervals (31, 30); a 30-day
cycle gives (30, 30) — distinguishable, but a 30-day cycle observed across
Feb–Mar can mimic one monthly step. **Require 3 consistent intervals
(4 observations) before proposing a cadence change**, and require the
proposal to matter: the learned cadence must predict a next date at least
1 day different from what config predicts inside the lookahead horizon.
A cadence proposal for a monthly item therefore needs ~4 months of confirmed
history minimum. There is no honest way to shorten that; there are dishonest
ways, and §7 is about not taking them.

## 4. Confidence: three tiers, evidence shown, no fake percentages

Confidence is a function of (informative-observation count, agreement among
them, recency — §7). It is displayed to the user as the evidence itself
("seen 3 times: Mar 15→14, Jun 15→14, Sep 15→14"), never as a percentage —
a "87% confident" badge on n=3 is precision theater.

- **Tier 0 — silent.** Fewer than 2 informative/agreeing observations for the
  hypothesis in question. Prediction = config schedule, exactly as round 1.
- **Tier 1 — predict internally, annotate, never propose.** ≥2 agreeing
  observations (shift) or ≥2 consistent intervals (cadence). The predicted
  date may differ from config; surfaces may annotate ("usually pulls the
  Friday before when the 15th is a weekend — based on 2 payments"), and
  window placement uses the union rule (§5). No config proposal yet.
- **Tier 2 — propose.** Shift: ≥2 agreeing informative observations **and**
  an upcoming occurrence within ~60 days whose predicted date the rule
  changes. Cadence: ≥3 consistent intervals **and** a ≥1-day prediction
  difference in the horizon. Proposals are accept / edit / dismiss
  (decision 12), and every proposal carries its evidence list — the user
  confirms patterns the same way they confirmed payments, by looking at
  facts, not at a score.

**Anti-nag rule.** A dismissed proposal is not re-offered for the same
hypothesis until at least 2 *new* agreeing observations arrive. A proposal
the evidence no longer supports (later observations contradict it) is
withdrawn silently rather than left standing.

## 5. Predictions and hold windows: the union rule, and what rejection means

Proposal 12 says windows should wrap the **predicted** date. Agreed — with
one non-negotiable construction. Round 1's window was derived from rail
mechanics (ACH-out time before, posting lag + one failed-debit retry after),
not from the due date's face value, so a prediction is an *anchor refinement*,
never a license to shrink protection:

- **While a hypothesis is untested by the user** (Tier 1, or Tier 2 not yet
  answered): the window is the **union** — from (earlier of config-nominal,
  predicted) − before-business-days through (later of the two) +
  after-business-days. Prediction and config typically disagree by 1–3 days
  (a weekend shift), so the union costs a few extra idle days and guarantees
  the actual pull cannot fall outside the window because the model guessed
  wrong. A prediction that moves a window later and misses an early pull is
  strictly worse than no prediction: it converts a budgeting aid into a
  failed payment.
- **On acceptance**, the proposal writes into config (§6); prediction and
  config converge; the union collapses to the single round-1 window.
- **On rejection**, the user has spoken about that hypothesis: windows follow
  **config only** for that item until the anti-nag threshold (2 new agreeing
  observations) re-opens the question. Continuing to place windows by a model
  the user just declined would be a silent override wearing a prediction's
  clothes — exactly what decision 12 forbids for config, applied to windows.
- **The after-window is never shortened by prediction.** Predicting the pull
  date precisely does not reduce posting lag or eliminate the retry cycle;
  before/after counts (decision 3) apply around the (possibly unioned) anchor
  unchanged.
- Percent-of-income items (decision 7): amounts are snapshots at window open;
  prediction affects *dates only* for them. Amount learning is 11b's ratchet
  and stays separate.

## 6. Two different series: merchant pulls vs. account exits — do not pool them

Decision 6 established that the hold's real event is money **leaving the
trading account**: the cardspend for card-paid bills, the withdrawal for
bank-paid ones. Those are different phenomena with different authors:

- **cardspend observations** record the *merchant's* behavior. Shift and
  cadence learning (merchant rules) may only be inferred from these.
- **withdrawal observations** record *Louis's* behavior — when he chose to
  move money out ahead of a bank-paid bill. They are perfectly good evidence
  for predicting the account-exit date (which is what the window must wrap),
  but a proposal derived from them must be phrased as his pattern ("you
  usually move this money 2 business days before the due date"), never as a
  merchant rule, and they must never vote in the merchant shift/cadence
  hypotheses.

Pooling them would teach the engine that "the merchant pulls early" when in
fact Louis transfers early — and the resulting config "correction" would
encode a falsehood about the merchant into the item. The `source` tag on the
observation (§1) is what keeps the two honest. Prediction of the next
account-exit date uses whichever series the item actually has; most bank-paid
items will have only the withdrawal series, most card-paid items only the
cardspend series, and an item with neither has no prediction — Tier 0 forever,
which is fine.

## 7. Interaction with decision 4: one field, two writers, one calendar

Decision 4's per-item shift rule **is** the field this learner estimates.
Frame it as prior and evidence: the user's setting (or the recorded default,
next business day) is the prior belief; observations are evidence; a Tier-2
proposal is the posterior asking to be written down. Mechanics:

- **The override always wins at runtime.** Window anchoring reads the config
  field, full stop. Learned state never writes the field directly; an
  accepted proposal writes it, through the same path as a manual edit, and
  lands in the audit trail as a proposal-acceptance. There is therefore
  never a config-vs-learned divergence to reconcile at evaluation time —
  learned state is advisory until the moment of acceptance.
- **Pre-acceptance prediction** (§5) is the one place learned state affects
  behavior before the user approves the config change — bounded by the union
  rule, and extinguished by rejection. That asymmetry is deliberate: err wide
  before asking; obey after being told.
- **One calendar.** The learner classifies nominal dates (was it a holiday?
  a weekend?) and computes business-day offsets with the *same* US-holiday
  calendar decision 4 builds for window counting — and it must be the
  **bank-observed** calendar (when July 4 falls on a Saturday, banks observe
  Friday July 3; that Friday is what moves money and what the learner must
  call the holiday). One calendar implementation, Python authoritative, with
  the Rust report side consuming the same derived dates — the coverage
  waterfall already exists twice (Python `expense_service.py`, Rust
  `reports.rs`); predicted dates shown in a report must be computed once and
  passed as data, or the editor and the report will quote different pull
  dates for the same item.
- **Manual edits reset the right things.** If the user edits `due_day` or
  `frequency` by hand, that opens a new *config epoch* for the item. Shift
  observations survive an epoch change — they are stored as
  (calendar-condition → offset), relative to whatever nominal date produced
  them, so they remain valid evidence about the merchant. Cadence intervals
  that straddle an epoch boundary are discarded — an interval spanning a
  config change measures the edit, not the merchant. If the user manually
  edits the shift rule itself, standing learned hypotheses for shift are
  demoted to Tier 0 (the user's fresh statement outranks old evidence) and
  must re-earn Tier 2 from new observations.

## 8. Behavior changes over time: contradiction beats decay

Merchants change processors and billing systems; pull behavior changes with
them. At these sample sizes, smooth exponential decay is the wrong tool —
with 3 informative observations a year, a half-life formula spends most of
its life pretending to know things. Use explicit contradiction handling
instead:

- A standing hypothesis survives while the **latest 2 informative
  observations agree** with it.
- **1 contradiction:** hypothesis is *suspected stale*. Proposals stop.
  Prediction reverts to the union of config and the (now-doubted) hypothesis
  — protection widens, never narrows, while the pattern is in doubt.
- **2 consecutive contradictions pointing the same new way:** the old
  hypothesis is retired and learning restarts toward the new pattern under
  the normal tier rules (the 2 contradicting observations count as its
  first 2 agreeing ones — a genuine regime change can thus reach Tier 1
  immediately and Tier 2 on the next agreeing observation).
- Amounts already have their rule in 11b (last user-confirmed amount is the
  baseline); no separate amount decay is needed or wanted.

This is deliberately crude. Crude and auditable beats smooth and wrong at
n ≈ 3.

## 9. Strongest objection, and conditions

**Objection — the observation supply is thinner and more biased than the
proposal's framing suggests, and the design must be honest about the
timescale or it will feel broken.** Learning requires confirmed hints;
confirmed hints require observable outflows. Per the decision-10 probe,
Coinbase gives us cardspend and lump withdrawals and nothing else. Every
item paid by a method that never touches the Coinbase account produces **no
observations, ever** — the learner silently covers only the observable
minority of a user's items. And within that minority, a monthly item yields
~3–5 shift-informative observations a year: a shift rule takes roughly
6–12 months to earn a proposal, a cadence correction ~4 months minimum.
Shipped naively, users will experience a feature that "never learns
anything" for most items and most of the first year. That is not a reason
to kill it — the compounding value is real, and Louis's own items (Visible,
Zoho, Apple on the card) are exactly the observable kind — but it fixes the
v1 scope:

1. **v1 = observation log + Tier-1 internal prediction + union windows.**
   Proposals (Tier 2) ship in the same build but will naturally stay quiet
   until evidence exists. Do not market, label, or badge the feature as
   "smart scheduling" in v1; label it as what it is — "we're learning this
   bill's pattern" with the observation count visible.
2. **The union rule (§5) is a condition, not a preference.** No prediction
   may ever produce a window that fails to cover the config-based window
   while its hypothesis is unaccepted. The first time a learned window
   misses a real pull that the dumb window would have caught, the feature's
   trust is gone and Louis will (correctly) turn it off.
3. **One nominal-date generator and one calendar, shared by learner,
   windows, and report** — built once, parity-tested. Three implementations
   of "when is this bill due" is how this codebase got its known divergence
   bugs.

## 10. Open questions for Louis

1. **Rejection semantics:** after you dismiss a shift proposal, may the
   engine keep widening that item's window by the union rule (protection
   only, config untouched), or does "no" mean config-only windows too?
   (My recommendation: config-only, §5 — a no should be a no.)
2. **Withdrawal-series proposals:** are you comfortable with proposals about
   *your own* transfer habits ("you usually move this 2 days early —
   anchor the window there?"), or should learning be merchant-behavior only,
   with withdrawal observations used solely for prediction?
3. **Proposal surface:** same surfaces as the hints (budget/schedule/report,
   decision 11), or a single periodic "patterns we've noticed" review list?
   The evidence-list format argues for wherever the item already lives, but
   cadence proposals in particular may read better batched.

---

*Member B — prediction/learning engine. Design only; no code changed.
Findings grounded in DECISIONS.md decisions 3, 4, 10, 11, 11b, 12 and in
ExpenseItem / expense_service.py / expense_schedule.py as read above.*
