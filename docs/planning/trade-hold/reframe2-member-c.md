# Trade-Hold Committee — Reframing Round, Member C (Data / UX Lens)

**Charge:** Reframe ruling item 2 (12-R(e), the settlement tail for items
with no observable payment channel) and design the lump-withdrawal
allocation experience, both on the corrected premise of decision 22.

**The corrected premise (decision 22), restated because everything below
hangs on it:** "most bills are paid from the bank" was a committee gloss
in decision 10's rationale, never Louis's ruling and never measured.
Louis's model: an itemized bill is paid from the trading account, or
funded by a withdrawal from it; the withdrawal may be an AGGREGATE lump
covering several bills due in the same week; and where the money moved
as a lump, the user manually flagging the item as paid is the expected
journal path. Decision 6 said this all along.

**Governing test (decision 21):** least negative surprise, false-covered
weighted well above false-uncovered. Copy rules carried through: bill
first, never system mechanics (12-R(f)); observation language, never
merchant intent (round-2 honesty rails); no invented causes (decision
27); no blame in any direction (14b); confidence for proposals shown as
evidence — counts, amounts, dates — not percentages (decision 12;
percentages belong to decision-11 hints only, per 11c's scope note).

---

## Q1 — What "no observable settlement event" means now

### 1.1 The event inventory on the corrected premise

Under the old premise, "observable channel" was a property of an ITEM:
card-paid items had one, bank-paid items didn't, and 12-R(e) carved the
second group out of the tail entirely. On the corrected premise the
inventory of settlement events is larger, and — this is the memo's
central claim — **the channel is a property of an OCCURRENCE's
evidence, not of the item.** Four event types can settle an occurrence:

1. **A direct account outflow** — a cardspend (decision 10d/10e: amount
   and timestamp, no merchant) or any other account outflow the matcher
   can pair to the item under decision 11. This is the only event type
   that can ever meet the auto-release memo's exact-signature band.
2. **An individual withdrawal** sized to the item (a fiat withdrawal
   near the item's amount, inside the window). Observable as an event;
   its identity as this item's funding is inference, offered as a
   decision-11-style hint, settled by the user's answer. (Decision 10
   noted exactly this as a possible hint and set it aside; decision 22
   promotes it to a normal path.)
3. **An aggregate lump withdrawal** covering several items. Observable
   as an event; settles nothing by itself. It settles the items the
   user allocates it to (Q2), on attestation.
4. **The user's flag** — "Mark paid" on the item. A user act the system
   records, available on every item regardless of how the money moved.
   This is decision 11's Confirm generalized to Louis's journal path:
   attestation, early-release trigger, audit-logged (decision 9).

Event types 2–4 exist for every item on the list. There is no item a
user can add for which the system has *no possible* settlement event.

### 1.2 The classes, per occurrence

Because the channel is per-occurrence, the classes are states an
occurrence lands in, not kinds of bills. The same Rent item can be
class 2 in January, class 3 in February, and class 5 in March.

| # | Occurrence state at window end | What settles it | Tail? |
|---|---|---|---|
| 1 | Direct outflow seen, exact-signature band met | Auto-release (settled policy); state released-unconfirmed | No — released at window end |
| 2 | Direct outflow seen, below band | User confirm, or cap | Yes — band-B copy (settled) |
| 3 | Withdrawal seen (individual or lump), not yet allocated/flagged to this item | User's allocation answer or flag, or cap | Yes — copy names the withdrawal (§1.4, string A) |
| 4 | Flag received at any point | The flag itself — immediate release on attestation | Ends on the tap |
| 5 | **Nothing seen, nothing flagged** | Only the cap, or a late flag | Yes — copy says nothing has shown up (string B) |
| 6 | Partly funded (lump allocated in part, decision 2) | Funded share settles on attestation; the remainder rides classes 1–5 | Remainder only |

**Class 5 is the entire residue of 12-R(e), and it is not a channel
class.** It is what remains when an occurrence produces no event of any
type: the user paid the bill entirely outside this account and never
flagged it (contrary to decision 6's expectation, but their money and
their choice), OR the bill was never paid at all, OR the item is stale
(a cancelled subscription still on the list). **The system cannot
distinguish these, and the copy must never pretend it can** — class 5
copy accuses no one of not paying; it reports an absence of evidence,
which is all it is.

Two corollaries worth stating plainly:

- **Silence is not evidence, in either direction.** A user who never
  flags item X does not thereby teach the system that X "never
  settles," and the tail must never shorten for such an item. Learning
  eats attestations only (11b/12; the auto-release memo's discipline).
  An adaptation that released chronic class-5 items at window end
  would be the system assuming a payment pattern from no observations
  at all — and the first month the assumption is wrong, it releases
  into a genuinely unpaid bill. The +2bd cap already bounds the cost
  of not adapting.
- **Lump withdrawals are categorically outside the exact-signature
  band.** Band condition 4 (unique pairing both ways) fails by
  construction: one outflow, several legitimate claims. No depth of
  allocation history changes that. The band stays a direct-outflow
  instrument; lumps settle by attestation or cap, never by observation
  alone.

### 1.3 Recommendation on the tail: retire (e), one rule for all

12-R(e) released no-channel items at window end because, on the old
premise, tailing them taxed the common case for zero information. The
premise is gone, and the pricing inverts:

- The tail's cost is idle funds for up to +2bd — the CHEAP direction
  under Louis's asymmetry (a missed DCA; "I'll wait for the next
  one").
- The tail's benefit in classes 3 and 5 is real and specific to the
  corrected premise: withdrawals post and sync late (transfer sync is
  24h, decision 31), and flags arrive late (a user journals the week's
  bills on Sunday). A hold released at window end because a withdrawal
  was still in flight, followed by a trade draining the balance before
  the user moves the money, is a false-covered failure manufactured by
  a classification error — the most expensive object in the design.
- One rule ("every unsettled occurrence tails to the same +2bd cap;
  classes differ only in copy and in what can end the tail early") is
  simpler than a per-item channel classification, and a classification
  is exactly the kind of thing that gets an occurrence wrong.

**Recommendation: strike 12-R(e) as an item-level carve-out. The tail
is occurrence-level and universal.** What survives of (e)'s instinct —
don't hold money hostage on zero information forever — is already
carried by the cap itself.

### 1.4 What the user sees — drafted strings

Placeholders in [brackets] are filled from the occurrence record.
All strings lead with the bill; the word "paid" appears only after
attestation; no string names a cause the data doesn't show (decision
27) or a merchant's intent.

**String A — tail running, withdrawal seen, item not flagged**
(item row; class 3 — the string the charge names first):

> Still holding [$2,500.00] for [Rent] — you withdrew [$2,650.00] on
> [Thu, Dec 18], and [Rent] isn't marked as covered by it yet. If that
> withdrawal was for [Rent], tap **That was for Rent** and the hold
> ends now. If it wasn't, the hold ends on its own on [Tue, Dec 23].

Compact row state: `Holding — withdrawal on [Dec 18] not yet marked for this bill`

**String B — tail running, nothing seen** (class 5):

> Still holding [$25.00] for [Visible] — no payment or withdrawal for
> it has shown up yet. If you paid it another way, tap **Mark paid**
> and the hold ends now. Otherwise it ends on its own on [cap date].

Compact row state: `Holding — nothing seen for this bill yet`

**String C — cap reached** (12-R(f)'s settled lead phrase preserved;
item row + standing notice; joins the next daily-evaluation email per
decisions 25/26 rather than sending its own):

> Released without a confirmed payment — [Rent] ([$2,500.00]).
> Nothing was marked paid and no payment showed up, so the hold ended
> on [date] as scheduled. If you did pay [Rent], tap **Mark paid**
> and it goes on the record.

Audit: `hold_released_cap`, `release_reason = cap_unsettled`, as
settled. A cap-reached occurrence never teaches the matcher (12-R(f),
unchanged).

**String D — flag received** (the tap ends the tail, or releases early
inside the window; decision 11's confirmed-payment trigger):

> [Rent] is marked paid — recorded from your tap on [Dec 19]. The
> hold is released; [$2,500.00] is free to trade.

Allocation variant (flag arrives as a Q2 answer):

> Marked paid — you linked [Rent] to your [Dec 18] withdrawal of
> [$2,650.00]. Hold released.

Late-flag variant (flag arrives after the cap already released — the
record updates, history is not rewritten):

> Recorded — [Rent] marked paid on [Dec 24]. The hold had already
> ended on [Dec 23]; this updates the record, not the release.

Audit: flag/allocation attestations write `release_reason =
confirmed_payment` when they cause the release, with the observation
row carrying its source (`manual_flag` / `allocation_confirm` /
`hint_confirm`) so learning weights (§2.6) stay distinguishable. A
post-cap flag logs a flag event only; `release_reason` stays
`cap_unsettled`.

**At window end, settled classes** need no new copy: band A and band B
strings stand as settled in the auto-release memo, and 12-R(f)'s
"hasn't landed yet" line is superseded for class 3/5 occurrences by
strings A/B above, which say more precisely what has and hasn't been
seen.

---

## Q2 — The lump-allocation offer

### 2.1 One offer object, three renderings

A lump withdrawal creates ONE allocation offer (a record keyed to the
withdrawal), rendered wherever the user already looks. It is never a
notification: no email, no push, no badge count (fatigue doctrine,
decisions 12/26 — the offer waits on the item's own surfaces; the
daily-evaluation email of decision 25 is for coverage losses, and an
unanswered offer is not one).

1. **Items list — the working surface.** A card at the top of the
   items list, present while the offer is open. This is where the
   answer is given.
2. **Transfers page — the withdrawal's own row.** The row carries the
   offer's state and a Review button opening the same card. One
   object, two doors; an answer given through either is the same
   write.
3. **Report frame — static pointer only.** The multi-item card cannot
   live in the frame: decision 8's contract is per-row alignment, and
   the card spans rows. Following round 2's report-pointer precedent,
   a report generated while an offer is open bakes a static line on
   each candidate row — "A withdrawal on [Dec 18] may cover this —
   review in Items" — and the per-row **Mark paid** flag (§2.5) is
   live in the frame, because the flag is a per-row control of the
   same class as the arm toggle.

### 2.2 The card

> **You withdrew [$2,650.00] on [Thu, Dec 18].**
> These bills were due around then and aren't marked paid yet:
>
> ☑ [Rent] — [$2,500.00] — due [Sat, Dec 20]
> ☑ [Visible] — [$25.00] — due [Mon, Dec 22]
> ☑ [Zoho Mail] — [$12.00] — due [Mon, Dec 22]
>
> Checked bills total [$2,537.00] of the [$2,650.00]. The other
> [$113.00] stays unassigned — that's fine.
>
> [**Yes — the checked bills were covered by this**] · per-row: *Not this one*

Design rules:

- **The system does the homework (decision 11).** Candidates are
  unsettled occurrences whose windows contain the withdrawal date,
  pre-checked in list order while the running total fits the lump.
  (List order is the presentation order only; per decision 24, no
  copy claims it is the user's chosen priority.) The expected case is
  one tap on the confirm button.
- **The arithmetic is the confidence display.** No percentage
  (decision 12: proposals show evidence). If a checked subset sums
  exactly to the lump, the card says so — "These bills add up to
  exactly [$2,650.00]" — a fact, not a score.
- **The remainder is normal, never an error.** Users withdraw slack
  (fees, a buffer, another purpose). The unassigned line is stated
  neutrally and the confirm button never requires the lump to be
  fully assigned.
- **Ambiguity is shown, never resolved silently.** Two unsettled
  items with the same amount due the same week are both listed; the
  system pre-checks neither when checking both would over-claim the
  same dollars — it lists them and lets the user pick. (Unique-
  pairing discipline, applied to proposals.)
- **An item already settled is never a candidate**, and a withdrawal
  whose candidates have all settled or capped stops offering.

### 2.3 Partial lumps

- Candidates that fit are pre-checked in list order; the first that
  doesn't fit is shown unchecked with the reason in arithmetic:
  "After the checked bills, [$150.00] of this withdrawal is left —
  not enough for [Groceries] ([$340.00]), so it stays unchecked."
- The user may check beyond the lump. The footer recomputes live and
  states the overage plainly: "The checked bills total [$2,690.00] —
  [$40.00] more than this withdrawal. The rest was covered another
  way; that's fine, it's your record." Attestation is the journal;
  the card shows math, it does not police it.
- **Partly covering one item** (decision 2's partial rule, mirrored):
  each row carries a secondary *Partly* control opening an amount
  field pre-filled with the leftover. A partly allocation settles the
  funded share on attestation and releases that share of the hold;
  the remainder keeps riding its normal path (classes 1–5).

### 2.4 The user who never answers

Nothing nags — no email, no re-prompts, no escalating badges. The
offer simply stays open on the items list and the transfers row. The
affected holds follow the unamended 12-R path: the tail runs with
string A (which itself names the withdrawal and the one tap, on the
item's own surface, where the user will see it if they look), and at
the cap the hold releases flagged, with string C. The offer remains
answerable after release (late answers record the occurrences paid,
string D late variant) until the next occurrence of any candidate
item opens its window, at which point the offer closes into the
withdrawal's history as "Not assigned — no answer recorded." Recorded,
never deleted, never re-presented for those occurrences.

### 2.5 The manual flag, without any offer

- **Placement:** a **Mark paid** button on the item row in the items
  list, and — per decision 8 — live in the report frame, aligned to
  the row exactly as the arm toggle is (the alignment/association
  acceptance criterion applies to it identically). It appears whenever
  the item has an unsettled occurrence whose window has opened; it is
  the journal path decision 22 names, so it must be reachable from
  where the user reads the bill's state, not buried in an editor.
- **One tap.** No source question, no amount field, no confirm dialog.
  The tap records the attestation (who, when, which surface) and
  releases the hold (string D). If an unallocated withdrawal is
  sitting nearby, the row afterwards offers a non-blocking follow-up —
  "Link it to your [Dec 18] withdrawal?" — one more tap, skippable
  forever; the flag stands either way.
- **Distinct from Release hold.** Decision 10's manual release says
  nothing about payment and teaches nothing; Mark paid asserts
  payment and teaches (§2.6). Both controls exist; their labels must
  never blur ("Release hold" / "Mark paid").
- **Reversible.** A mis-tap can be undone from the row while the
  occurrence is open; undo restores the prior settlement state,
  re-engages the hold at the next evaluation if the window is still
  running, and is audit-logged both ways.

### 2.6 Does a confirmed allocation teach? Yes — at facet-specific weights

A confirmed allocation is a user attestation, and attestations are the
only food learning eats (11b/12). But it attests to a different fact
than a cardspend confirmation, and the weights must follow the facts:

- **What it attests:** this item was funded from this account, by this
  withdrawal, on this date, in this amount (its share of the lump).
- **Amount facet — full weight.** An attested amount is an attested
  amount. If the allocated share differs from the expected amount,
  it updates the learned baseline exactly as a confirmed drifted hint
  does under 11b — through attestation, never silently.
- **Date facets (shift, cadence) — corroborating only.** The
  withdrawal date is the USER's funding act, not the merchant's pull;
  decision 12 learns merchant behavior. An allocation observation
  therefore counts the way backfill observations do under round 2:
  it can support a facet's evidence but can never alone satisfy a
  facet bar — every date-facet proposal still needs at least one
  direct-outflow (cardspend/pull) confirmation corroborating. This
  also retires round 2's withdrawal-series exclusion in its correct
  scope: the exclusion's rationale ("lump withdrawals match no item,
  so the series would be empty by construction") died with the old
  premise — but the series feeds the FUNDING picture at full weight
  and the merchant-behavior picture only as corroboration, because
  those are different claims.
- **Lump composition — offer improvement only.** Which items travel
  together in a user's weekly lump is a real pattern, and confirmed
  allocations may use it to pre-check future offers more accurately.
  It never becomes a config proposal and never touches a window.
- **Flags with no withdrawal linked** teach the amount facet at full
  weight (the user attests the bill was paid at its amount) and the
  date facets not at all (no observed date exists to learn from —
  the flag's own timestamp is a journaling date, not a payment date).

---

## Recommendations

**Q1:** Strike 12-R(e) as an item-level carve-out. Settlement is a
per-occurrence state with four event types (direct outflow, individual
withdrawal, allocated lump, flag); every unsettled occurrence tails
to the settled +2bd cap, with class-specific copy (strings A–D).
Class 5 — nothing seen, nothing flagged — is the only true no-event
state; it is indistinguishable from an unpaid bill, its copy says
only that nothing has shown up, and silence never shortens its tail.

**Q2:** Ship the allocation offer as one object on three surfaces
(items-list card, transfers-row state, static report pointer), with
the arithmetic as its confidence display, remainder and overage
stated neutrally, partial coverage supported per decision 2, zero
nagging for non-answers, and a one-tap Mark paid flag on the item row
and live in the report frame. Confirmed allocations teach: amount at
full weight, date facets as corroboration only, composition for offer
pre-checking only; lumps never enter the auto-release band.

## Questions that genuinely need Louis

1. **The (e) replacement itself.** This memo recommends retiring the
   no-channel carve-out and tailing every unsettled occurrence. The
   cost lands on one user shape: someone who pays a bill entirely
   outside the account and never flags it pays up to +2bd of idle
   funds on that item every cycle. On Louis's model that user is
   off the expected journal path — but it is his call whether the
   universal tail or a shortened no-event tail prices that user
   correctly.
2. **What the flag asserts.** "Mark paid" as designed is a pure
   journal attestation — the bill was paid, source unasked. Decision
   22's wording ties the flag to the withdrawal case ("flagging an
   item as paid/covered is the expected journal path in that case").
   If Louis instead wants the flag to assert *funded from this
   account*, the copy, the teaching weights, and the class-5 story
   all change — the flag would need its source question, and one-tap
   purity goes with it. The memo recommends pure attestation; the
   distinction is his to settle because it is a claim about what his
   users are saying when they tap.
