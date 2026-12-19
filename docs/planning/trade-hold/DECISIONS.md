# Trade Hold — Louis's Decisions

Voice call, Dec 18, 2026, working through the SYNTHESIS.md decision list one by one.

1. **DCA safety orders during a window: GATED.** Louis's reasoning: if the user
   has decided to cover an expense with funds in the account, a DCA order that
   drains the funds needed to cover that expense is a bad experience; the user
   was expecting to cover it. The DCA is ignored until funds are available after
   the expense is covered. If the DCA opportunity is missed, it's missed; wait
   for the next opportunity when funds are free and nothing needs covering.
   (This overrules Member A's exempt lean; Member B's drain horn is the one
   Louis chose to avoid, accepting the stranded-ladder horn.)

2. **Partial coverage: hold the covered portion.** The user chooses whether to
   arm an item; if it's partially covered, the hold covers the covered portion.
   Louis's reasoning: a partially covered big item like rent can still be a lot
   of money, and the user may want that portion held so they can pay the bill
   partly from account earnings and partly from a separate bank account.
   (Matches the panel recommendation.)

3. **Window length: global default, per-item override.** One global default
   window that each item can override. Default values stand at the panel's
   derived 3 business days before / 3 business days after (presented to Louis
   with the structure question; he set the structure and did not change the
   numbers).

4. **Business days: US-holiday aware, with a per-item shift rule.** Business
   days exclude US calendar holidays (Louis wants the holiday tracking, not
   just Mon-Fri). When an item's due date lands on a holiday or weekend, the
   item carries a user-settable rule for whether that bill actually bills on
   the first business day prior or the first business day after; the user
   enters it on the item or accepts the default. (Default shift direction not
   specified by Louis; recorded as next business day, the common convention,
   flagged as flippable.)

5. **No separate free-cash floor.** Overlapping windows are handled by the
   natural arithmetic: where holds overlap, the summed total is held for that
   period; where they don't overlap, the funds stay available for trading. No
   extra floor or cap setting. (Declines Member A's proposed user-set floor;
   the overlap sum IS the rule.)

6. **All listed items are in scope, bank-paid or not.** Louis's ruling: if a
   user puts an item on their trading account's list, those are funds they
   expect to have available to pay that bill. If the bill itself is paid from
   a personal bank account, the user still expects to withdraw the funds from
   the trading account and transfer them in time to pay on time. Treat every
   item the same: "available" means available to withdraw. No separate
   transfer-date concept; the due date stays the anchor (transfer time is what
   the before-window is for). This settles Member A's sleeper question without
   moving the design's center.

7. **Percent-of-income items: eligible.** On the stated terms: the held figure
   is the projected amount snapshotted on the day the window opens, understood
   to be an estimate, never a final number.

7b. **Explicit reinvestment flag (Louis, arising from his own Buffer item).**
   Rather than the application inferring "reinvestment" from a name or
   category, an item can carry a specific user-set flag/switch marking its
   funds as intended for reinvesting. Flagged items are exempt from trade
   holds: their funds are not bill money and must remain available to trading.
   (Settles the belt-and-suspenders question from the panel discussion in
   favor of an explicit flag over category inference.)

8. **Report surface: Option B, live toggles in the report window's frame.**
   Louis's hard requirement, verbatim in substance: the toggles must line up
   horizontally exactly with each item and be associated exactly with the item
   they line up next to. (Overrules the panel's (a) lean; alignment/association
   exactness is an acceptance criterion, not a nicety.)

9. **Audit log: in v1.** The append-only hold-events log (engagements,
   releases, turned-away trades) ships in version one, not as a fast-follow.

9b. **Gated deals get a visible badge (Louis, addendum to decisions 1 and 9).**
   A deal whose DCA/safety orders are being held because funds are on hold for
   a payment must be flagged, highlighted, or badged as such, so the user can
   see why the deal is not adding: a temporary DCA / safety-order hold because
   the funds are needed for a payment the user specified as needing to be
   covered. Louis's working words: "temporary DCA or safety order or grace
   order hold." Exact label is a design detail; the visibility requirement is
   settled.

10. **Release rule: fixed window end + manual release. No payment detection.**
    Louis asked whether Coinbase offers bank-style named transaction data
    (the budget-app service he was thinking of is Plaid, which works on bank
    accounts). Checked Dec 18 night against Coinbase's developer docs and
    ZenithGrid's own transaction code (`transaction_api.py` already reads the
    v2 transactions list): Coinbase returns type (buy/sell/send/fiat_deposit/
    fiat_withdrawal), amount, currency, date, status, and a generic details
    title. There is NO payee or bill name, and per decision 6 most bills are
    paid from the bank anyway, so Coinbase at most sees an unlabeled lump
    withdrawal. Matching a withdrawal to a specific bill by amount alone
    would be guesswork that releases holds wrongly, so payment-posted
    detection is not buildable on this data. The hold releases when the
    after-window ends; the user can release it manually if they pay early.
    (Noted, not in v1: a completed fiat withdrawal of the held amount inside
    the window could optionally be offered as an early-release hint, clearly
    labeled as inference.)

ALL TEN DECISIONS + 7b + 9b RECORDED Dec 18, 2026 night. Design is fully
decided; next step is the build under the standing gates.

10b. **Charter follow-up (Louis, Dec 18 night): no effect on decision 10.**
    The news Louis remembered is real: Coinbase National Trust Company won a
    national trust bank charter from the OCC (applied Oct 2025; preliminary
    conditional approval Apr 2, 2026, Corporate Decision #1370; final
    approval effective Nov 6, 2026, announced Nov 9). It is a custody-only
    trust charter for a separate subsidiary: institutional fiduciary custody,
    NO retail deposits, NO lending, NOT FDIC insured, does not meet the Bank
    Holding Company Act definition of a bank, no direct Fed payment access.
    Retail trading accounts are not part of the trust bank; trading stays
    with Coinbase affiliates. The charter adds OCC supervision and
    regulator-facing reporting for the trust entity only. It changes nothing
    about customer-facing transaction data from trading accounts (still
    type/amount/date/status, no payee names), and any material business-plan
    change needs 60 days' notice plus OCC non-objection during the 3-year
    de novo period, so no near-term path to bank-style named line items.
    Decision 10 stands.

10c. **Community check (Louis, Dec 18 night): he is not the only one asking.**
    Verified anchors from the search: (1) finance apps treat Coinbase as
    balances-only or CSV-only (Lunch Money help: Coinbase sync covers
    unstaked balances, "wallet transactions are not supported"; KitFiler:
    no live Coinbase connection, exchange history imported by CSV template).
    (2) The one place Coinbase DOES offer Plaid-style named detail is its
    credit card: Coinbase's own help page says the Coinbase One Card syncs
    through Plaid with merchant detail, and states crypto account
    information is never shared, card data only. The wall between card
    detail and trading detail is a product decision, not an oversight.
    (3) The tax world hits the same thin data (1099-DA "Unknown"/missing
    basis, manual reconciliation) and an entire tool category exists to
    patch it. Workarounds in the wild: CSV export + manual tagging,
    amount+date matching against the bank feed (the bank side has the
    names), and self-tagging via the user-defined `description` note on
    sends you initiate yourself. None of these gives the trading account
    bank-style payee names, and none changes decision 10.

10d. **Coinbase Card addendum (Louis, Dec 18 night): a possible patch for
    card-paid items.** Louis observed that the Coinbase app's Card
    (debit) transaction view names merchants (his examples: Apple, Visible,
    L Taqueria). The card is a Visa debit issued by Pathward, N.A. and
    powered by Marqeta, spending from the Coinbase account balance, so its
    purchases carry card-network merchant descriptors. Verified in code:
    card spends already flow through the v2 transactions endpoint ZenithGrid
    reads, as type `cardspend` (in WITHDRAWAL_TYPES in
    `transaction_api.py`), and `_normalize_transaction` currently keeps only
    type/amount/currency/date/status, discarding the rest of the payload.
    Patch path: (1) PROBE one raw cardspend payload from Louis's account to
    confirm the merchant string is in the data we receive (the app shows it;
    the API payload is not yet proven); (2) if present, retain merchant on
    card spends and reconcile against budget items by merchant + amount.
    That would give card-paid items (e.g., Visible $25) a genuine
    payment-posted signal, usable as an optional early-release confirmation
    under decision 10. Limits: covers only bills actually paid with the
    Coinbase debit card; bank-paid bills still leave no Coinbase trace;
    decision 10's rule stands unchanged otherwise.

10e. **Probe authorized (Louis, Dec 18 night, end of voice call).** Louis
    explicitly authorized a dry-run pull of ALL his Coinbase card-spend
    history to check whether merchant data appears in what ZenithGrid
    receives. He has not spent on the card since October 2026, so the
    probe must go back in time; his named examples: Pride (Oct), Visible
    (Sep), Zoho (Sep), Apple (Aug, several), Visible (Aug). Status at
    call end (23:52 PST): authorized and in flight, results not yet
    reported to Louis; he planned to rejoin by phone. Next step: run or
    retrieve the probe, report whether merchant strings are present in
    the raw `cardspend` payloads.

    PROBE RESULT (Dec 18 night, authorized dry run): NEGATIVE on merchant
    names. Pulled every raw cardspend since 2026-07-01 across ALL wallets
    (34 spends: Jul on the USD wallet, mid-Aug through Sep on USDC, one
    Oct 30 spend on BTC — the card's funding asset changed over time).
    Both the list endpoint and the single-transaction endpoint return
    exactly 8 fields (amount, native_amount, created_at, id, resource,
    resource_path, status, type): NO details block, NO description, NO
    merchant string anywhere. The merchant names in the phone app live in
    Coinbase's internal card-program backend and are not exposed through
    the developer API. The spends DO corroborate Louis's memory by amount
    and date ($25.00 on 2026-09-18 and 2026-08-19 = Visible; $12.00 on
    2026-09-15 = Zoho), so amount+date matching against fixed-amount
    budget items remains possible as a clearly-labeled inference (the
    optional early-release hint under decision 10), never as proof, and
    it breaks when amounts collide. Decision 10 stands unchanged. Raw
    payloads and probe scripts are local working papers (kept off-repo):
    cardspend_raw.json, probe_cardspend*.py.

11. **Payment hints with one-tap confirm/reject (Louis, Dec 18 night,
    after the cardspend probe and the card-network check both closed).**
    The card-network/processor path is SKIPPED for good: no cardholder
    access exists at Visa, Pathward, or Marqeta (program-level credentials
    only; Coinbase is the sole window, and its developer feed strips
    merchant data). Instead, leverage what we DO have — outflow amount +
    date — as hints, designed so the system does the homework and the
    user only answers yes or no:
    - Wherever an item's scheduled occurrence is shown (budget view,
      schedule, report surfaces), the system checks the account's visible
      outflows (cardspend is the precise source: exact amount + timestamp)
      for a match to the item's amount on or near the scheduled date.
    - On a match, the item shows a hint ("looks like this was paid:
      $X on <date>") with two one-tap actions: Confirm (that was it) or
      Reject (that wasn't it — maybe another expense or something else).
    - Confirm marks the occurrence paid on the user's own attestation.
      For trade holds, a confirmed payment is a legitimate early-release
      trigger: it is the decision-10 manual release with evidence
      attached, and it goes in the audit log (decision 9). This does NOT
      change decision 10's rule: the system never releases on inference
      alone; the user confirms.
    - Reject dismisses that pairing (do not re-offer the same spend for
      the same item); the spend may still match a different item.
    - Governing UX principle (Louis's words in substance): never hand
      the user homework or make them dig through transactions. The hint
      does the digging; the user's whole job is confirm or deny.

11b. **Confirmed hints teach the matcher; matching allows drift
    (Louis, Dec 19 ~00:00 PST, addendum to decision 11).** A confirmed
    hint is not one-off: it establishes that item's real payment
    signature (expected amount + expected day), and future matching
    works from that learned baseline with a tolerance window:
    - Amount tolerance: a spend a little off the expected amount (small
      drift, a modest price rise, a few cents) still produces a hint.
      Exact band sizing is a build detail; the principle is settled.
    - The hint shows the difference when it is not exact ("$25.40 —
      40 cents more than usual") so the confirm stays informed and
      one tap: "yeah, it's a couple of cents off, but that was it,
      they raised the price on me."
    - A confirmed drifted amount UPDATES the learned baseline: the new
      price becomes the expected amount for next time. Prices ratchet;
      the matcher ratchets with them, always through user confirmation,
      never silently.
    - Date gets the same give-and-take: near the expected day counts,
      consistent with decision 11's "on or near the scheduled date."
    - Unchanged from 11: reject still drops the pairing, and nothing
      acts on inference alone — tolerance widens what gets OFFERED as
      a hint, never what gets assumed.

12. **PROPOSAL (Louis, Dec 19 ~00:01 PST) — learn each merchant's real
    billing behavior from confirmed hints; predict actual pull dates;
    propose config corrections. SENT TO COMMITTEE for review before
    settling.** Substance:
    - Confirmed hint history gives, per item, the observed actual dates
      and amounts. Use that history to predict when the deduction will
      actually happen, not just when the user thinks it is scheduled.
    - Weekend/holiday shift learning: if the nominal date lands on a
      Saturday and the charge actually came the Friday before, learn
      "this merchant pulls the prior business day"; if it landed the
      day after a holiday, learn "next business day." This speaks
      directly to decision 4's per-item shift rule, which today the
      user must guess at setup.
    - Cadence correction: if the user configured "monthly" but the
      observed intervals are a 30-day cycle (or another cadence), the
      history supports proposing a schedule correction.
    - Output form: PROPOSALS to the user ("based on the pattern, this
      merchant actually pulls the business day before when the date
      lands on a weekend — adjust this item?"), accepted, edited, or
      dismissed by the user. Nothing rewrites config silently (same
      rule as 11/11b).
    - Prediction value beyond tidiness: trade-hold windows (decisions
      3-4) should wrap the PREDICTED actual pull date; a learned shift
      directly improves hold accuracy.
    Open questions for the committee: minimum observations before a
    pattern is proposed (one observation is an anecdote); confidence
    display; distinguishing a merchant rule from one-off noise (late
    bank posting, one-off delay); how learned state coexists with the
    user's configured schedule and decision 4's manual override;
    cadence inference from sparse samples.

    Process (Louis, Dec 19 ~00:02 PST): members investigate
    INDEPENDENTLY first, then compare notes, then challenge each other
    ADVERSARIALLY, then one final recommendation. Lapis reports back to
    Louis immediately when the final recommendation is in place.
    Round-2 memos: round2-member-a-principles.md,
    round2-member-b-engine.md, round2-member-c-data.md in this folder.

    SETTLED Dec 19 ~00:12 PST after the full committee process
    (independent memos, adversarial round, synthesis at
    round2-synthesis.md in this folder): BUILD proposal 12 as an
    extension of the trade-hold feature, sequencing after decisions
    1-11. Core rulings: config governs until acceptance, predictions
    display-only; per-facet evidence bars (shift: 2 agreeing
    informative observations, 0 contradictions, same condition class;
    cadence: 3 consistent intervals under a series-level test on
    de-shifted dates); contradiction machinery, no time decay;
    provenance (user-set / default / learned-accepted) stored and
    displayed on every learnable field; C's three-home data model
    (config / append-only observations with snapshots / learned
    profiles per item+account) with compare-and-swap proposal accepts
    and supersede-on-config-change; proposals only in the items list;
    backfill queue per-row with reduced evidentiary weight (the 118
    synced cardspend rows never seed learned state directly);
    withdrawal series OUT of v1. ONE ITEM FLAGGED FOR LOUIS (U-1):
    proposal 12's "windows should wrap the PREDICTED actual pull date"
    vs. decision 11b — committee recommends the post-acceptance
    reading (B dissenting); Louis confirms or amends.

11c. **Hints carry a confidence metric (Louis, Dec 19 ~00:14 PST).**
    Every payment hint (decision 11) displays the matcher's computed
    confidence that the outflow is that item's payment — Louis's
    examples: 85% vs. 99% — on the hint itself, so the user's
    confirm/reject is made with the system's certainty in view. The
    number must be the real output of the matching math (amount
    proximity, date proximity, fit to the item's learned pattern per
    11b/12), never a decorative label; a drifted match naturally
    scores lower than an exact one, and that difference is part of
    what the user is being shown. Scope note: this governs HINT match
    confidence. The round-2 committee recommended evidence-as-display
    (counts and dates, no percentage) for PROPOSAL confidence; that
    stands for proposals unless Louis directs otherwise.

    ROUND 3 COMMISSIONED by Louis Dec 19 ~00:17 PST: Louis disputes the
    round-2 rejection of window widening. His argument, in his words:
    (1) if a withdrawal is rescheduled a day earlier because of a
    weekend or holiday, "we need to reserve those funds sooner since it
    will be withdrawn sooner" — he does not accept that the ±3 business
    day buffer covers it 100%: "things happen and if something's going
    to get withdrawn earlier we need to reserve earlier." (2) The same
    on the late side: a pull landing after a weekend/holiday may not
    reconcile right away, so funds may need to sit LATER — the design
    must take RECONCILIATION WINDOWS into account. Louis directed the
    committee to argue IN SUPPORT of the user's position and return a
    revised decision. U-1 is REOPENED pending round 3.

    MANDATE CLARIFICATION (Louis, Dec 19 ~00:18 PST): the round-3
    charge is NOT "Louis has decided." In his words: "they don't need
    to fold just because I'm saying that this is the way it is. I'm
    actually just offering it... a little bit of a brain dump. If I'm
    wrong, they can tell me I'm wrong." What he requires is that the
    concern be considered "wisely and correctly," because the failure
    he is guarding against is a user saying "that's not how I expected
    this to work" and quitting. Committee members are to judge the
    widening/reconciliation concern on the merits and uphold round 2
    if the evidence says so.

    PRIORITY PRINCIPLE stated by Louis Dec 19 ~00:20 PST (this one he
    states as settled, not as a brain dump): a covered expense the user
    has tagged for a trade hold takes precedence over every competing
    use of those funds — over trading, over safety orders, over dollar
    cost averaging. The funds must be available. His loss weighting,
    in his words: the worst surprise is a bill gone into arrears with
    fees on top; a missed DCA opportunity is minor ("I'll wait for the
    next one"). Round 3 must price the two error directions with THIS
    asymmetry: under-holding (bill fails) is far costlier than
    over-holding (missed entry). Consistent with decision 1 (DCA
    safety orders gated); holds still bind new risk only and never
    block sells/exits/stop-losses, which free funds rather than
    consume them.

    ROUND 3 SETTLED Dec 19 ~00:24 PST (round3-synthesis.md): Round 2
    REVISED narrowly. Louis's claim (1) as stated REJECTED unanimously
    (a pure shift displaces exactly 1bd in all configurations; earliest
    observable outflow is nominal -1bd against a hold engaging at
    anchor -3bd; worst-case slack 1bd). Louis UPHELD on substance
    twice: (i) protection-duration erosion — a wrong DEFAULT shift
    anchor silently delivers 2 of the 3 configured protection days;
    (ii) reconciliation — round 2 never modeled settlement; with a
    correct config a pull can post 1bd after decision 10's fixed
    release (worked example: Christmas-New Year 2026-27, money gone
    Jan 4 vs. release Dec 31). NEW DECISION 12-R (calendar-true
    windows; settlement-aware release), amending decisions 3/4/10:
    (b) weekend/holiday due date + default-provenance shift rule →
    window spans both candidate pull dates; user-set/learned anchors
    never widened; (c) +1bd on any window side whose span contains a
    US holiday (after side measured through a +2bd posting horizon);
    (d) decision 10 AMENDED — release at window end only if the
    occurrence is settled (confirmed hint, observed posted outflow,
    or manual release); unsettled occurrences on items with an
    observable channel extend 1bd at a time to a +2bd cap, then
    release loudly flagged "released without a confirmed payment"
    (audit events hold_extended_unsettled / hold_released_cap;
    release_reason recorded per occurrence); (e) items with no
    observable channel release at window end as before — flagged as
    the synthesis's one judgment call, Louis may overrule. B's union
    rule stays rejected, now on 11b alone (the absorption rationale
    is struck from the record). U-1 CLOSED: windows wrap the
    configured date computed calendar-truly under 12-R; learned dates
    govern only once accepted into config.

13. **Business-day calendars are LOCALE-AWARE, not US-hardcoded
    (Louis, Dec 19 ~00:26 PST).** ZenithGrid is open source and runs
    wherever users download it; a user in Dubai, Japan, China, or
    Russia has payments moving on THEIR calendar. Every rule in
    decisions 4 and 12-R that says "US holiday" is amended to "the
    account's locale calendar": weekend definition, holiday set, and
    cluster detection all follow the locale attached to the account
    (Louis's own accounts default to US). The design needs a
    mechanism that tracks holiday schedules for many localities and
    keeps them current. Louis's constraints on the mechanism: a cron
    or scheduled refresh pulling from a reputable machine-readable
    source is the expected shape; do NOT spend AI tokens on calendar
    upkeep if a data source or library makes that unnecessary.
    Mechanism investigation commissioned (sources, coverage incl.
    hard cases like China's adjusted working weekends and lunar
    holidays, self-hosted/offline behavior, per-locale data model);
    recommendation to follow.

13b. **Calendar scope and configuration (Louis, Dec 19 ~00:27 PST).**
    (i) The locale calendar governs the LEARNING analysis too, not
    just window math: the decision-12 hint/scheduling-adjustment
    analysis (shift classification, cadence inference, what counts as
    an informative weekend/holiday observation) interprets every date
    against the calendar the user is actually on. (ii) The calendar
    is a user setting, offered at setup AND on the config page: the
    user picks their country/calendar, chooses whether to track
    holidays at all, and which holidays to track. (iii) Defaults at
    first: holiday tracking ON, calendar = United States. Defaults
    are starting points, never locks — the user's selection is config
    with provenance like every other learnable-adjacent setting.

    CLARIFICATION demanded by Louis Dec 19 ~00:30 PST (he caught the
    soft spot in the phrase "payment confirmed"): the settlement-aware
    release is AUTOMATIC and never assigns homework. No user is ever
    required to log in or confirm anything for a hold to release; a
    user who never opens the app gets the window, the tail, and the
    +2bd cap release, flagged. The confirmed-hint path (decision 11)
    is one release ground, not the only one. Louis's follow-up, also
    recorded verbatim in substance: we do NOT have merchant data tying
    an outflow to a line item (decision 10d probe), so the automatic
    leg — "an observed matching outflow that has posted" in 12-R(d) —
    rests on the matcher's amount+date match, i.e., on the confidence
    figure of decision 11c, not on certainty. OPEN SUB-QUESTION
    (committee, narrow): what confidence policy governs auto-release —
    any posted match, high-confidence matches only, or no auto-release
    (confirmed/manual/cap only) — weighed under Louis's asymmetry and
    the no-homework rule. Until it settles, 12-R(d)'s text stands as
    written but the word "settled" must always be explained as
    "observed match posted," never as merchant-verified.

    AUTO-RELEASE CONFIDENCE POLICY SETTLED Dec 19 ~00:33 PST
    (auto-release-confidence.md; answers Louis's ambiguity press:
    two similar payments, two similar line items, and a user who
    never taps anything). 12-R(d) is narrowed — its unqualified
    "observed matching outflow" text does not stand. Auto-release
    fires ONLY inside an exact-signature band, ALL five conditions
    required: (1) amount exact to the cent against the 11b baseline
    (any drift fails the band); (2) established signature — at least
    2 prior user-CONFIRMED occurrences for the item and 0 rejected
    pairings (first and second occurrences can never auto-release);
    (3) the outflow posts on the item's expected pull date (locale
    calendar anchor) or the first business day after; (4) UNIQUE
    PAIRING BOTH WAYS — no competing claim on the outflow and no
    second same-amount outflow in the window (Louis's two-similar-
    payments case fails here by construction); (5) observable
    channel. The band is defined by these conditions, NOT by the 11c
    percentage (an uncalibrated display heuristic; band members read
    ~99% naturally). The auto leg acts only at window end / during
    the tail — never before window end (confirmed hints still can).
    Below the band: the tail runs to the +2bd cap and releases
    flagged "released without a confirmed payment"; the user SEES
    the match and its confidence in the copy, but their tap is never
    required and never on the critical path — a verdict given a week
    later is recorded for learning, the money was freed on schedule
    regardless. Auto-release never marks the occurrence paid (state:
    released-unconfirmed), never teaches the matcher, never shortens
    the configured window — under those three disciplines it does
    not cross 11b. Audit: hold_released_observed_match with full
    evidence snapshot (teaches_matcher: false). A post-release Reject
    logs hold_release_match_rejected and SUSPENDS that item's band
    eligibility until re-earned by new confirmations — one
    coincidence burns the band. Fallback: accumulating cross-item
    rejects trigger retreat to no-auto-release (policy iii).
    Record correction: round-3 synthesis's "the tail never releases
    on inference" does not survive as written — the observed-match
    leg IS inference; the honest sentence is the band discipline
    above. Knowingly accepted risk: the residual in-band coincidence
    (exact amount, on-day, unique, still not the bill) — shrunk, not
    zero, and it fails in the expensive direction; accepted because
    the alternative taxes every occurrence forever, and the audit
    trail + self-suspending band keep each case visible and
    non-recurring.

14. **"Covered means hands-off" disclosure (Louis, Dec 19 ~00:35
    PST).** Louis named the residual coincidence from the user's
    side: a $25/mo bill on the trading account, and the user spends
    $25 (or $24.99) on the Coinbase debit card in the same window —
    the system may take the card spend for the bill's payment, the
    real bill then hits an account whose hold already released, and
    the user is in arrears. His requirement: make it VISIBLE to the
    user that any item they tag as covered needs those funds left
    alone, and highly encourage users never to use the debit card
    tied to the trading account for other purchases that could
    confuse the system. Design form: a plain statement at the moment
    a hold is armed (the add-item flow, the items-list toggle, and
    the report-frame toggle all carry it — decision: same config,
    every surface), repeated in short form on the item row while a
    hold is armed. The statement says, in bill-first plain language:
    the system recognizes the bill's payment by amount and timing
    only — it cannot see merchant names — so a similar-amount
    purchase from the same account near the due date can be mistaken
    for the bill; leave the covered funds untouched, and do not use
    this account's debit card for everyday spending. Recorded
    boundaries: the guidance REDUCES coincidence frequency; it never
    shifts blame — the exact-signature band, the tail, the cap, and
    the reject-suspension machinery carry the safety whether or not
    the user follows the guidance. Note the band already blocks
    Louis's $24.99 variant from auto-release (condition 1: exact to
    the cent); the disclosure covers the exact-amount remainder and
    the hint-confirmation surface, where a user could mistake the
    card spend for the bill with their own eyes.

14b. **Attribution wording for the disclosure (Louis, Dec 19 ~00:36
    PST).** The decision-14 statement must make the source of the
    limitation visible, concisely and without blame in any
    direction: it is a current limitation of the data Coinbase
    provides through its API — transactions carry no merchant
    identification, so two transactions in the same time range and
    the same dollar-amount range cannot be positively told apart.
    Not Coinbase's fault, not ZenithGrid's or Romero Tech
    Solutions' fault; a fact about the data, stated so the user
    understands WHY the care is needed: be careful about extra
    spending on the Coinbase debit card tied to the account.
    Candidate copy for the build to finalize: "Coinbase's
    transaction data doesn't include merchant names, so this bill's
    payment is recognized by amount and timing. A similar-amount
    purchase in the same window can't be told apart from the bill
    with certainty — leave the covered funds untouched, and avoid
    extra spending on this account's Coinbase debit card."

15. **Coverage loss on drawdown — REQUIREMENT from Louis (Dec 19
    ~00:38 PST); mechanism commissioned to the committee, code-first,
    report back for Louis's review.** The scenario: a user withdraws
    funds (his example: an emergency withdrawal) and the balance no
    longer supports items previously shown as covered. Louis's
    non-negotiables: (i) users are WARNED that a withdrawal can leave
    a previously covered item no longer covered; (ii) if the math no
    longer supports covered, the system automatically stops treating
    the item as covered — unchecked/toggled off in effect, never left
    standing on stale math; (iii) the user is NOTIFIED, naming the
    cause and the specific line items ("because of this withdrawal,
    these items you had as covered are no longer covered"); (iv)
    NEVER silent or background-only — the loss of coverage is an
    acknowledged state change, not a quiet recomputation. Louis
    floated one alternative for the committee to evaluate: letting
    the user select which items lose coverage, instead of the
    waterfall order deciding. Open design ground the committee owns:
    detection point and latency (coverage today is a waterfall
    recomputed per report — expense_service.compute_expense_coverage;
    withdrawals are observed via sync, not initiated in-app), the
    armed/covered/holding state model when coverage flips, an
    actively engaged hold whose account draws down mid-window,
    re-coverage when funds return, audit-log entries, and surfaces.

15b. **No false alarms when a covered expense is simply PAID
    (Louis, Dec 19 ~00:40 PST — amendment to the decision-15
    commission, binding on the committee's design).** The mirror
    case: a withdrawal that IS a covered expense being paid (his
    example: $2,500 rent drawn from the account) mechanically lowers
    the balance, and a naive recomputation then reports other items
    as no longer covered — creating alarm, harm, and an unnecessary
    surprise where nothing went wrong. The user paid a covered bill;
    the other bills are covered and due in their time. Two
    distinctions the design must honor: (i) a drawdown matched to a
    covered item's own payment is the system working as designed, not
    a coverage event for the remaining items; (ii) an item covered
    by monthly PROJECTED income (the waterfall covers from balance
    plus the income it generates) must be judged on that basis — it
    is not "uncovered" merely because today's balance dipped after
    another covered bill was paid; coverage loss is declared only
    when the item loses coverage on the basis it was covered on,
    actual spend path vs. projection kept distinct. Decision 15's
    "never silent" and 15b's "never cry wolf" bind together: notify
    when coverage is genuinely lost, never when a covered expense is
    simply paid.

16. **Simulate the CURRENT coverage implementation (Louis, Dec 19
    ~00:41 PST).** Before the coverage-loss design settles, Louis
    wants the coverage/reporting code AS IT EXISTS TODAY run through
    simulations to find where it is weak and where it breaks down.
    His stated suspicions, to be tested against the real code, not
    argued: (i) adding extra funds appears to help cover NO expenses
    (deposits don't visibly move coverage); (ii) symmetrically,
    withdrawing funds to PAY a covered expense makes coverage look
    lost — including for that same expense when it comes up in the
    next monthly report — because the report recomputes from the
    post-payment balance; (iii) the flows are not segmented, so the
    reporting is inaccurate and users get negatively surprised when
    they start making payments. Deliverable: scenario results against
    the real compute_expense_coverage, a weakness list, and what
    segmentation of flows would make the reporting accurate. Feeds
    the decision-15/15b committee synthesis; Louis reviews.

15c. **State anchoring clarified (Louis's question, Dec 19 ~00:44
    PST).** Louis asked whether the remembered coverage state runs
    report-to-report or snapshot-to-snapshot, and whether a user
    re-running the weekly report many times in a week risks false
    reporting — "is there a such thing as too many times?" Answer
    from the members' code findings, adopted into the design:
    reports are pure READS. Report generation never writes coverage
    state and never triggers a flip evaluation; re-running a report
    re-runs the same pure function against the same daily-snapshot
    inputs, so identical inputs give identical outputs — there is
    no such thing as too many times. The remembered state is written
    only by the single detector, on input-vintage changes (the 24h
    transfer sync, the 24h balance snapshot, manual transfer entry),
    and every state row records its input vintage and config
    fingerprint. The one real hazard is the opposite of Louis's
    worry: MIXING bases. The daily goal-snapshot path computes
    coverage on a different basis (realized-profit income, no
    balance input — goal_snapshot_service.py:263) than the report
    path; diffing state across those bases would manufacture
    phantom flips. Hence the members' rule: ONE canonical evaluation
    basis (report-path inputs) for all state diffs, plus Member A's
    confirmation gate (a change surfaces only once it persists
    across two evaluations) so a single volatile vintage cannot cry
    wolf either.

15d. **Drift across a week of runs (Louis, Dec 19 ~00:45 PST —
    correction of the 15c framing, added to the simulation
    commission).** Louis's actual question was NOT same-day re-runs:
    a user runs the weekly report Monday, Tuesday, Wednesday,
    Thursday, Friday, and again Friday, while multiple transactions
    land in the account on those days. Is there drift risk — do
    successive daily vintages compound or misalign so later reports
    report falsely, or holds get calculated falsely? Named drift
    vectors for the simulations to test: (i) three clocks, three
    vintages — the balance snapshot (24h), the transfer sync (24h,
    different schedule), and the trader's live balance read (60s
    cache) can disagree, and a hold sized off snapshot data can
    diverge from the live balance the trader actually sees; (ii)
    ordering skew — a transaction visible to the transfer sync
    before the balance snapshot reflects it (or the reverse) must
    not be double-counted or double-added-back by the
    payment-adjusted evaluation in decision 15b; (iii) projected
    income is derived from the balance, so successive snapshots
    across a week of inflows/outflows must not compound the
    projection in a way that manufactures or erases coverage;
    (iv) the Friday-again case — two runs in one day with a
    transaction landing between them. The simulation report must
    give a verdict per vector: real drift, harmless staleness, or
    none, with the mechanism cited.

17. **Build standards for the implementation phase (Louis, Dec 19
    ~00:54 PST — applies when coders engage on the trade-hold /
    coverage-loss plan, and standing for the building team).**
    (i) Test-driven development: FAILING TESTS FIRST (red before
    green), always. (ii) Test-heavy, with smoke tests where possible.
    (iii) Tests must be NON-MASKING where possible — a test that
    cannot fail, swallows errors, or mocks away the behaviour under
    test does not count. (iv) Do not burn throughput or rate limits
    in tests (his example: point/rate-based external APIs) — mock
    rate-limited external dependencies instead of calling them live.
    (v) Complete test coverage over the new code being shipped.
    These sit on top of the repo's standing gates (zero failures,
    zero warnings on the final SHA; select_tests.py --run; ponytail
    review) and are part of the coder-ready handoff criteria for
    this plan.

18. **Gains-funded spending is not erosion; coverage accounting
    principles (Louis, Dec 19 ~00:58 PST — ruling input to the
    coverage-loss synthesis, arising from the simulation results).**
    (i) Recording must be accurate and consistent, must take
    SCHEDULED withdrawals into account, and must never produce
    outlandish projections merely because the account balance
    changed (the S7 Grid-B pathology — derived income inverting
    when the balance falls, a 781,256% derived return — is exactly
    what this forbids; projections key off earnings and scheduled
    flows, not off a balance snapshot's side effects). (ii) The
    accounting must SEGMENT flows: spending against covered expenses
    out of gains actually made is the system working and must be
    taken into consideration as such — it is NOT balance erosion.
    (iii) Genuine insufficiency is a TREND judgment: if over a month
    or two the balance is consistently drawn down because earnings
    are not sufficient to cover expenses, it is reasonable and
    honest to say so ("you're working with less; what you've been
    earning isn't sufficient to cover your expenses") — on that
    timescale, not on a single snapshot. (iv) NEW-expense seasoning:
    when an expense is added and last month's gains indicate it is
    covered, it may need to wait a month before it can actually be
    drawn on — the supporting gains must first actually land in the
    account and raise the balance, and only then can the expense be
    drawn down against them. Indicated coverage first, drawable
    coverage once the gains are in the account.

19. **Symmetric one-month seasoning — Louis's proposal to test
    (Dec 19 ~01:01 PST; exploratory, NOT a settled ruling).** Louis's
    completed thought: additions to the account should not count for
    at least a month — deposits and gains must sit and prove they
    have contributed before they raise what counts as covered — AND
    withdrawals should not count for a month either. His hypothesis:
    seasoning both directions damps the drift and the negative
    surprises the simulations exposed. His direction: run it by the
    committee, make it part of the simulations, report back.
    Recorded open tensions the committee must price honestly, not
    paper over: (i) decision 15 requires de-coverage that is never
    silent — a month's lag on the withdrawal side delays exactly the
    notice 15 demands, at least for coverage-status purposes;
    (ii) the trader's live-funds safety cannot pretend withdrawn
    money is still there — seasoning, if adopted, presumably binds
    the coverage/projection basis, not the live balance the holds
    clamp against (Member B's mid-window rule); the committee must
    draw that line explicitly; (iii) "a month" needs a definition
    (calendar month, 30 days, or one report cycle) and a per-tranche
    aging rule; (iv) whether a very large withdrawal is treated
    differently from ordinary flows. Extends decision 18(iv) from
    new-expense seasoning to all flows.

19b. **The seasoning period is the item's own billing period
    (Louis, Dec 19 ~01:02 PST — refinement of decision 19).** Not a
    flat month: if a bill is biweekly, the biweekly period is the
    window in which an addition counts or doesn't count, and a
    withdrawal counts or doesn't count. Deposits and withdrawals
    need time to affect things before the next debit of THAT item
    is due. Consequences the committee and simulations must handle:
    seasoning is PER-ITEM, keyed to each item's cadence, so a single
    list mixes horizons (a biweekly item seasons in two weeks while
    a monthly item is still seasoning); the seasoned basis is
    therefore per-item, not one account-wide number; and the cadence
    that governs is the item's configured cadence (decision 12's
    learned cadence only once accepted, per the standing
    config-governs rule).

20. **Final review scope (Louis, Dec 19 ~01:04 PST).** The final
    review must cover EVERYTHING discussed so far that has not yet
    been implemented — the whole big picture, not only the
    coverage-loss package. That is: decisions 1–11 with 7b, 9b, 11c;
    decision 12 as revised by 12-R; decisions 13/13b with the
    holiday-calendar mechanism; the auto-release confidence policy;
    decisions 14/14b; decisions 15/15b/15c/15d with the member memos,
    both adversarial reviews, and the simulation results (S0–S8);
    decision 16's segmentation question; decision 17's build
    standards; decision 18's accounting principles; decisions
    19/19b on seasoning with the committee evaluation. The synthesis
    reconciles the full corpus into one coherent plan, names every
    item still needing Louis's ruling explicitly, and ends at
    coder-ready: the point where coders can be engaged on
    implementing the plan under decision 17's standards.

21. **The governing test is least negative surprise (Louis,
    Dec 19 ~01:10 PST — stated after the final report, as the
    criterion the whole design must be judged by).** What Louis is
    after: the configuration that provides the LEAST NEGATIVE
    SURPRISE to the user. The user is fully informed and knows what
    is covered and what is not; things do not flip unduly when the
    item would in fact be covered by the time it comes due; no
    confusion; and no smoke — the report must be consistent and
    reliable: if it says an item is covered, it IS covered; if it
    says not covered (for example because of an unplanned
    withdrawal), it is NOT covered. Accuracy over comfort, always.
    Direction: finish the simulation runs — a comparative round
    scoring the candidate configurations against an explicit
    negative-surprise metric (false-covered weighted above
    false-uncovered, per Louis's standing asymmetry: a bill in
    arrears is the expensive surprise) — and report which
    configuration minimizes it. The FINAL-SYNTHESIS seasoning
    position (wrapped seasoning) stands only if it wins that
    comparison; if a simpler configuration wins, the synthesis is
    amended to match.

22. **"Most bills are paid from the bank" — REJECTED as an
    assumption (Louis, Dec 19 ~01:18 PST, during the ruling
    walkthrough of item 2).** Louis challenged the premise
    directly: where did it come from, and did the committee make
    it up? Record correction, verified against this file:
    decision 6 — Louis's actual ruling — never said it. Decision
    6 says a user who lists a bill on their trading account
    expects the funds available there; if the bill is paid from a
    personal bank account, the user still expects to WITHDRAW the
    funds from the trading account and transfer them in time.
    The sentence "per decision 6 most bills are paid from the
    bank anyway" appears only in decision 10's rationale, as a
    committee gloss that over-read decision 6; it is not Louis's
    statement and was never measured. Louis's model, stated now:
    itemized bills are expected to be paid from this account, or
    funded by withdrawals from it — withdrawals may be an
    AGGREGATE lump covering bills due in the same week — and the
    user manually flagging an item as paid/covered is the
    expected journal path in that case. He does not expect the
    bank-paid assumption to hold water for users paying from
    their Coinbase account. Consequences: (i) ruling item 2's
    pricing ("a standing tax on the common case") rested on the
    rejected premise and item 2 is HELD for reframing — on the
    corrected premise the observable event is the withdrawal
    (individual or lump) plus the user's manual flag, and the
    class of items with genuinely no observable channel is much
    smaller than the item assumed; (ii) the lump-withdrawal
    allocation question, deferred in round 2 as a future Louis
    decision, is REOPENED by this statement and joins the ruling
    list; (iii) no other settled text may cite "most bills are
    paid from the bank" as a fact.

23. **S9 result ACCEPTED; ruling item 1 settled; seasoning as a
    planning basis is OUT (Louis, Dec 19 ~01:20 PST).** On the S9
    least-negative-surprise table, Louis accepted candidate B —
    the fixed waterfall (F1–F7) with Member B's payment-adjusted
    evaluation, on live figures, no seasoning, no confirmation
    gate — as the coverage basis ("I like that. Really
    accurate."). Consequences: (i) ruling item 1 resolves with
    it: there is no seasoned planning verdict left to lag, so
    decision 15(ii)'s flip binds the verdict — the status of
    record and the planning figure are the one live evaluation;
    (ii) FINAL-SYNTHESIS Phase 6 (seasoning as planning basis)
    is STRUCK per decision 21's amendment clause; (iii)
    indicated/drawable survives only as a display annotation on
    the live verdict, never as the verdict (the F candidate's
    FU 86.462 is the measured price of making it more); (iv) the
    shock break and flow netting are validated mechanisms
    (false-covered 92.234 → 0.491, a 99.5% cut) and remain the
    required wrapping if a seasoned display is ever reinstated;
    (v) the blanket two-evaluation confirmation gate does not
    ship (candidate C: pure lag cost, and it manufactured
    false-covered on S5b). The synthesis is amended accordingly
    when the build plan is finalized.

24. **Ruling item 3 SETTLED — the picker stays rejected
    (Louis, Dec 19 ~01:22 PST).** Louis accepted the committee
    recommendation: no flip-time picker. The waterfall's list
    order decides immediately; flip-time agency is dismiss, or
    reorder for the next evaluation. The accepted cost is on the
    record: for a never-reordered list the triage order is an
    accident of creation sequence, and no surface may claim the
    order was the user's choice. The calm-time "protect first"
    pin remains a named fast-follow Louis can call up; it is not
    in v1.

25. **Ruling item 4 settled in principle; daily re-evaluation
    requirement added (Louis, Dec 19 ~01:25 PST).** Item 4:
    Louis likes the in-between — the arm switch never cancels
    itself, rendered greyed/inactive while the item is
    uncovered, with the facts on the row. The committee's
    caveat stands as a verification step, not a blocker: the
    actual renders get shown to Louis when he is stopped.
    New requirement from Louis, same exchange: a coverage loss
    must not wait for the next scheduled report to reach the
    user. For any scheduled report (his example: weekly),
    DAILY re-evaluations run behind it; when an evaluation
    detects that a withdrawal (or other cause) has impacted
    coverage, a notification — email or equivalent — goes out
    saying so, in forward-looking terms: the withdrawal
    impacted your projections and what you will be able to
    cover in the coming week or month. Louis floated a user
    flag to turn daily re-evaluations on; whether daily is the
    default with an opt-out, or opt-in, is recorded as an open
    detail folded into ruling item 5. Relation to the settled
    design: the detector's triggers already bound detection to
    ~24h (24h transfer sync + daily snapshot backstop); this
    decision (i) decouples notification from the report
    schedule explicitly, and (ii) adds the forward-looking
    projections-impact content to the notice, which the flip
    notice as designed did not carry.

25b. **Daily re-evaluation is user-toggleable (Louis, Dec 19
    ~01:25 PST, settling decision 25's open detail).** The
    toggle is required, and the option is offered up front.
    Louis named the acceptable shapes himself: off by default,
    or on by default with a note telling the user exactly why
    it is on, or an explicit choice presented up front. His
    stated purpose governs: users are told sooner rather than
    later whether a withdrawal has put them at risk. Recorded
    build default, from that purpose plus decision 15's
    never-silent rule: ON by default, with the explanatory note
    and the toggle visible where the note appears; Louis can
    flip the default when he reviews the renders.

26. **Ruling item 5 SETTLED — notification (Louis, Dec 19
    ~01:29 PST).** Louis accepted the committee reconciliation:
    email at first detection is the primary channel (SES/SMTP,
    the scheduled-report transport); Telegram is the opt-in
    second channel; the WebSocket toast is bonus-only; the
    in-app banner and item rows are the persistent record.
    Timing is first detection — no confirmation gate (S9
    independently measured the gate as pure lag that once
    manufactured a false covered). Damping as recommended:
    the first flip of an item in a rolling window emails
    immediately; repeat flips of the same item inside the
    window update the in-app record and append to the standing
    notice, with a single digest line if they accumulate;
    regains stay quiet and in-app. This composes with decision
    25/25b: the daily re-evaluation (toggleable, default on
    with its explanatory note) is the detection rhythm behind
    these notices, and the notice carries the forward-looking
    projections-impact content decision 25 requires.

27. **Ruling item 6 SETTLED — diffuse-cause copy (Louis,
    Dec 19 ~01:30 PST).** Louis agreed with the committee's
    call: below the ≥80% single-cause threshold, the notice
    decomposes (cardspend total, other transfers, labeled
    trading/valuation residual) and never names an invented
    culprit. Locked in without further argument at Louis's
    word.

28. **Ruling item 7 SETTLED — decision 14's second clause is
    IN (Louis, Dec 19 ~01:31 PST).** The arm-time disclosure
    gains the sentence: covered is a current check against a
    moving balance and projected income; it can change without
    the user doing anything wrong, including when other covered
    bills are paid; and when it changes, the system will say
    what changed and why.

29. **Ruling item 8 SETTLED — $0-pricing fallback approved
    (Louis, Dec 19 ~01:33 PST).** Louis agreed with the
    committee: holdings missing from the Coinbase bulk price
    list get an exchange-feed price fallback instead of a
    silent $0, and the price source is labeled wherever the
    figure is shown. This closes the open decision raised
    Dec 18 (13 of the demo account's ~267 currencies priced
    at $0, ~$100–300 undercount feeding every coverage
    verdict and hold).

30. **Ruling item 9 RATIFIED — shock break + flow netting as
    standing spec (Louis, Dec 19 ~01:34 PST).** Louis ratified
    both mechanisms without further argument: (a) the
    shock-break trigger — any outflow larger than the item's
    own covered amount collapses that item's seasoned basis
    to live immediately; (b) the netting rule — unambiguous
    pairings of offsetting flows within one period cancel for
    seasoning purposes, ambiguous pairings do not net, every
    pairing is audit-logged. Post-S9 scope: these bind any
    future seasoned display, which may only ship in this
    wrapped form; nothing in the v1 build (candidate B, live
    verdicts) depends on them.

31. **Ruling item 10 RATIFIED with a pin — transfer-sync
    cadence stays 24h for v1 (Louis, Dec 19 ~01:36 PST).**
    Louis ratified the committee's call: no tightening now.
    PIN, in Louis's words: "keep a pin in that — we need to
    review this later." The review is data-driven by design:
    once the build ships, the audit log's occurred_at vs
    detected_at pairs give the real detection-lag
    distribution, and the cadence question gets revisited on
    that evidence — whether the lag is hurting anyone is
    exactly what the review checks.

32. **Reframed ruling item 2 SETTLED — settlement tail is
    per-occurrence and evidence-based; 12-R(e)'s item-level
    carve-out is STRUCK (Louis, Dec 19 ~01:44 PST, accepting
    the reframing round's recommendation; memos
    reframe2-member-a/b/c.md).** On the decision-22 premise
    there is no class of item with "no observable channel."
    Per occurrence: (i) attested settlement — a decision-11
    hint confirm, a confirmed lump allocation, or the user's
    manual flag — settles at any time and releases an engaged
    or tailing hold; (ii) a band-grade cardspend match
    releases as `observed_match` exactly as the auto-release
    policy settled; (iii) an observed-but-unattributed
    withdrawal keeps the tail running to the +2bd cap without
    ever settling on its own (`release_reason` gains
    `flagged_paid`; audit events per Member B's memo);
    (iv) pure silence — nothing observed, nothing flagged —
    tails only while the item is new to silence (its first
    two consecutive silent occurrences); after that the
    occurrence releases at window end, the chronically silent
    item being treated as paid by a route outside the
    account's reach (round 3's honest boundary). No
    auto-settle on withdrawal patterns in v1. Copy differs by
    state per Member C's drafted strings; silence never
    shortens a tail within the earned period, and lump
    withdrawals categorically fail the band's unique-pairing
    condition.

33. **Lump allocation SETTLED — hybrid: authoritative flags,
    unique-subset proposals only (Louis, Dec 19 ~01:44 PST,
    accepting the reframing round's recommendation).** (i)
    The manual flag is always available (one tap, item row
    and report frame per decision 8), is pure attestation
    ("this occurrence is paid"), settles on the user's word,
    writes the observation/allocation record, and is
    retractable as a record correction — funds never claw
    back. Flags retro-link when the withdrawal row syncs in
    later (flag-first is the common case at 24h sync).
    (ii) The system PROPOSES an allocation only when exactly
    one subset of the week's unsettled occurrences matches
    the lump: exact to the cent, within 11b tolerance with
    the difference shown, or a unique fullest subset with
    the remainder shown as its own line. Ambiguity means no
    proposal; user flags draw down the residual pool and the
    engine re-runs, so ambiguity dissolves by attestation.
    (iii) Over-lumps (exceeding everything due) get no
    proposal in v1 — flag path only. (iv) No list-order
    allocation, ever (decisions 11b/24). (v) A rejected
    proposal frees the lump fully to the unallocated pool and
    permanently suppresses that pairing. (vi) Storage per
    Member B: `reporting.expense_payment_allocations`,
    snapshotted amounts, bundle-atomic verdicts, keyed on the
    transfer's stable local PK so in-place sync revisions
    supersede proposals but never void attestations.
    (vii) Teaching: confirmed allocations teach the amount
    facet at full weight; date/shift/cadence facets get
    corroboration only (a withdrawal date is the user's
    funding act, not the merchant's pull).

**DESIGN FINAL (Dec 19 ~01:44 PST).** With decisions 32–33,
every ruling item from the FINAL-SYNTHESIS is settled:
items 1–10 (decisions 23–31) plus the two questions decision
22 reopened (decisions 32–33). The FINAL-SYNTHESIS stands
amended per decision 21/S9 (candidate B is the coverage
basis; Phase 6 seasoning-as-planning-basis struck; the
confirmation gate does not ship) and per tonight's rulings.
The build awaits Louis's start signal, under decision 17's
standards (failing tests first, non-masking, full coverage
of new code) and the standing gates.

34. **START SIGNAL + queue authority (Louis, Dec 19 ~01:46
    PST).** With the design final, Louis directed: put the
    build in the queue at an appropriate place, re-evaluate
    the queue and reorder where it makes sense — with his
    explicit authority to make that reorder — and reaffirmed
    authority for tags and deployments. His charge for the
    night: "Surprise me in the morning. Let's see how much of
    this stuff is actually done when I wake up." The build
    proceeds under the standing gates (fetch first, ponytail
    full, TDD red-first per decision 17, zero failures and
    zero warnings on the final SHA, feature branches only,
    branch hygiene) and the Dec 15 standing deploy
    authorization.
