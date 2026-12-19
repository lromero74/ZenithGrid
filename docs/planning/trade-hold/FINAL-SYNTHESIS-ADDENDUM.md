# ADDENDUM TO THE FINAL SYNTHESIS — S9 Result and the Ruling Walkthrough

**Status:** amendment to `FINAL-SYNTHESIS.md`, issued under
decision 21's amendment clause. Authority: DECISIONS.md 21–33,
all ruled by Louis on Dec 19, 2026 (~01:10–01:44 PST). Where
this addendum and the synthesis conflict, this addendum
governs. Section numbers below refer to the synthesis.

---

## §1 — The architecture: candidate B is the coverage basis

Per S9's least-negative-surprise comparison and decision 23,
the coverage basis is **candidate B: the fixed waterfall
(F1–F7, §3) with Member B's payment-adjusted evaluation, run
on live figures — no seasoning, no confirmation gate.** The
synthesis's §3 fix list is therefore no longer only a fix
list; it is the evaluation every verdict reads.

Consequences for §1:

- **§1.2's three bases collapse to two for verdict purposes.**
  The live basis (safety) and the event basis (the record)
  stand as written. The planning basis is no longer a separate,
  seasoned figure: the status of record and the planning
  verdict are the one live evaluation. Decision 15(ii)'s flip
  binds the verdict (decision 23(i)).
- **The blanket two-evaluation confirmation gate does not
  ship** (decision 23(v)): S9 measured it as pure lag cost,
  and it manufactured a false covered on S5b.
- **Indicated/drawable survives as a display annotation only**
  (decision 23(iii)) — a label on the live verdict, never the
  verdict itself.
- **Balance inputs gain the $0-pricing fallback** (decision
  29): holdings missing from the Coinbase bulk price list are
  priced from the exchange feed instead of silently at $0,
  with the price source labeled wherever the figure is shown.
- **§1.4's settlement scope note ("(e)… subject to ruling
  item 2") is resolved** by decision 32 — see §5 below.
- **§1.4's disclosure paragraph is completed** by decision
  28: decision 14's second clause is IN (see §5, item 7).
- **§1.6's detection/notification design gains the daily
  re-evaluation** (decisions 25/25b): daily re-evaluations run
  behind any scheduled report; notices are decoupled from the
  report schedule and carry forward-looking projections-impact
  content (what the withdrawal changes about what the user can
  cover in the coming week or month). The toggle is required,
  offered up front, and defaults ON with a note telling the
  user exactly why it is on (decision 25b).

## §2 — Seasoning: struck as a planning basis

**The synthesis's §2 position does not stand.** Seasoning
does not ship as the planning basis in any form (decision
23(ii)); Phase 6 is struck (§4 below). What survives:

- Indicated/drawable as a display annotation only (decision
  23(iii)).
- **The shock break and flow netting are ratified standing
  spec** (decision 30): any outflow larger than an item's own
  covered amount collapses that item's seasoned basis to live
  immediately; unambiguous offsetting pairings within one
  period net, ambiguous pairings do not, every pairing is
  audit-logged. S9 validated the pair (false-covered 92.234 →
  0.491, a 99.5% cut). They bind any future seasoned display,
  which may only ship in this wrapped form; nothing in the v1
  build depends on them (decision 30).

## §3 — The waterfall fixes: unchanged, now load-bearing

F1–F7 stand exactly as written. Under candidate B they are
not preparatory work for a later basis; they are the basis
(decision 23).

## §4 — Build phasing: Phase 6 removed; rulings folded in

- **Phases 0–5 and 7 stand as written**, with these changes:
- **Phase 5's notification presentation is now fully
  settled** (it was gated on ruling items 4 and 5): greyed/
  inactive arm rendering (decision 25), the daily
  re-evaluation rhythm (decisions 25/25b), email at first
  detection with the settled damping (decision 26), and the
  diffuse-cause decomposition copy (decision 27).
- **Phase 6 (seasoning) is REMOVED.** No renumbering: Phase 7
  keeps its number so cross-references in the corpus stay
  valid.
- **Decisions 32–33 fold in as follows:** the settlement and
  flag mechanics (per-occurrence evidence-based tail,
  `flagged_paid`, flag write/retract/retro-link) ship with the
  trade-hold core (Phase 2) and the 12-R settlement work
  (Phase 4); the allocation store
  (`reporting.expense_payment_allocations`) and the
  unique-subset proposal engine ship with the learning phase
  (Phase 4).

## §5 — Ruling items: all settled

1. **15(ii)** — settled by S9 (decision 23): the flip binds
   the verdict; there is one live evaluation.
2. **12-R(e), reframed** — settled by decision 32: the
   item-level carve-out is STRUCK. There is no class of item
   with no observable channel. Per occurrence: attested
   settlement (hint confirm, confirmed allocation, or manual
   flag) settles at any time; a band-grade cardspend match
   releases as `observed_match`; an observed-but-unattributed
   withdrawal tails to the +2bd cap without settling; pure
   silence tails only for an item's first two consecutive
   silent occurrences, then releases at window end (the
   earned-silence posture). No auto-settle on withdrawal
   patterns in v1; lump withdrawals categorically fail the
   band's unique-pairing condition. Decision 33 settles the
   joined lump-allocation question: hybrid — the manual flag
   is always available, one tap, pure attestation, settles on
   the user's word, retractable as a record correction (funds
   never claw back), retro-linking when the withdrawal syncs
   in; the system proposes an allocation only for a unique
   matching subset (exact, within 11b tolerance with the
   difference shown, or a unique fullest subset with the
   remainder shown); ambiguity means no proposal, and user
   flags draw down the pool until ambiguity dissolves;
   over-lumps get no proposal in v1; no list-order allocation,
   ever; a rejected proposal frees the lump and permanently
   suppresses that pairing.
3. **The picker** — rejection accepted (decision 24). The
   accepted cost is on the record: for a never-reordered list
   the triage order is an accident of creation sequence, and
   no surface may claim the order was the user's choice. The
   "protect first" pin is a named fast-follow, not v1.
4. **Arm toggle rendering** — settled in principle (decision
   25): the switch never cancels itself and renders greyed/
   inactive while the item is uncovered, facts on the row.
   The actual renders are a verification step to be shown to
   Louis when he is stopped, not a blocker.
5. **Notification** — settled (decision 26): email at first
   detection is primary (SES/SMTP); Telegram opt-in second;
   WebSocket toast bonus-only; in-app banner and rows are the
   persistent record. First notice at first detection, no
   confirmation gate. Damping: an item's first flip in a
   rolling window emails immediately; repeat flips inside the
   window update in-app and append to the standing notice,
   with a single digest line if they accumulate; regains stay
   quiet and in-app.
6. **Diffuse-cause copy** — settled (decision 27): below the
   ≥80% single-cause threshold the notice decomposes
   (cardspend total, other transfers, labeled trading/
   valuation residual); never an invented culprit.
7. **Decision 14's second clause** — IN (decision 28):
   covered is a current check against a moving balance and
   projected income; it can change without the user doing
   anything wrong, including when other covered bills are
   paid; when it changes, the system will say what changed
   and why.
8. **$0-pricing fallback** — approved (decision 29):
   exchange-feed fallback with the price source labeled
   wherever the figure is shown.
9. **Shock break + netting** — ratified as standing spec for
   any future seasoned display (decision 30); see §2.
10. **Transfer-sync cadence** — stays 24h for v1, ratified
    with a pin (decision 31): once the build ships, the audit
    log's `occurred_at` vs `detected_at` pairs give the real
    detection-lag distribution, and the cadence is revisited
    on that evidence.

## §6 — Handoff: the design is FINAL

Every ruling item from the synthesis is settled (decisions
23–31), plus the two questions decision 22 reopened
(decisions 32–33). The design is FINAL. The build awaits
Louis's start signal, under decision 17's standards (failing
tests first, non-masking tests, complete coverage of new
code) and the repo's standing gates.
