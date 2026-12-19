# Trade-Hold Committee — Round 2 SYNTHESIS (Final Recommendation)

**Question:** Proposal 12 (DECISIONS.md) — learn each item's real billing
behavior from confirmed payment hints (decisions 11/11b), predict actual
pull dates, and propose config corrections for user approval.

**Process:** three independent memos (round2-member-a/b/c), then a full
adversarial round (round2-adversarial-a/b/c) in which every member
attacked the other two and recorded concessions. This synthesis rules on
every conflict the rounds produced. Synthesized by Lapis (orchestrator),
Dec 19, 2026.

## Verdict: BUILD proposal 12, as specified below.

Unanimous across all three members, and the adversarial round strengthened
rather than weakened the core design. One item (U-1) is flagged for Louis
with a committee recommendation, because it pits his proposal-12 text
against his own decision 11b.

## The design that survived

1. **Config governs until acceptance. Predictions are display-only.**
   (A §3.1, adopted by C in C-R2; B dissenting — see U-1.) No window
   moves, widens, or narrows on an unaccepted hypothesis. This is
   decision 11b applied as written: learning widens what gets OFFERED,
   never what gets ASSUMED.
   - B's union rule is REJECTED on C's arithmetic (adversarial-c B-1):
     a shift displaces a pull by exactly one business day, and decision
     3's ±3-business-day window already contains every date in the
     3-member shift hypothesis space, with 2 days to spare. The union
     rule buys zero coverage for shift; its only effect is extra idle
     days levied indefinitely on unendorsed inference.
   - For cadence, B's drift case is real but slower than the remedy:
     a 30-day cycle walks ~1 day/month, the window absorbs the first
     ~3 business days, and the cadence proposal bar (below) is reached
     at ~4 months, before escape in the typical case. The proposal path,
     not silent window-widening, is the fix.
2. **Evidence bars, per facet, denominated in the facet's own units**
   (A's bars + B's constraints + C-R1; C's flat "3 + majority" is
   rejected by both other members and withdrawn by C):
   - Shift: 2 agreeing INFORMATIVE observations (nominal date on a
     weekend/holiday), 0 contradictions, same calendar condition class
     (weekend and holiday evidence never pools — C's A-3 catch).
   - Cadence: 3 consistent intervals (4 pulls) under a SERIES-level
     test: de-shifted dates first; the discriminator compares interval
     stability vs. day-of-month stability, with the day-of-month
     migration signature as the general signal (C's A-2 correction) and
     explicit handling for clamped month-end items (due_day 31 / -1),
     where neither raw series is stable (B-4 catch).
   - De-shifting before cadence inference is mandatory (B §3); until a
     learned shift rule is accepted, the CONFIG shift rule is the
     de-shift source, and cadence verdicts recompute from the log if
     the shift rule later changes.
   - +1 observation on any bar when the value being corrected is
     user-set (provenance below) rather than a default.
   - Materiality: a cadence proposal fires only if the learned cadence
     predicts a next date ≥1 day different from config inside the
     lookahead (B's formulation, adopted by A). A shift proposal's
     materiality is the anchor itself: window start (decision 1 gate)
     and window end (decision 10 release) both hang off it, so a
     systematically wrong anchor idles capital every cycle. The
     "window already absorbs it" rationale is STRUCK (C's A-1).
3. **Contradiction machinery, no time decay** (B §8, adopted by A;
   C's 13-month trailing window is rejected — it resurrects dismissed
   proposals by aging out contradictions, A's Leak 2). One contradiction
   suspends a standing hypothesis; two consecutive contradictions in a
   new direction retire it and RESEED the new hypothesis with those
   observations (resolving C's B-2 staging catch: the reseeded
   hypothesis starts at Tier 1 and can propose when its bar and the
   occurrence condition are met, with the full record shown). For a
   FIRST proposal, A's bar stands: no contradiction among the facet's
   relevant events.
4. **Provenance is a stored, displayed field** (A's condition 5,
   conceded by B, adopted by C in C-R3): every learnable field carries
   user-set / default / learned-accepted, written by every write path
   at write time, shown on the item, with one-tap revert of a learned
   value and a per-item "clear learned behavior" reset.
5. **Manual-edit semantics** (reconciling A/B/C): a manual edit of a
   learnable field sets provenance=user-set, demotes that facet's
   learned hypothesis, and stops proposals for that facet until the
   facet re-earns its bar from observations made AFTER the edit.
   Accepting a proposal sets provenance=learned-accepted and does NOT
   demote; the value is re-questionable only through the contradiction
   machinery, never through time.
6. **Data model** (C's architecture, hardened by the round):
   - Configured truth stays on ExpenseItem (plus the provenance
     columns; C's "no expense_items changes" claim is withdrawn).
   - Observed truth: new append-only observations table, one row per
     confirm AND per reject, snapshotting amount, expected amount
     (C's B-5 catch), the raw outflow timestamp, and the normalized
     local date (America/Los_Angeles banking frame; the raw instant is
     retained so the convention can be re-derived if it ever changes).
     Snapshots are mandatory because transfer sync upserts in place.
   - Learned truth: stored profile per (item_id, account_id), single
     Python writer, read as plain data by both stacks (no second
     statistics-parity surface), counts CUMULATIVE per facet and
     rebuildable from the observation log at any time. Learned state
     never enters ExpenseItem sync or link-group sync.
   - Proposals: their own table with the full lifecycle — config
     snapshot at generation, evidence JSON with a pre-rendered one-line
     summary, accept as COMPARE-AND-SWAP against the snapshot,
     supersede-on-any-config-change (the staleness protection A and B
     both lacked; C's A-4 failure case is the reason), `edited` as a
     first-class status recording proposed vs. applied values, ONE open
     proposal per item (strongest first), dismissal bound to the
     facet's evidence set (a dismissed proposal re-earns only on
     materially new FACET-RELEVANT evidence — A's Leak-1 fix to C's
     watermark), and every transition mirrored into the decision-9
     audit log.
7. **Surfaces** (C's position; A conceded): proposal controls live ONLY
   in the items list — Accept / Edit / Dismiss, Edit opening the
   ordinary item editor pre-filled (one config write path total). The
   report carries display-only prediction plus a baked static
   "suggestion pending" pointer; decision 8's alignment rule governs
   toggles and does not transfer to config rewrites. Predictions shown
   in the item row and budget view are labeled as predictions, with
   copy stating that holds still use the configured date until a
   suggestion is accepted.
8. **Backfill: ships, demoted** (A's Challenge 3 + B→C.3 over C §7).
   The 118 already-synced cardspend rows NEVER seed learned state
   directly (C's strongest condition, unrefuted). The one-time backfill
   queue offers candidate pairings PER ROW (no group confirm), each row
   showing its amount and date. Backfill-confirmed observations are
   marked source='backfill_hint' and cannot by themselves satisfy any
   proposal bar: every facet needs at least one live, post-launch
   confirmation corroborating before a proposal may cite backfill
   evidence. Stated scope, honestly: backfill seeds amount baselines
   and shift evidence for well-configured items (Louis's Visible/Zoho);
   it does NOT solve cadence cold-start for mis-configured items
   (matching runs against current config) and shift cold-start remains
   ~6-12 months regardless. The feature labels itself "learning this
   bill's pattern" with evidence counts visible — never "smart
   scheduling."
9. **Withdrawal series: OUT of v1** (C's B-6 + A's decision-6 point).
   Under decision 11's amount matcher, lump withdrawals for bank-paid
   bills match no item, so the series would be empty by construction;
   and anchoring anything to learned transfer dates conflicts with
   decision 6 and double-counts the before-window. V1 learns only from
   account-visible, amount-matched outflows. A lump-allocation offer
   rule is a future Louis decision, not a build item.
10. **Honesty rails** (unanimous or unrefuted):
    - All copy in observation language ("payments landed on…"), never
      merchant intent — the data records money moving on a rail,
      posting lag included, and per decision 6 the account-exit pattern
      is what the hold actually cares about.
    - Confidence is displayed as the evidence itself (counts and
      dates), never a percentage or score.
    - Every proposal shows the FULL confirmed record for its facet,
      contradictions included.
    - Proposal evidence discloses the matcher bias (A §4.5's honest
      residue): "based on payments spotted near the expected dates."
      Observations the matcher never offered cannot exist under
      decision 11; widening the offers is a Louis decision (U-3), not
      taken here.
    - Observations no calendar rule can explain are recorded and
      counted, never silently discarded (A's Challenge 2): if they
      accumulate for an item, the item's evidence view says so. No
      proposal machinery for them in v1.
    - Fatigue: proposals live only on the item's own surfaces; no
      inbox, no badges beyond the item row, no accept-all, ever.
    - Items with no account-visible outflow never learn anything, and
      the UI says so plainly rather than implying coverage.

## Flagged for Louis (not synthesized away)

- **U-1 — the one real question.** Proposal 12's text says hold windows
  "should wrap the PREDICTED actual pull date." Decision 11b says
  inference widens what is offered, never what is assumed. The
  committee (A, and C after concession; B dissenting) recommends
  reading proposal 12's sentence as the POST-ACCEPTANCE state: once
  Louis accepts a learned rule, it IS the config, and windows wrap it.
  Before acceptance, config governs. If Louis instead wants
  pre-acceptance union widening, that is an amendment to 11b and
  should be made as one, knowing C's arithmetic: for shift it buys no
  coverage at all, and for cadence it buys a narrow margin in the
  months before a proposal would fire anyway.
- U-3 (widening hint offers to cure matcher bias) and the
  lump-allocation idea (item 9) are recorded as possible future Louis
  decisions; v1 does not need them.

## Build shape (when Louis gives the start signal)

Same gates as the trade-hold build: feature branch, TDD, ponytail,
Python/Rust parity for any displayed prediction (computed once in
Python, passed as data). Natural phasing: (1) observations table +
hint-verdict recording (rides the trade-hold build's decision-11 work);
(2) learned profiles + prediction display; (3) proposals lifecycle +
items-list surfaces; (4) backfill queue last, behind its own review.
Proposal 12 is an extension of the trade-hold feature, not a separate
train; it sequences after decisions 1-11 are built.
