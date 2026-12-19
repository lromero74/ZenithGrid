# Committee Memo — Member B (Engine / Math Lens), Round 3

**Question (reopened U-1, per DECISIONS.md round-3 note):** Louis disputes
the round-2 rejection of window widening. His two mechanisms: (1) a
withdrawal rescheduled earlier for a weekend/holiday must be reserved
sooner — he does not accept that the ±3-business-day buffer covers it
100%; (2) a pull landing after a weekend/holiday may not reconcile right
away, so funds may need to sit later — reconciliation windows must be
considered. **Mandate clarification (Louis, Dec 19 ~00:18 PST):** this is
a brain dump, not a decision. The committee does not fold; it runs the
arithmetic with both mechanisms in the model and reports what the math
shows. **Cost principle (Louis, Dec 19 ~00:20 PST, settled):** a covered
expense tagged for a trade hold takes precedence over trading, safety
orders, and DCA. Under-holding (bill fails, arrears + fees) is far
costlier than over-holding (a missed entry; the next one comes along).
All pricing below uses that asymmetric weighting.

**Scope:** design only; no code changed. All weekdays/holidays below
verified against the real 2026–2027 US calendar.

---

## 1. The model round 2 actually used — and the two variables it set to zero

Round 2's coverage claim (C's B-1, adopted by the synthesis) is a
statement about **one date**: the pull date, measured against the anchor.
The model underneath it silently assumed:

- **Anchor error = 0.** The config shift rule (decision 4) is correct, so
  the anchor *is* the expected pull date, and the only question is how
  far the actual pull can sit from it.
- **Act date = money-gone date.** The pull "happens" on the date in the
  feed, and the hold's job ends there.

Neither assumption survives contact with the record this committee
itself built:

- Decision 4's shift rule is, by the synthesis's own words, "a recorded
  guess" (default: next business day) until decision-12 learning or the
  user corrects it. Anchor error is not a tail case; it is the expected
  condition for every item that has never been corrected. A wrong-direction
  rule displaces the anchor a full **2 business days** from the actual
  pull (rule says next, merchant does prior: anchor = nominal +1bd,
  actual = nominal −1bd).
- C's own B-3 established that cardspend timestamps are **posting**
  dates that lag the merchant's act, worst on weekends. There are three
  dates per occurrence, not one: the **nominal** date (config), the
  **act** date (merchant initiates; for cards, usually an authorization),
  and the **posting** date (the debit settles; money is unambiguously
  gone). The hold protects funds until the money is committed; the
  binding date for "too late to matter" is posting, because that is
  when an unprotected balance fails the debit.

One honest caveat on posting: card networks usually reserve funds at
authorization, which would shrink the posting risk for cardspend
specifically. But ZenithGrid cannot observe authorizations (decision
10e: the feed carries exactly 8 fields, posting timestamp only), some
debits post without a visible prior hold, and ACH-style pulls have no
authorization at all. The design must price the conservative case:
**money is gone at posting.** Where that assumption is wrong, it is
wrong in the safe direction.

With both variables restored, coverage is a statement about a stack:
**money-gone date = nominal + shift + processing delay + posting lag**,
measured against a window anchored at **nominal + config rule**. Each
term is small. The question is whether the stack fits in ±3bd. Round 2
proved it fits when only the first term is nonzero. Louis's reopening
asks about the full stack. He is right to ask.

## 2. Where C's arithmetic stands — Louis's mechanism (1), as stated

C's B-1 is correct, and I uphold it without modification: **a pure
calendar shift displaces a pull by exactly 1 business day, in every
calendar configuration, including holiday clusters.** Business-day
counting steps over holidays, so clusters stretch the *calendar*
distance without stretching the *business-day* distance. Proof by the
two worst clusters on the calendar:

- **Juneteenth 2026.** Nominal Sat Jun 20. Fri Jun 19 is the holiday.
  Prior business day = Thu Jun 18: 2 calendar days back, exactly **1bd**.
  Next business day = Mon Jun 22: exactly **1bd** the other way.
- **Christmas 2026.** Nominal Fri Dec 25 (the holiday itself). Prior =
  Thu Dec 24, next = Mon Dec 28. Both exactly **1bd** from nominal.
  A ±3bd window around any anchor in this space contains both with
  **2bd to spare**.

So on Louis's first mechanism *in the form he stated it* — "rescheduled
a day earlier because of the weekend or a holiday" — the answer is that
he is wrong, and provably so: the reschedule he describes is the 1bd
shift, the window already opens 3bd before the anchor, and the funds
**are** reserved sooner — two business days sooner than the earliest
date that mechanism can produce. No widening is warranted for the
weekend/holiday reschedule itself, and none is recommended below.

But his sentence had a second half: "things happen." Section 4 shows
the adjacent early-side mechanism his example didn't name — and there,
his unease is justified.

## 3. Louis's mechanism (2): reconciliation — the after side is where round 2's coverage ends

Test the brief's exact question: **can a pull act inside the window yet
post — money actually gone — after decision 10's fixed window-end
release?** Yes. Constructed entirely from ordinary parts, with a
*correct* config:

**Worked example L-1 (Christmas–New Year 2026–27).**
- Nominal **Mon Dec 28, 2026** (a business day; no shift in play; config
  correct, anchor = Dec 28).
- Window (decision 3): opens Tue Dec 22; **ends Thu Dec 31** (+3bd:
  Tue 29 = 1, Wed 30 = 2, Thu 31 = 3). Decision 10 releases at fixed
  window end.
- The merchant initiates **Wed Dec 30** — a 2bd processing delay,
  unremarkable for batch billers — **inside the window.**
- Posting: Thu Dec 31 is the first business day after the act; Fri
  Jan 1 is the New Year holiday; Sat–Sun follow. A posting that takes
  the cluster path lands **Mon Jan 4, 2027** — a 2bd posting lag, the
  same weekend-lag mechanism B-3 documented, with one extra
  non-business day in the path.
- Money-gone date: **Mon Jan 4 = anchor +4bd. The hold released at the
  end of Thu Dec 31. The debit settles one business day after the
  funds were freed** — into a balance the bots have had a full business
  day to trade.

No config error, no exotic merchant, no learned prediction involved:
2bd of processing delay + 2bd of cluster posting lag = 4bd of after-side
reach against a 3bd window. **Round 2's model could not see this case
because it equated the pull date with the money-gone date.** Louis's
reconciliation point is not a refinement of the shift question; it is a
different term in the stack, and it escapes.

**Worked example L-2 (the stack with anchor error — MLK 2027).**
- Nominal **Mon Jan 18, 2027** (MLK Day, holiday). Config rule: prior
  business day (anchor = **Fri Jan 15**). Merchant's actual rule: next
  business day — it acts **Tue Jan 19**. (Config wrong direction: the
  standing condition of every uncorrected item, §1.)
- Window end (base): Thu Jan 21 (+3bd: Tue 19 = 1, Wed 20 = 2, Thu 21 = 3).
- Posting lag 2bd from the act (posts Thu Jan 21) puts money-gone at
  exactly window end — covered only if release is end-of-day, **zero
  margin**. Any further slip (posting takes one more day across the
  cluster's tail, or the merchant retries) escapes.

**Supporting check (what clusters do NOT break).** Christmas 2027:
nominal/anchor Thu Dec 23; Fri Dec 24 is the observed Christmas holiday
(Dec 25 falls on Saturday). A pull acting Thu Dec 23 and posting after
the cluster lands Mon Dec 27 (lag 1bd) or Tue Dec 28 (lag 2bd) —
5 calendar days for a 2bd lag — against a window ending Wed Dec 29
(+3bd). **Covered, 1bd to spare.** Clusters alone do not defeat the
window; clusters *stacked on* delay or anchor error do. That is the
precise boundary.

## 4. Displacements outside the 3-member hypothesis space

The hypothesis space {prior bd, on the day, next bd} describes calendar
rescheduling only. Reality has three more displacement sources, none of
them calendar rules:

| Source | Direction | Reach (bd, vs. nominal) | Notes |
|---|---|---|---|
| Calendar shift | either | exactly 1 | §2; never escapes alone |
| Merchant processing delay / batching | late | +1 to +2 | initiates 1–2bd after nominal as standing practice |
| Early initiation (merchant pulls ahead of closures / to settle by due date) | early | −1 to −2 | worst in holiday weeks |
| Failed-debit retry | late | +2 to +3 after the first attempt | presupposes a failed first attempt |
| Posting lag | late (money-gone) | +1 typical, +2 across a cluster | B-3's mechanism; stacks on everything above |
| Anchor error (config rule wrong direction) | either | ∓2 vs. actual | the standing state of uncorrected items |

**Worked example E-1 (the early-side escape — Thanksgiving week 2026).**
- Nominal **Mon Nov 30, 2026**. Config rule: next business day (the
  recorded default), anchor = **Tue Dec 1**. Window opens Wed Nov 25
  (3bd back: Mon 30 = 1, Fri 27 = 2, Wed 25 = 3).
- The merchant's office closes for Thanksgiving week (Thu Nov 26 is the
  holiday; the office is dark Wed–Fri) and batches the pull early:
  **Tue Nov 24**. In business days from nominal that is −3bd
  (Fri 27 = 1, Wed 25 = 2, Tue 24 = 3) — a 2bd-early initiation stacked
  on the holiday week.
- Against the anchor, the pull lands **1bd before the window opens**.
  The hold engages the morning after the money left.

Note what E-1 is and is not. It is not Louis's stated mechanism (that
is the 1bd shift, §2, covered). It is an early-initiating merchant plus
a wrong-direction config default plus a holiday week — three ordinary
things at once. It escapes by exactly 1bd, and only in a cluster week.
That shape — *escapes are cluster-shaped* — is what the fix in §6 is
keyed to.

## 5. The coverage boundary, stated exactly

Against the base ±3bd window:

- **Before side:** every single mechanism is covered (worst single:
  −2bd early initiation, or −2bd anchor-vs-actual spread — 1bd spare).
  Escape requires a compound: ≥2bd early initiation **and** a
  wrong-direction config, in a holiday week (E-1). Max realistic reach:
  **anchor −4bd**, escape margin 1bd.
- **After side:** single mechanisms are covered (posting lag alone
  ≤ +2bd; processing delay alone ≤ +2bd — 1bd spare). Two ordinary
  mechanisms stacked escape: delay + cluster posting (L-1, **+4bd**,
  no config error), wrong-direction config + posting (L-2, **+3 to
  +4bd**). A failed-first-attempt retry cycle reaches **+4 to +5bd**
  but presupposes a failure the hold exists to prevent. Max realistic
  reach: **anchor +4bd** (+5bd in the retry tail).
- **Verdict on round 2:** the synthesis's sentence "for shift it buys
  no coverage at all" is true of *shift* and false of the *window*.
  Round 2 answered the shift question correctly and the coverage
  question incompletely, because its model had one date and a
  guaranteed-correct anchor. Louis's mechanism (1) as stated does not
  escape; his mechanism (2) does, by 1bd, through the after side.

## 6. Pricing, under Louis's asymmetric weighting

Deliberately aggressive bounds, not fake precision. Idle cost: assume
the trading system could earn 0.15%/day on held funds (≈73%/yr simple —
an upper bound, not a forecast). A $2,000 hold idled one extra day
costs ≤ **$3** of expected return; a $25 hold (Visible), ≤ 4 cents.
Failure cost for one escaped debit: returned-payment fee ~$25–35, late
fee ~$25–50, possible service interruption and a reportable late mark —
**$50–100+ in cash**, plus the outcome Louis named as the worst
surprise: a bill in arrears. Cash ratio alone is ≥ 15:1 against the
most expensive widening considered below; under Louis's stated
weighting (arrears ≫ missed entry), it is not close. Even at
*symmetric* weights, a 1-in-50 escape probability per cluster-adjacent
occurrence prices the failure at $1–2 expected, against ≤ $0.75 of
expected idle cost for the fix. The widenings below are cheap under
either weighting; they are adopted because the calendar evidence ends
there, not because the weighting demands them.

## 7. Revised recommendation — the minimal widening that closes the real gaps

Two mechanisms, both keyed to **facts** (the calendar; observed
settlement), neither keyed to any learned hypothesis. My round-2 union
rule remains rejected — it prices inference, fires every cycle, and
widens where the risk isn't. These widen only where the arithmetic of
§§3–5 says the risk lives.

**Rule 1 — Cluster extension (both sides, calendar-keyed).** Exact
wording proposed for the decision record:

> For each occurrence, evaluate each side of the window independently.
> If any US holiday falls within that side's span — on the before side,
> the calendar interval from window open to the anchor; on the after
> side, the calendar interval from the anchor to 2 business days beyond
> window end (the posting horizon) — extend that side by 1 business
> day for that occurrence. The extension is a deterministic function of
> the calendar and the configured schedule only. It does not depend on
> any learned hypothesis, observation, or prediction, and it applies
> identically whether decision-12 learning is enabled or not.

Verification against the worked examples: E-1's before-span [Nov 25 –
Dec 1] contains Thanksgiving → window opens Tue Nov 24, the pull day —
covered exactly. L-1's after-side interval [Dec 28 – Jan 5] contains
New Year → window ends Mon Jan 4, the posting day — covered exactly.
L-2's after-side interval contains MLK Day → end extends to Fri Jan 22,
restoring a 1bd margin. Ordinary occurrences (no holiday in span — the
large majority of months) are untouched: the extension is dormant
except where clusters make the stack dangerous. Cost: ~1 extra idle
day on roughly a fifth to a quarter of occurrences.

**Rule 2 — Settlement tail (after side only; amends decision 10's
release rule).** Exact wording:

> If, at the close of the (possibly cluster-extended) after-window, no
> outflow attributable to the item has been observed and the occurrence
> has not been confirmed paid (decision 11) or manually released
> (decision 10), the hold extends in 1-business-day steps, up to 2
> additional business days, releasing at the first observed outflow,
> confirmation, manual release, or the cap. The tail applies to items
> whose payments are observable in principle (the item has produced at
> least one observed outflow); for items with no observable channel it
> does not apply, and their after-window is the cluster-extended window
> alone.

The tail is the conservative mirror of decision 11: inference never
releases a hold early, and **silence never releases one on time
either** — release wants evidence of settlement, a confirmation, the
user's hand, or the cap. It is what covers the retry tail (+4 to +5bd,
§5), which no fixed margin sized by the calendar can honestly claim.
It assumes nothing about the merchant; it declines to assume the pull
is done merely because the calendar says it should be. Cost, worst
case: 2 extra idle days on occurrences that reach window end
unobserved — under §6's bound, ≤ $6 on a $2,000 hold, and $0 whenever
settlement is observed inside the window, which is the normal case.

**Explicitly not adopted:**
- **Flat widening** (e.g., ±4bd or +5bd after, always): pays idle cost
  on every occurrence of every item to insure against risks that are
  demonstrably cluster-shaped and silence-shaped. The evidence does
  not support a margin that never sleeps.
- **The union rule** (round-2 B §5): unchanged verdict. Widening keyed
  to an unaccepted prediction acts on inference (decision 11b) and,
  per §2, adds nothing against the pure-shift cases it was designed
  for. Rules 1–2 capture everything real the union rule gestured at,
  keyed to facts instead of hypotheses.
- **Any before-side margin beyond Rule 1:** the only before-side
  escape found (E-1) is closed by Rule 1 exactly; a further day would
  insure a compound (≥3bd-early merchant *and* wrong config *and* a
  non-cluster week) for which I found no realistic construction.

**Interaction notes.** Decision 3's per-item override still governs:
a user may widen or narrow any item's base window, and Rules 1–2 apply
around the result. Rule 2 requires the decision-9 audit log to record
tail extensions and their release trigger (observed / confirmed /
manual / cap) — one line per extension step. Rule 1's extension is
computable identically in both stacks from the shared US-holiday
calendar decision 4 already requires; it introduces no new parity
surface, because it is a function of dates and config only.

## 8. Bottom line for the record

- Louis's mechanism (1), as stated: **does not escape ±3bd** — proven,
  2bd to spare, all clusters. Round 2 upheld on the shift question.
- Louis's mechanism (2): **escapes by 1bd** through the after side,
  with a correct config, from ordinary delay + cluster posting lag.
  Round 2's coverage claim does not survive restoring the posting
  date and anchor error to the model.
- The fix is **+1bd where a holiday touches the window's span**
  (Rule 1) and a **bounded settlement tail** (Rule 2) — not a flat
  widening, and not the union rule. Total new idle exposure: ~1 day
  on cluster-adjacent occurrences, ≤ 2 more on unobserved ones.
- The user's-expectation test Louis set — nobody should be able to
  say "that's not how I expected this to work" — cuts in favor of
  exactly this shape: the window visibly breathes around holidays
  (which matches how users already think about bills and weekends),
  and a hold that hasn't seen the money leave doesn't let go just
  because the calendar ran out.

*— Member B, engine/math lens, round 3. Design only; no code changed.
Arithmetic grounded in DECISIONS.md 1–12, round2-synthesis.md,
round2-member-b-engine.md, round2-adversarial-b.md,
round2-adversarial-c.md (B-1, B-3), and the verified 2026–2027 US
calendar.*
