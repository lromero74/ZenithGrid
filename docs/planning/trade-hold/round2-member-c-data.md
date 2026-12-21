# Trade Hold Committee — Round 2, Member C Memo (Data Model & Surfaces)

**Question (Louis, Dec 19 ~00:01 PST; DECISIONS.md #12):** confirmed payment hints
(decision 11) build a per-item history of actual pull dates and amounts. Use that
history to learn each bill's real shift behavior and cadence, predict actual pull
dates, and propose config corrections for user approval. Nothing rewrites config
silently.

**Lens:** data model and surfaces. Design only; no code was changed.
**Read against:** DECISIONS.md in full (esp. 3, 4, 8, 9, 10, 11, 11b, 12), the
round-1 memos and SYNTHESIS.md, and the canonical clone: `ExpenseItem` and
`AccountTransfer` in `backend/app/models/reporting.py`, `expense_service.py`,
`expense_schedule.py`, and the link-group sync in
`backend-rs/src/routes/reports/sync_to_linked.rs`. Note: as read today, the
round-1 trade-hold columns (`trade_lock_*`, the decision-4 shift rule) are not
yet on `ExpenseItem` — this memo designs learned state to land alongside them,
not inside them.

---

## 1. Principles (data lens)

**1.1 There are three kinds of truth in this feature, and they must live in
three different places.** (a) *Configured* truth — what the user says the bill
is (schedule, amount, shift rule): lives on `ExpenseItem`, syncs across linked
goals. (b) *Observed* truth — what actually happened (a spend, a date, a user's
yes/no): append-only evidence, per account, never syncs. (c) *Learned* truth —
statistics distilled from observations (expected amount, usual shift, typical
interval): a rebuildable cache of (b), keyed per item **and** per account.
Every design error available here comes from storing one kind in another kind's
home: learned values in config columns get synced and edited as if the user
wrote them; observations in config get overwritten; config in the evidence store
gets "corrected" by inference. Keep the three apart and most of Louis's
requirements fall out for free.

**1.2 A confirmation is an attestation; an unconfirmed match is a rumor.**
Decisions 10–11 draw this line for hold release. It applies with double force
to learning, because learned state is *durable*: a rumor that gets written into
a profile quietly becomes the premise of every future hint, prediction, and
proposal. The evidence base for learning is confirmed observations only.
Rejected pairings are also evidence (negative evidence — decision 11 already
requires remembering them so a spend is never re-offered for the same item).

**1.3 We never learn a "merchant." We learn an item's payment pattern.** The
probe (decision 10d) settled that no merchant string exists anywhere in our
data. Two items can be the same merchant (two Zoho subscriptions); one item can
change merchants without changing its name. Schema and copy must say "this
item's payments," never "this merchant's behavior," or the first time a user
has two items at one merchant with different pull behavior, the model will
appear to contradict itself. Louis's word is "merchant"; the schema's word is
"item." Flagging this as a naming correction, not a scope change.

**1.4 Learned state is a cache, not a record.** Anything in the learned profile
must be recomputable from the observation history. If it can't be recomputed,
it's either config (belongs on the item) or an audit fact (belongs in the
decision-9 log). This property is what makes the edit/delete semantics in §5
safe instead of scary.

**1.5 Proposals are a work queue, not a state of the item.** A proposal has a
lifecycle, evidence, and a decision; the item has none of those. Proposals get
their own table, their own statuses, and a compare-and-swap on acceptance
(§4). The item only ever changes through the same write path a manual edit
uses — an accepted proposal is a *suggested edit that the user applied*, not a
second config system.

---

## 2. What gets stored per hint verdict — the observation record

One row per hint verdict (confirm **or** reject), in a new table
`reporting.expense_payment_observations`:

| Column | Notes |
|---|---|
| `id` | PK |
| `item_id` | FK → `expense_items.id`, ON DELETE CASCADE (working state; see §5 for why the audit log is the indestructible copy) |
| `account_id` | FK → `trading.accounts.id`, **NOT NULL**, copied from the account whose outflows produced the match — never inferred from user or goal (repo hard rule; the round-1 contamination class) |
| `user_id` | FK → `auth.users.id`, NOT NULL (matches every other reporting table) |
| `transfer_id` | FK → `account_transfers.id`, ON DELETE **SET NULL** (analysis link, per the repo's FK doctrine in AGENTS.md) |
| `transfer_amount_snapshot` | The outflow amount as seen at hint time |
| `transfer_occurred_at_snapshot` | The outflow timestamp as seen at hint time |
| `expected_date` | The scheduled occurrence date the hint was matched against |
| `expected_amount` | The item's configured/derived amount at hint time |
| `verdict` | `confirmed` / `rejected` |
| `source` | `live_hint` / `backfill_hint` (provenance differs; evidentiary weight after confirmation does not) |
| `created_at` | When the user decided |

Why snapshots when a `transfer_id` FK exists: transfer sync **upserts in
place** (`transfer_sync_service._apply_update` refreshes amount/date when
Coinbase corrects a row). An observation that only joins through the FK would
silently rewrite its own history the day a transfer row is corrected. The
observation must remember what the user actually saw when they tapped yes.
The FK is for traceability ("show me that spend"), the snapshots are the
evidence.

Two uniqueness rules, enforced in the matcher (and defensible as constraints):
a transfer may appear in at most one **confirmed** observation across all items
(a spend pays one bill; decision 11's "the spend may still match a different
item" applies to *rejected* pairings and to unconfirmed candidates, not to a
spend already confirmed as item A's payment). A `(transfer_id, item_id)`
rejected pairing is never re-offered — that check is a lookup in this table,
which is the second reason rejections are stored, not just dismissed in the UI.

Every confirm/reject also appends to the decision-9 audit log (event types
`hint_confirmed`, `hint_rejected`, with item name + amount + dates snapshotted
into the event). Decision 11 already puts confirmations in the log because they
can release a hold early; rejections belong there too, because "why did the
hints stop offering this spend?" is the same class of question as "why didn't
my bot trade on the 12th?"

## 3. Where learned state lives — a separate profile table, per (item, account)

**Recommendation: a separate table, `reporting.expense_learned_profiles`, one
row per `(item_id, account_id)` (unique constraint on the pair). Not columns on
`ExpenseItem`.** Three independent reasons, any one sufficient:

1. **Sync.** Link-group sync copies an explicit field list
   (`ITEM_SYNC_FIELDS`: insert at sync_to_linked.rs:429–457, update at
   :476–497) — config fields only. The codebase already has a stated doctrine
   for observed state: `savings_current_balance` is reset to 0 on sync-insert
   and excluded from sync-update, annotated "Saved balances are per-account"
   (goal_links.rs:43) and "never the saved-so-far balance" (sync_preview.rs:177).
   Learned state is exactly that class of data. Columns on `ExpenseItem` would
   sit one careless field-list edit away from being copied to a sibling item on
   another account; a separate table keyed by account cannot be swept up by
   item sync at all. **The exclusion rule, stated for the build: no
   observation, profile, or proposal table participates in link-group sync, in
   either stack's field list (Rust `sync_to_linked.rs` and Python
   `report_link_service.py`), and a test asserts the sync field lists contain
   no learned-state identifiers.**
2. **Cardinality and binding.** `ExpenseItem` binds to an account only
   indirectly, via `ReportGoal.account_id` (reporting.py:155) — which is
   nullable *and mutable*. A learned profile is meaningless without the account
   whose outflows taught it. Keying the profile by `(item_id, account_id)`
   makes the binding explicit and makes a goal rebind safe by construction:
   rebind the goal and the item simply has no profile for the new account;
   learning restarts there; the old profile stays attached to the old account
   until item deletion cleans it up. Per-item-only keying would smuggle one
   account's evidence into another account's predictions — the contamination
   class again, wearing a statistics costume.
3. **Lifecycle.** The profile has reset/decay/provenance semantics (§5) that
   config columns shouldn't carry, and the item table is already the wide-row
   config pattern. Observed state in config storage is how "the system changed
   my bill" bugs are born.

**Per-user keying is wrong** for the same reason per-item-only is: a user's
second account (paper vs live) would inherit evidence from the first. Per
(item, account) is the only scoping consistent with the repo's hard rule.

**Profile contents** (all rebuildable from observations, §1.4):

| Column group | Contents |
|---|---|
| Amount facet (11b) | `learned_amount` (latest confirmed baseline), `amount_basis` (the item's configured amount when learned), `amount_n` |
| Shift facet | `learned_shift` (`prior_business_day` / `next_business_day` / `none_observed`), `shift_for`, `shift_against` (counts, not just a verdict — thresholds stay a read-time policy, not a schema fact), `shift_basis` (frequency + due_day + due_month snapshot) |
| Cadence facet | `observed_interval_days` (median of confirmed intervals), `interval_n`, `cadence_basis` (frequency + frequency_n + frequency_anchor snapshot) |
| Bookkeeping | `confirmed_count`, `last_observed_at`, `updated_at` |

**Stored profile, not derived-on-read — a deliberate exception to my round-1
position, and the distinction matters.** Round 1 derived *window state* because
it is a pure function of config + clock: cheap, deterministic, identical in
both stacks. Learned statistics are none of those: medians and shift counts
over an observation window, computed at *write time* by one authoritative
Python writer (the hint-verdict path), then read as plain data by every
consumer — including the Rust report path, which must display predicted pull
dates without re-implementing the statistics (the Python/Rust parity burden
that already bit the coverage waterfall). One writer, many readers, no parity
surface. If the profile row is ever lost or distrusted, it is deleted and
rebuilt from observations; nothing else in the system can say that.

**Trailing window:** profile statistics compute over the trailing ~13 months
of confirmed observations. Merchants change processors and banks change
posting habits; a shift rule learned in 2026 must not govern 2028. Raw
observations are kept indefinitely (they are audit evidence); only the
profile's input window decays.

## 4. The proposal lifecycle as data

Third table: `reporting.expense_schedule_proposals`.

| Column | Notes |
|---|---|
| `id`, `item_id`, `account_id`, `user_id` | Same scoping as observations; account_id NOT NULL |
| `proposal_type` | `shift_rule` / `cadence` / `due_day` / `amount_baseline` |
| `config_snapshot` (JSON) | The item's relevant config values **at generation time** |
| `proposed_config` (JSON) | What the system suggests writing |
| `evidence` (JSON) | Observation ids + a pre-rendered one-line summary ("3 of last 4 pulls landed the prior business day when the 16th fell on a weekend") — the surface shows this verbatim; no surface re-derives it |
| `evidence_watermark` | `confirmed_count` of the profile at generation time (drives the no-nag rule below) |
| `status` | `proposed` / `accepted` / `edited` / `dismissed` / `superseded` / `expired` |
| `applied_config` (JSON, nullable) | What was actually written on acceptance — differs from `proposed_config` exactly when status is `edited` |
| `created_at`, `decided_at` | |

Lifecycle rules:

- **Accept is compare-and-swap.** The accept transaction re-reads the item and
  verifies the fields in `config_snapshot` still match. If the user (or a sync,
  or another accepted proposal) changed the item since generation, acceptance
  is refused — "this item changed since the suggestion" — and the proposal is
  marked `superseded`. Applying a stale suggestion to a changed item is the
  one way this feature can *create* the config errors it exists to fix.
- **Edited acceptance is first-class.** Louis's proposal text says "accepted,
  edited, or dismissed." If the user accepts with a modification (proposal says
  prior business day, user picks next; proposal says due day 15, user sets 14),
  status is `edited` and both `proposed_config` and `applied_config` are kept.
  The delta is signal: the generator must not re-propose a value the user
  already edited away from, any more than one they dismissed.
- **Dismissal has memory.** A dismissed (or edited-away) proposal for the same
  `(item_id, proposal_type, proposed value)` does not regenerate until the
  profile's `confirmed_count` has advanced past `evidence_watermark` — new
  evidence earns a new ask; the same evidence never earns a second one. And
  generation first compares proposed vs. *current* config: if they're already
  equal (user set it manually), no proposal exists to make.
- **Supersede on config change.** Any write to an item's schedule fields
  (manual edit, sync-in, another proposal's acceptance) supersedes its open
  proposals. Their snapshots are stale by definition.
- **Audit.** Every transition appends to the decision-9 log
  (`proposal_created` / `proposal_accepted` / `proposal_edited` /
  `proposal_dismissed` / `proposal_superseded`), with the evidence line
  snapshotted into the event. The proposals table is the queue (mutable
  current state); the log is the narrative (append-only). A month later,
  "why did Visible's due day change on Jan 3?" must be answerable as "proposal
  #7, accepted by you, evidence: …" — without the log entry, a proposal-made
  change is indistinguishable from a manual edit, and the feature's core
  promise ("nothing rewrites config silently") becomes unverifiable after the
  fact. The log is what makes the promise auditable rather than aspirational.

**Minimum evidence (data-side condition):** no proposal generates on fewer
than **3 confirmed observations** for the facet it concerns, with the pattern
holding in a majority of them. One observation is an anecdote — Louis's own
framing in decision 12. The counts live on the profile (`shift_for` /
`shift_against`, `interval_n`) precisely so this threshold is policy, tunable
without a migration.

## 5. Edit, delete, and manual-override semantics

The facet-basis snapshots on the profile (§3) do the heavy lifting. Each
learned facet remembers the config it was learned *under*; on read, if the
item's current config no longer matches a facet's basis, that facet is treated
as stale — ignored by the matcher and the predictor, not deleted. The
observations underneath are untouched (they remain true statements about the
past). Concretely:

- **User edits the amount:** amount facet goes stale (basis mismatch); matcher
  tolerance re-anchors to the new configured amount until new confirmations
  arrive (decision 11b's ratchet restarts from config, which is the user's
  freshest statement). Shift and cadence facets survive — a price change says
  nothing about pull timing.
- **User edits due_day / due_month:** shift facet goes stale; cadence facet
  survives (interval is anchor-relative, not day-of-month-relative).
- **User changes frequency or the every_n_days anchor:** cadence and shift
  facets both go stale. The pattern was learned under a different regime;
  carrying it over would be fiction.
- **User manually sets the decision-4 shift rule:** that *is* config; the
  proposal generator compares learned vs. configured, so if they agree, no
  proposal; if they disagree, a proposal may still be generated — but the
  item's shift field needs provenance the build should record (user-set vs.
  proposal-applied), because a rule the user typed deliberately deserves a
  higher evidence bar before the system argues with it. My recommendation:
  proposals against a user-typed shift rule require one additional confirming
  observation beyond the normal threshold. (Flagged as a Louis question in §8;
  the schema cost is one nullable provenance column beside the shift rule.)
- **Item deleted:** observations, profile, and proposals CASCADE with the item
  (they are working state with no meaning detached from it). The decision-9
  audit log must **not** cascade: its rows carry item_id as a plain reference
  plus an item-name snapshot, no FK (or SET NULL), so the narrative survives
  deletion — the same split the repo already uses (hard records RESTRICT,
  analysis/audit links SET NULL, derived data CASCADE; AGENTS.md).
- **Goal's account rebound:** covered in §3 — no profile follows the item to
  the new account, by keying, not by cleanup code.
- **Accepted proposal, then user manually changes the schedule back:** the
  proposal stays `accepted` (history is history), config is whatever the user
  has now, facet bases stale-mark as above. No "undo learning" operation
  exists or is needed; staleness is computed, not maintained.

## 6. Surfaces

- **Items list / editor — the proposals' home.** Hints already live here via
  the per-item enrichment channel (the `waterfall_status` overlay in
  `reports_generation_router.py`, consumed by `SortableExpenseRow.tsx`). Hint
  chips, learned predictions, and proposals all attach to the same per-item
  payload — one derivation, every surface, per the repo's
  one-authoritative-implementation rule. A proposal renders as a row-level
  callout with the evidence line verbatim from the proposal row and three
  actions: Accept / Edit / Dismiss. "Edit" opens the ordinary item editor
  pre-filled with the proposed values — **not** a second editor. The user
  saving that form *is* the edited acceptance; the proposal row records
  `applied_config` from what was actually saved. This keeps exactly one config
  write path in the whole feature.
- **Budget view.** Hints with confirm/reject live here per decision 11 (this
  is where occurrences are seen). The learned prediction also displays here
  and in the item row — "expected pull Fri Dec 15 (usually a day early)" —
  because the prediction is the user-visible payoff and because decision 12's
  real consumer is the trade-hold window: when a window is anchored to a
  predicted date rather than the configured date, the hold state copy must say
  so ("holds Dec 12–18 around expected pull Dec 15"). A window that silently
  moved would fail decision 9's "why" test. Proposals themselves stay out of
  the budget view's coverage block: a hint is a yes/no (fits the view's
  rhythm); a proposal is a considered decision with evidence (belongs with
  the item's editing surface). At most, a quiet "1 schedule suggestion"
  pointer on the item, linking to the items list.
- **The generated report — baked pointer only; decision 8's alignment rule
  does not transfer.** Decision 8 put live *toggles* in the report modal's
  chrome with exact horizontal alignment to each report row, because a toggle
  is a binary state flip against a single config entry and the association
  must be unmistakable. A proposal is not a toggle: it is a config rewrite
  with evidence, alternatives, and an edit path. Bolting Accept/Edit/Dismiss
  controls into the chrome, row-aligned, would invite one-click acceptance of
  a schedule change from inside a *snapshot document* — generated HTML whose
  "as of" range may already be stale, against an item that may have changed
  since generation (exactly what the compare-and-swap in §4 exists to
  prevent; the report surface would route around its spirit). What the report
  gets instead: a baked, static line in the item's section — "Schedule
  suggestion pending for this item, based on 4 confirmed payments" — display
  text, no controls, same as round 1's baked badge for hold state. The
  alignment rule's underlying principle (an interactive element must be
  associated with exactly one item, unambiguously) is fully satisfied by
  having no interactive element. If Louis later wants in-report proposal
  actions, they inherit decision 8 in full — chrome-hosted, exactly aligned,
  single config write — and I would argue against it then on the staleness
  ground above.
- **History visibility.** The observation list behind a proposal must be
  reachable from the proposal itself ("based on these 4 payments" → the 4
  rows, amounts and dates). Decision 11's no-homework principle cuts both
  ways: the user should never *need* to dig, and never be *unable* to check.
  Evidence summarized inline, full list one tap away, never required reading.

## 7. Migration and backfill — what the 118 rows can and cannot do

The production account already holds 118 synced `cardspend` rows in
`reporting.account_transfers` (plus fiat withdrawals and other types), with
`amount`, `amount_usd`, `occurred_at`, `original_type`, and a stable identity
(unique `(account_id, external_id)`). They were never user-confirmed as
matches to any item.

**What they cannot do: seed learned state.** Writing profile rows from
unconfirmed amount+date matches would launder precisely the inference
decisions 10 and 11 refused to act on into durable "learned fact" — and
learned facts drive hold windows (decision 12's stated purpose), so the
laundering would propagate into trading behavior. **The migration creates
empty tables only. No migration, backfill job, or launch script writes an
observation with `verdict='confirmed'` that a user didn't produce.** This is
my strongest condition on the whole round-2 design (§9).

**What they can do: seed the hint queue, retroactively.** On first use, run
the matcher over historical transfers against past scheduled occurrences
(occurrence dates are derivable from the existing schedule fields via the
`expense_schedule.py` helpers) and present the results as a one-time review
queue of *backfill hints*, grouped by item: "6 past pulls look like Visible —
$25.00, around the 18th." The user confirms per item-group or rejects per row;
each verdict writes a normal observation with `source='backfill_hint'`. This
solves the cold-start problem honestly: without it, shift learning needs 3+
live monthly cycles — a quarter of a year — before the first proposal can
fire. With it, Louis's Visible/Zoho history (the probe already corroborated
$25.00 on 2026-09-18 and 2026-08-19, $12.00 on 2026-09-15, by amount and date)
becomes evidence the day the feature ships — *if he says yes to each pairing*.
If he ignores the queue, nothing is learned. Nothing is learned *at* him.

Mechanics and guardrails:

- Backfill candidates are **not** observations and are not stored as such;
  they are computed at review time (or stored as un-verdicted candidate rows
  that the profile builder is forbidden to read — computed-at-review is
  simpler and cannot leak).
- Only transfers from the account the item's goal is bound to are candidates
  for that item. The 118 rows belong to one account; items bound to other
  accounts get no backfill from them.
- Collision rule from §2 applies retroactively: a transfer confirmed for one
  item in the backfill queue is withdrawn from every other item's candidate
  list immediately.
- Transfers already consumed by live-hint confirmations are excluded from
  backfill candidates (same rule, other direction).
- Schema mechanics follow repo doctrine: new tables via model + `create_all`,
  idempotent named migration under `backend/migrations/`, `setup.py` raw-SQL
  path kept in sync (AGENTS.md: two init paths). No changes to
  `expense_items` are needed for round 2 — deliberately. The round-1 columns
  (arm, window, shift rule) are a separate, already-decided migration.

## 8. Risks and open questions

**Risks (top of the list):**

1. **Inference laundering** (§7) — any path by which an unconfirmed match
   becomes learned state. Includes subtle paths: a "confirm all" button on
   the backfill queue (one tap attesting to 30 pairings is the system
   assuming, with extra steps — per-item-group confirm is the floor), and
   profile facets computed from *offered* hints rather than *confirmed* ones.
2. **Stale-proposal acceptance** — mitigated by compare-and-swap (§4); the
   failure mode without it is the feature corrupting config it was built to
   correct.
3. **Sync sweep-up** — a future field-list edit copying learned state across
   linked goals. Mitigated structurally (separate tables) plus the assertion
   test in §3.
4. **Provenance-free config writes** — if an accepted proposal's write is
   indistinguishable from a manual edit in every record except a mutable
   proposals table, the audit promise fails. The decision-9 log entries are
   the mitigation; they are not optional garnish.
5. **Profile/prediction disagreement across stacks** — mitigated by the
   single-writer stored profile (§3); reopens instantly if anyone "optimizes"
   by recomputing statistics in the Rust report path.

**Questions for Louis:**

1. Confirm the scoping call: learned state per (item, account), so the same
   bill on two accounts learns twice, independently — safety over sharing?
2. Backfill review queue at launch (grouped per item, confirm per group,
   reject per row) — or should the feature start from an empty evidence base
   and learn only live?
3. Higher evidence bar before proposing against a shift rule the user typed
   by hand (§5), or treat all config alike?
4. Proposal expiry: should an undecided proposal expire at the item's next
   occurrence (its evidence is a cycle old), or persist until decided /
   superseded?

## 9. Verdict

**Build, on two conditions.** (1) The evidence base is confirmed observations
only — no seeding, no exceptions, including at launch; backfill may *ask*,
never *tell*. (2) Learned state lives in its own per-(item, account) tables,
outside `ExpenseItem` and outside link-group sync, with the decision-9 audit
log carrying every hint verdict and proposal transition. Given those, the
proposal lifecycle (snapshot + compare-and-swap + dismissal memory +
supersede-on-edit) makes decision 12 safe to build on top of decisions 11/11b,
and the predicted-pull-date payoff for trade-hold windows is real.

*— Member C, data model & surfaces. Round 2.*
