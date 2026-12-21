# Reframe Round — Member B (Engine / State)

**Charge:** Reframe ruling item 2 (the 12-R(d) settlement tail) and the
reopened lump-allocation question on Louis's corrected premise
(decision 22). The premise this memo works from, in Louis's model:
itemized bills are paid from the trading account or funded by
withdrawals from it; withdrawals may be an aggregate lump covering
bills due in the same week; the user manually flagging an item as
paid is the expected journal path. The rejected gloss ("most bills
are paid from the bank") is used nowhere below. Governing test:
decision 21 — least negative surprise, false-covered weighted well
above false-uncovered. All code claims verified against
`canonical clone` (main, v5.0.19 era), read-only.

---

## 0. Ground truth: what a withdrawal actually is in this system

Everything in both answers is built on the real row shape, so it
goes first.

**The row.** `reporting.account_transfers`
(`backend/app/models/reporting.py:396-436`) carries exactly:
`id`, `user_id`, `account_id`, `external_id` (Coinbase txn id,
unique per `(account_id, external_id)`), `transfer_type`
(`'deposit'`/`'withdrawal'`), `amount` (Float, absolute value, in
`currency`), `currency`, `amount_usd` (nullable), `occurred_at`,
`source` (`'coinbase_api'`/`'manual'`), `original_type` (the raw
Coinbase type), `created_at`. **There is no status column, no
destination, no payee, no description, no note field.**
`_normalize_transaction`
(`backend/app/coinbase_api/transaction_api.py:229-295`) is where
that thinness is decided: of the raw payload it keeps type, amount,
currency, native USD amount, `created_at`, status — and the status
is used only as an import filter, then discarded.

**Withdrawal types.** `WITHDRAWAL_TYPES = {"fiat_withdrawal",
"exchange_withdrawal", "cardspend"}` (`transaction_api.py:24`).
For the settlement design these are three different animals:

- `fiat_withdrawal` — money left to the linked bank. **This is
  decision 6's funding act**: the withdrawal that pays a bill
  indirectly. The lump engine (Q2) runs on this type.
- `cardspend` — the payment act itself, for card-paid items. This
  stays with the decision-11 matcher and the exact-signature band,
  exactly as settled. It is not a lump and never enters Q2.
- `exchange_withdrawal` — crypto sent to another exchange. Not bill
  funding in Louis's model; excluded from matching candidacy (it
  can still be flagged against manually, §2.4).

**Completed-only.** The sync imports only rows whose Coinbase
status is `completed` (`transfer_sync_service.py:163-166`:
"Pending transactions are not imported"). So **every withdrawal
row in the table is a posted outflow — the money is already gone.**
A synced row is settlement-grade evidence *that funds left*; it is
no evidence at all about *what for*. That asymmetry is the whole
design problem of Q1, and it is sharper on the corrected premise
than it was under the gloss: the withdrawal is now the *expected*
funding event, so it will be present for most paid occurrences —
present, posted, and unattributed.

**Upsert in place, amounts revisable.** Sync keys on
`(account_id, external_id)` and refreshes `transfer_type`,
`amount`, `amount_usd`, `occurred_at` in place
(`_apply_update`, `transfer_sync_service.py:74-86`); incremental
syncs re-scan 14 days back (`PENDING_RECHECK_DAYS`) precisely
because amounts change after first import. Any structure built on
a transfer row must survive its amount being revised under it
(§3.4).

**Manual rows exist today.** `POST /api/transfers`
(`transfers_router.py:146-176`) creates `source='manual'` rows with
`external_id = NULL` and user-entered amount/currency/date; manual
rows are deletable (`transfers_router.py:186`). A manual withdrawal
row is a user-attested journal entry by construction — it is the
closest existing thing to Louis's flag, and the flag design (§2.3)
should meet it rather than duplicate it.

**Amount caveat.** `amount_usd` is populated only when the
transaction's native amount is USD (`transaction_api.py:246-253`).
A row with `amount_usd IS NULL` cannot be amount-matched in USD
terms and is excluded from engine candidacy; it remains
flag-selectable by the user, who knows what it was.

---

## 1. Q1 — What the settlement tail attaches to, reframed

### 1.1 The reframe: channel classes dissolve into evidence classes

12-R(e) drew the tail's scope as a property of the *item*: items
with an observable payment channel get the tail; items without one
release at window end. On the corrected premise that test no
longer carves reality at a joint. The withdrawal channel is
*universal* — any listed item can be funded by a withdrawal, per
decision 6 — so an item-level channel test either includes every
item (the flat widening (e) rejected) or requires the user to
pre-declare each item's payment channel (homework, against
decision 6's "treat every item the same" and the no-homework
rule). Neither survives.

What actually varies is not the item but the *occurrence*: for
this due date, on this account, what evidence exists by window
end? I therefore recommend the tail attach **per occurrence, on
observed evidence**, in four classes. This amends (e)'s *test*,
not its principle — extension on zero information is still
refused; what counts as information is now read off the ledger
Louis's model says to read.

| Class | Evidence at evaluation time | Settles? | Tail? |
|---|---|---|---|
| **E1 attested** | Confirmed hint (dec. 11), confirmed lump allocation (Q2), or manual flag (§2.3) | **Yes** — occurrence is settled | No — released on the attestation |
| **E2 band-grade observed** | Direct-pull outflow (`cardspend`) meeting all five exact-signature band conditions | For release only (`observed_match`); never marks paid | No — band release at window end |
| **E3 observed-unattributed** | A withdrawal row in the occurrence's span that plausibly funds it (§1.3) but carries no verdict | **No** | **Yes** — extends to the +2bd cap |
| **E4 silence** | No candidate outflow, no flag, nothing | No | No — release at window end, `window_end` |

E2 is unchanged from the settled auto-release policy, including
its scope limit (acts only at window end / in the tail, never
early) and its channel (the direct-pull matcher). The new content
of this memo is E3 and the flag — the two things the corrected
premise makes central.

### 1.2 The state machine (two axes, kept separate)

The auto-release memo's discipline — releasing is an operational
act, marking-paid is a claim — becomes a two-axis state model per
occurrence (the occurrence/settlement record of 12-R(f), keyed
`(item_id, account_id, occurrence)`):

- **Axis 1 — settlement:** `unsettled → settled`. Only E1 moves
  this axis. Nothing else ever marks an occurrence paid.
- **Axis 2 — hold:** `engaged → extended (tail) → released`, with
  `release_reason ∈ {confirmed_payment, flagged_paid,
  observed_match, manual, window_end, cap_unsettled}` recorded at
  release. `flagged_paid` is the one addition to the 12-R(f) enum
  (§2.3).

An occurrence that is `released ∧ unsettled` is the
released-unconfirmed state the settled policy already describes;
it can still upgrade to `settled` on a late verdict or flag, with
no funds effect (the money was freed on schedule; the record
catches up). Settlement is terminal per occurrence: a second
verdict on a settled occurrence is recorded as corroboration and
fires nothing twice (§3.4).

**Evaluation triggers** (when the tail re-evaluates): the settled
detector triggers carry this unchanged — transfer-sync insertion
of a relevant row, a user flag/verdict, business-day rollover
during the tail, and the daily re-evaluation of decision 25. The
tail is event-driven first and clock-driven second, so a flag
landing at 21:00 ends an extension the same evening, not at the
next daily pass.

### 1.3 The four cases Louis asked about, exactly

**Case A — withdrawal observed AND flag arrives.** The flag is an
attestation; if it names the withdrawal (user confirms a proposed
allocation, or flags the item with the row attached), the
occurrence settles E1: `release_reason = confirmed_payment`, an
observation row is written (decision 12's append-only table,
`source = 'allocation_confirm'` or `'hint_confirm'`), the
allocation is recorded (§3.3), and if the hold is engaged or in
its tail it releases immediately — a confirmed payment is the
settled early-release trigger (decision 11). If the flag arrives
without naming a row but a unique matching withdrawal is in the
span, the engine links them (§2.4) and the result is the same.

**Case B — withdrawal observed, NO flag arrives.** The occurrence
stays `unsettled`. The withdrawal is E3 signal iff it *plausibly
funds this occurrence*: it is a `fiat_withdrawal` (or manual
withdrawal) row, on the same account, inside the occurrence's
12-R span (window open through tail cap), and any of: (a) it
single-matches the item's expected amount; (b) it participates in
a proposed bundle containing this occurrence (Q2); (c) its amount
is ≥ the item's expected amount (a plausible lump that could
contain it, unproposed because ambiguous). At window end the
tail attaches and extends 1bd at a time, re-evaluating on each
trigger, to the +2bd cap; the decision-11 hint / Q2 proposal
stays live and answerable the whole time ("You withdrew $2,537
on Dec 30 — was that for Rent, Visible, and Zoho?"). At the cap:
release, `release_reason = cap_unsettled`, surfaced loudly as
settled nowhere — "released without a confirmed payment," the
proposal still answerable afterward, a late confirm upgrading
the record to attested exactly as the settled clarification
describes. **The unflagged withdrawal never settles the
occurrence, at any point, at any confidence.** Its amount being
exactly right is not the user's word, and on this premise the
user's word is cheap to give and was designed to be asked for.

**Case C — flag arrives, NO withdrawal observed.** The flag
settles the occurrence on its own: `release_reason =
flagged_paid` (or `confirmed_payment` if the user attaches a row
at flag time). This case is *common*, not an edge: the user
withdraws Tuesday, flags Tuesday night, and the 24h sync doesn't
see the row until Wednesday — the flag legitimately precedes the
ledger. It is also the case where the user paid from bank funds
that never transited this account in the window (against decision
6's expectation, but the journal is the user's to keep). If a
matching withdrawal row arrives later, the engine retro-links it
(allocation with `origin = 'retro_link'`, state `confirmed`,
audit `transfer_retro_linked`) and the pairing observation is
written *then* — the retro-link teaches the matcher; the flag
alone, with no row, teaches nothing about amounts or days because
there is no outflow signature to learn from. If no row ever
arrives, the flag stands alone in the audit, visibly uncorroborated
and fully effective. The user's attestation is the journal of
record; corroboration is bookkeeping.

**Case D — neither.** E4. Release at window end,
`release_reason = window_end`, no tail, no flag in the copy. On
the corrected premise this class is *small*: a user following
Louis's model generates a withdrawal row or a flag for nearly
every paid occurrence, so a zero-signal occurrence means the
payment happened entirely outside the model (paid from other
money, never withdrawn, never flagged) — precisely the residue
(e) was written for, now correctly sized instead of assumed to
be the common case.

### 1.4 Why the band does not extend to withdrawals in v1

The natural symmetry argument — a $25 `fiat_withdrawal` is as
observed as a $25 `cardspend`, so band condition (4)-style
uniqueness should auto-release on it — fails on two facts.
First, the acts differ: a cardspend *is* the payment; a fiat
withdrawal is a funding act one step removed from the payment,
and decision 6's model names the flag as that step's journal.
Second, a false settle here poisons two records, not one: the
occurrence's paid state, *and* the decision-15b adjusted run,
whose add-back set is attested matches only (§3.5) — a coincidental
withdrawal auto-credited to an item would suppress a genuine
coverage-loss alarm for its neighbours, the expensive direction
twice over. E3 + a one-tap proposal gets the user the same
release with one tap and keeps both records clean. I recommend
the band stays cardspend-only in v1; whether an established,
flag-confirmed withdrawal pattern may earn band treatment later
is Louis's call (§5, Q-A) — it is a trust-policy question, not an
engineering one.

### 1.5 Exact additions for Q1

`release_reason` enum: add **`flagged_paid`**. (A confirmed
allocation or confirmed hint releases as `confirmed_payment`; a
bare flag, unlinked at flag time, releases as `flagged_paid`. The
distinction is the trust accounting: one has an outflow attached,
the other is pure attestation.)

New audit events (decision-9 log), payloads scoped
`(item_id, account_id, occurrence)`:

- `occurrence_flagged_paid` — {flagged_amount, linked_transfer_id
  | null, late: bool} (late = flag arrived after release).
- `transfer_retro_linked` — {transfer_id, allocation_id} when a
  row corroborates an earlier bare flag.
- `hold_extended_unsettled` (existing) — payload gains
  `evidence_class: 'E3'` and `signal_transfer_ids: [...]`, so a
  tail extension always names the rows that caused it.
- `hold_released_cap` (existing) — unchanged; E3-at-cap and
  below-band-E2-at-cap both land here, distinguished by the
  extension events behind them.

Copy follows 12-R(f): bill-first. E3 tail copy: "Still holding
$25.00 for Visible — $25.00 left this account on Sep 17, but it
hasn't been confirmed as this bill's payment." Never "paid,"
never a named purpose for an unattributed row.

---

## 2. The manual flag — what it writes

Decision 22 makes the flag a primary path, so it gets a precise
definition. The flag is a user act on an *occurrence* (not the
item in general), available whether or not a hold is armed —
flagging is a budget-journal act that also feeds decision-12
learning and 15b's settled-occurrence removal; its hold-release
effect exists only when a hold is engaged or tailing.

A flag writes, atomically, from the single Python writer:

1. The occurrence's settlement axis: `settled`, with
   `settled_by = flag`, timestamp, and an optional
   `flagged_amount` (defaults to the item's expected amount; a
   flag for less than the expected amount minus 11b tolerance
   records a *partial* flag — the settled portion is credited in
   the 15b adjusted run, the occurrence does **not** settle, and
   the tail, if any, continues on the remainder).
2. An append-only observation row (`expense_payment_observations`,
   `source = 'manual_flag'`) snapshotting expected amount,
   flagged amount, occurrence due date, and the linked transfer
   id or null — snapshots mandatory because sync revises rows in
   place (§0).
3. If a transfer is linked: an allocation row (§3.3) with
   `origin = 'user_flag'`, state `confirmed`.
4. Audit `occurrence_flagged_paid`.
5. If a hold is engaged/tailing: release per Case A/C.

**Unflag.** A flag is a user write and must be retractable: an
unflag before release cleanly reverses settlement and any linked
allocation; an unflag after release corrects the record
(occurrence returns to `unsettled`, allocation voided) but claws
back no funds — the settled discipline from the auto-release
memo: releases stand, records correct. Both directions are
audited. A retracted flag writes a contradicting observation;
it does not delete the original (append-only means append-only).

---

## 3. Q2 — Lump allocation mechanics

### 3.1 Candidate generation

The engine runs on insertion (or amount revision) of a
`fiat_withdrawal` or manual-withdrawal row W (amount A in USD,
`amount_usd` non-null, time T), per account. Candidates are
**unsettled occurrences on the same account** whose expected
amount (the 11b baseline) could be inside the lump:

- the occurrence's 12-R span contains T (withdrawal inside the
  window — including a funding withdrawal that lands in the
  before-span, which is decision 6's transfer-in-time case), or
- the occurrence's anchor falls within [T − 2bd, T + 7 calendar
  days] — Louis's "bills due in the same week," plus a small
  late-side allowance; a withdrawal slightly ahead of window open
  (withdraw on the 1st for a bill due the 5th, window opening the
  3rd) is a funding withdrawal and must be a candidate.

Candidate count is naturally small (a week's armed/listed bills,
typically ≤ 8; hard cap 12 for the enumeration below). Items with
the reinvestment flag (decision 7b) are never candidates. An
occurrence already claimed by a *confirmed* allocation is out;
one claimed by a *pending proposal* stays in its bundle only —
bundles never overlap (§3.4).

### 3.2 Subset-sum: when a proposal fires, and when it must not

Enumerate all subsets of candidates (≤ 2¹² = 4,096 — trivial) and
sum expected amounts, in cents, exactly.

- **Exact, unique.** Exactly one subset sums to A → **propose
  that bundle** as a single decision-11 hint: one confirm, one
  reject, for the whole set. Never one prompt per item — the
  system did the homework; the user answers one yes/no.
- **Exact, ambiguous.** Two or more subsets sum to A → **no
  proposal.** The engine cannot know which explanation is true,
  and offering a coin-flip bundle invites a one-tap false
  attestation — worse than no offer, because a confirmed wrong
  bundle settles items that weren't paid (false-covered in the
  record) and add-backs money in the 15b run that wasn't those
  bills' funding. The withdrawal sits in the unallocated pool;
  each user flag against it draws down the residual and the
  engine **re-runs on the residue**: user verdicts disambiguate,
  and the remainder often becomes unique (§4, Example 2).
- **Near-match.** No exact subset, but a unique subset whose
  every member is within its own 11b tolerance of its observed
  share and whose total is within the summed tolerances of A →
  propose with per-item deltas shown ("$2,540 — $40 more than
  usual"), per 11b. Uniqueness is judged tolerance-aware: if a
  second subset also fits within tolerance, it is ambiguous and
  nothing is proposed.
- **Over-withdrawal (remainder).** No subset sums to A, but a
  unique subset achieves the maximum subtotal S < A → propose
  that subset **with the remainder shown as a first-class
  figure**: "covers Rent $2,500 + Visible $25 = $2,525; $75 of
  this withdrawal isn't assigned to a bill." The remainder stays
  in W's unallocated pool (§3.3), available for later flags and
  later proposals (a bill whose window opens after T can still
  draw on it). A tie at the maximum subtotal → ambiguous → no
  proposal.
- **Under-withdrawal.** A is smaller than the candidate total
  and no subset sums to A: the max-subtotal rule above is the
  only proposal path, and list order plays **no** role. Silent
  list-order allocation was considered and is rejected outright:
  it would manufacture settled states from a sort order that
  decision 24 explicitly forbade over-claiming as the user's
  considered choice. If no proposal fires, the lump waits for
  flags; flags allocate in whatever order the user chooses,
  because flags are attestations and proposals are not.

A proposal, once made, is a bundle: atomic verdict, one row per
member (§3.3), `bundle_id` shared. Bundle atomicity is
deliberate — a bundle with one wrong member is rejected whole,
and the user flags the right members individually. That is the
fine tool; the bundle is the fast one.

### 3.3 The allocation record

Allocations are mutable settlement bookkeeping, so they are a
fourth data home beside decision 12's three (config /
observations / learned profiles) — they are **not** observations,
which are append-only verdicts, and they never live on the item
(learned state never enters item sync, per decision 12). New
table, `reporting.expense_payment_allocations`, written only by
the single Python writer; Rust reads it as plain data. One row
per (withdrawal, occurrence) pair:

| Field | Notes |
|---|---|
| `id` | PK |
| `user_id`, `account_id` | scope, per the standing rule |
| `transfer_id` | FK → `account_transfers.id` — the **local PK**, never `external_id` (§3.4) |
| `item_id`, `occurrence_id` | the occurrence/settlement record of 12-R(f) |
| `amount_allocated` | snapshot of the item's expected amount at proposal/flag time — the figure the subset sum was checked against; baselines drift, sums must not retro-move |
| `state` | `proposed` / `confirmed` / `rejected` / `superseded` / `voided` |
| `origin` | `engine_subset` / `user_flag` / `retro_link` |
| `bundle_id` | nullable; groups one proposal's rows (null for direct flags) |
| `confidence` | the bundle's 11c-style score, display only |
| `created_at`, `resolved_at`, `resolved_by` | user id or `system` (supersede/void) |

The withdrawal's **unallocated residual is derived, never
stored**: `A − Σ(confirmed) − Σ(proposed)` over its allocation
rows. Pending proposals *reserve* against the residual, so two
bundles can never claim the same dollars; a rejection frees its
reservation instantly (§3.5).

### 3.4 Idempotency under in-place upsert

Three hazards, three guards:

1. **Re-sync duplicates.** Sync never creates a second transfer
   row (unique `(account_id, external_id)`), and allocations key
   on the stable local `transfer_id`, so a re-sync cannot
   duplicate an allocation. Manual rows have no `external_id`
   but also never re-sync; they allocate by the same local key.
2. **Engine re-runs.** The engine is deterministic on its
   inputs; a bundle's identity is the hash of `(transfer_id,
   sorted occurrence ids, snapshotted amounts)`. Before
   proposing, the engine checks for an existing bundle with that
   identity in any state and does nothing if one exists. A
   rejected bundle is therefore never re-proposed in identical
   form (decision 11's reject discipline, enforced structurally),
   and a confirmed bundle never re-fires its settlement effects —
   settlement is a state transition, and `settled` is terminal
   (§1.2).
3. **Amount revision.** If `_apply_update` changes W's amount
   under existing allocations: `proposed` rows → `superseded`
   (audit `allocation_superseded`), the engine re-runs on the
   revised amount and may propose anew; **`confirmed` rows stand**
   — the user's attestation outranks a sync revision — with an
   `allocation_amount_mismatch` audit event recording the
   discrepancy for the user to unflag if Coinbase's revision is
   the truth and their memory was wrong. Deleting a manual
   transfer that carries allocations voids them
   (`allocation_voided`); an occurrence whose *only* settlement
   ground was a voided allocation returns to `unsettled`, and a
   release it already caused stands (records correct, funds
   don't claw back).

### 3.5 Reject semantics, and the 15b seam

**Rejecting a proposed bundle:** every row in the bundle →
`rejected`; the reservation frees and W returns **fully** to the
unallocated pool; a reject observation is written per member
pairing (that item × that withdrawal is a *false* pairing — it
teaches, negatively, exactly as decision 11's reject does); the
rejected (W, subset) identity is never re-proposed. The engine
*may* then propose a **different** subset for the same W if one
now qualifies uniquely — the rejection killed one explanation of
the lump, not the lump. The members of a rejected bundle remain
individually flaggable against W's residual.

**Confirming a bundle:** per member — occurrence settles
(`confirmed_payment`), observation written
(`source = 'allocation_confirm'`), hold releases if engaged or
tailing, and the member enters the 15b add-back set.

**The 15b seam, stated honestly.** The adjusted run credits only
*attested* matches — confirmed hints, confirmed allocations,
flags. A proposed-but-unconfirmed bundle credits nothing, so in
the interval between sync and the user's verdict, a
withdrawal-funded payment can still flip a neighbour in the
adjusted run. Crediting *inferred* matches instead would let a
coincidental withdrawal suppress genuine alarms — the expensive
direction — so the seam is the price of soundness, and it is
mitigated, not hidden: the flip notice and the allocation
proposal arrive from the same sync pass and can ride the same
surface ("this withdrawal left Visible uncovered — if it was
for Rent, Visible, and Zoho, confirm and this resolves"), and
one tap closes both. Flag-first users (Case C) never see the
seam at all: their retro-link confirms inside the same pass
that first evaluates the flip.

---

## 4. Worked examples

**Example 1 — the clean lump (unique exact).** Rent $2,500.00
due Fri Jan 2; Visible $25.00 due Jan 5; Zoho $12.00 due Jan 6.
A `fiat_withdrawal` of **$2,537.00** posts Dec 30. Candidates:
all three. Subsets summing to 2,537: {2500, 25, 12} — unique.
One proposal: "You withdrew $2,537 on Dec 30. Was that for Rent
($2,500), Visible ($25), and Zoho ($12)?" Confirm → three
occurrences settle `confirmed_payment`, three observations,
holds release. This is Louis's model working exactly as he
described it, with one tap of user effort.

**Example 2 — ambiguity, dissolved by a flag.** Items: Groceries
$37.00, Visible $25.00, Zoho $12.00, all due the same week. A
withdrawal of **$37.00** posts. Subsets: {37} and {25, 12} —
ambiguous → **no proposal** (offering either would be a coin
flip dressed as homework done). The user flags Zoho against the
withdrawal: allocation `user_flag`, $12 confirmed, residual
$25. Engine re-runs on the residue: {25} is now the unique exact
subset → proposes Visible. One flag turned an unanswerable lump
into two clean verdicts, and the engine never guessed.

**Example 3 — over-withdrawal with remainder.** Withdrawal
**$2,600.00**; candidates Rent $2,500, Visible $25. No exact
subset; unique maximum subtotal $2,525 → proposal shows the
remainder as its own line: "$75 of this withdrawal isn't
assigned to a bill." Confirm → both settle; $75 stays in W's
pool. When a $75 item's window opens the following week, it is a
candidate against the residual — the pool outlives the week it
was withdrawn in.

**Example 4 — under-withdrawal, no proposal.** Withdrawal
**$300.00**; candidates Internet $250, Phone $100. No subset sums
to 300; maximum subtotal $250 is achieved uniquely by {Internet}
→ the engine *may* propose Internet with a $50 unassigned
remainder shown. If Louis prefers silence here (the user may
have meant $300 split across both), that is a copy/scope call —
flagged in §5, Q-B. Either way nothing allocates without a
verdict, and list order never decides.

**Example 5 — flag first, row later (Case C end-to-end).** The
user withdraws $2,500 Tuesday for rent and flags Rent paid
Tuesday night; the sync hasn't run. Occurrence settles
`flagged_paid` at flag time; the engaged hold releases early.
Wednesday's sync inserts the $2,500 row; the engine finds a
settled occurrence with a bare flag and a unique unallocated
matching withdrawal in span → retro-link allocation
(`origin = 'retro_link'`, `confirmed`), audit
`transfer_retro_linked`, pairing observation written. No second
release event, no double settle — the state machine was already
at `settled`; only the bookkeeping caught up.

**Example 6 — withdrawal, silence, cap (Case B end-to-end).**
Visible $25.00, armed. A $25.00 `fiat_withdrawal` posts inside
the window (the user moved money to the bank to pay by check and
never flags). Window end: E3 signal → tail extends; hint live.
No verdict by +2bd → release, `cap_unsettled`, copy names the
unconfirmed withdrawal without calling it the payment. The user
confirms a week later → record upgrades to attested
(`allocation_confirmed` with `late: true` in the audit), the
matcher learns the pairing, and no funds were ever held hostage
to the user's inbox.

---

## 5. Recommendations and questions for Louis

**Recommendation Q1.** Adopt the evidence-class reframe:
12-R(e)'s item-level channel test is replaced by per-occurrence
evidence (E1–E4, §1.1); the tail attaches on E3 signal and only
there; E1 (hint confirm, allocation confirm, flag) is the only
settling ground for withdrawal-funded items; the band stays
cardspend-only in v1; `flagged_paid` joins `release_reason`;
events as listed in §1.5. Net effect on the settled design: the
(e) class shrinks to genuine silence, which on Louis's model is
the rare case (e) always claimed to be about.

**Recommendation Q2.** Adopt the allocation engine as specified:
unique-subset proposals only (exact, tolerance-aware near, or
unique-max-subtotal with the remainder shown), ambiguity →
silence + flag-driven disambiguation with residue re-runs,
bundle-atomic verdicts, the `expense_payment_allocations` table
with derived residual, and the idempotency guards of §3.4.
Nothing in Q2 ever settles an item without a user verdict or
flag — decision 11b holds throughout, mechanically.

**Genuinely Louis's calls:**

- **Q-A.** May an established *withdrawal* pattern (an item whose
  lump allocations the user has confirmed several times) ever
  earn exact-signature-band auto-release, as cardspend has? My
  recommendation is no for v1 (§1.4); it is a trust-policy call
  about how far attestation-by-history extends, and it is his.
- **Q-B.** Example 4's subtotal proposal (unique max subtotal
  below the lump, remainder shown): offer it, or stay silent
  whenever the lump doesn't fully explain itself? I lean offer —
  it is labelled, remainder-first copy, and rejectable — but it
  is the one proposal shape that could be *wrong about intent*
  rather than merely incomplete, so it deserves his eye.
- **Q-C (small).** The (e) amendment itself: replacing "items
  with no observable channel" with per-occurrence evidence
  changes the letter of a settled decision. The principle
  (no extension on zero information) is preserved and, I argue,
  only now correctly implemented — but the record should show
  Louis blessing the change of letter, not just the committee
  preferring it.

## 6. Failure modes, collected

- **Round-number collisions** ($25 + $12 = $37 vs. a $37 item):
  ambiguity → no proposal. By design; the cost is a flag's worth
  of user effort, the benefit is no false attestation.
- **Twin items** (two $25 bills due the same week, one $25
  withdrawal): single-match is not unique → no proposal, no
  band; a flag resolves it in one tap.
- **Coincidental lump** (withdrawal for a car repair that happens
  to equal a subset sum): proposed, rejectable, and a reject
  permanently suppresses that pairing. The worst case is one
  unwanted hint — never a false settle, because proposals don't
  settle.
- **Confirmed-then-revised amounts** (§3.4): confirmed stands,
  mismatch audited; proposed supersedes and re-runs.
- **The 15b seam** (§3.5): a neighbour flip notice can precede
  the user's allocation verdict by one sync-to-verdict interval;
  mitigated by same-surface proposal, never by crediting
  inference.
- **NULL `amount_usd` rows** (non-USD-native wallets): invisible
  to the engine, visible to the user, flaggable. The engine's
  silence here is honest — it cannot sum what it cannot price.
- **Paper accounts:** transfers there are an internal ledger and
  manual entries exist; the same state machine applies with
  `source` doing the provenance work. No special casing beyond
  what the row already carries.

*Member B, reframe round. No code was changed; all code
references are read-only verification against main.*
