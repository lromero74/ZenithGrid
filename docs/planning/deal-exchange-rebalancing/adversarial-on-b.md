# Adversarial Review of Member B's Exchange-Algorithm Memo

**Reviewer:** Adversarial Reviewer 1, ZenithGrid deal-exchange design committee
**Target:** `member-b.md` (Member B, exchange algorithm)
**Cross-checks:** `member-a.md`, `member-c.md`, `consumer-trace.md`, and the code in this worktree (`origin/main @ 725dd39e8`)
**Yardstick:** Louis's stated intent — deal slots exchange like carbon credits; a maxed bot borrows from the member with the most deals available, one deal at a time, until no exchange is possible; effective % is DERIVED from the exchange; configured % and max-deals are read-only; the exchange contributes NOTHING to sizing and only changes HOW MANY deals a bot may open; with unequal allocations the borrowed percentage must be COVERED by what lenders surrender; the count-vs-percentage question for unequal per-deal SIZES is OPEN for a ruling; "keeping it nice and simple."
**Scope:** DESIGN ONLY. No code was changed.

**Tally: 3 FATAL, 8 SERIOUS, 3 MINOR. One attack (No. 1) FAILS — B's headline arithmetic is, itself, correct. The design built on top of it is not.**

---

## Attack 1 — "The worked examples contain arithmetic errors"

**Claim attacked:** the numbers in §5 and §9 generally.

**Counter-evidence:** I recomputed both examples independently, every number.

§5: slices A = 40/10 = 4.00, B = 10/5 = 2.00, C = 10/20 = 0.50. Configured totals 60.00%, 35 allowances. Cover from C: ⌈4.00/0.50⌉ = 8 deals × 0.50 = 4.00 pts exactly, dust 0. Post-exchange: A 11 allowances / 44.00%, C 12 / 6.00%, sum 44 + 10 + 6 = 60.00 ✓, total allowances 35 → 28 ✓. The alternative cover through B (2 × 2.00 = 4.00, group total 34) also checks. Step 2 reversal restores (10, 5, 20) and 60.00 exactly ✓.

§9: baseline capacity 10×$2 + 10×$5 = $70, shares 20/70 = 28.57% and 50/70 = 71.43% ✓. Reading (i): 22/67 = 32.84%, 45/67 = 67.16%, capacity $67 (−$3) ✓. Reading (ii-b): X 15 deals/$30, Y 8 deals/$40, total $70, shares 42.86%/57.14% ✓. Reading (ii-a): $5 surrendered − $2 gained = $3 dust ✓. §6 dust example: ⌈3.00/2.00⌉ = 2 deals, 4.00 surrendered, 1.00 dust, lender tick 20 − 4 + 1 = 17.00 ✓.

The arithmetic, as far as it goes, is right. Everything below attacks what the arithmetic *means*, what it *omits*, and where B's own numbers contradict B's own claims elsewhere in the same memo.

**Severity:** MINOR (no defect found)
**Verdict:** attack **FAILS**.

---

## Attack 2 — The headline borrow destroys 7 net deal slots to grant 1, and repeated borrowing collapses group capacity monotonically

**Claim attacked (§5, §4):**

> "covering A through C destroyed 7 net slots… That is the honest price of the steer's rule"
> "Total deal count is NOT invariant. Σ A_i changes by 1 − Σ k_L per event"

**Counter-evidence:** B states the −7 and moves on. It never runs its own rule forward. I did, using B's exact §5 group (A slice 4.00, B slice 2.00, C slice 0.50; opens A 10, B 3, C 12):

- **Round 1 (B's Step 1):** A borrows via C: A 10→11, C 20→12. Group total **35 → 28**.
- **Round 2:** A fills deal 11, wants a 12th. C's lendable is now 12 − 12 = 0. Most-available lender is B (lendable 2). B surrenders ⌈4.00/2.00⌉ = 2 deals: B 5→3, A 11→12. Group total **28 → 26**.
- **Round 3:** A wants a 13th. B lendable 3 − 3 = 0, C lendable 0. Exchange stops — not because percentage ran out (the group still has 40 unallocated points and B/C still hold 20 combined points of eff%), but because the slot pool was consumed at 8× and 2× rates.

Net result: **A gained 2 deals; the group lost 9 slots of capacity.** The destruction is linear and one-directional per borrow: every A-borrow through a 0.50-slice lender costs −7 net slots, through a 2.00-slice lender −1. With a more extreme (and entirely legal) configuration — borrower slice 4.00, lender slice 0.05 (p=10, m=200) — a single borrow costs ⌈4.00/0.05⌉ = 80 lender slots, −79 net. Nothing in B's rule bounds the ratio, slows it, or even warns past one worked example.

This collides with Louis's intent three ways:

1. **"Like carbon credits"** — a credit exchange transfers a credit; it does not burn 7 credits to move 1. B's mechanism is not an exchange of slots, it is a conversion with a confiscatory, configuration-dependent exchange rate.
2. **"Repeat until no more deals to exchange"** — under B, the exchange itself shrinks the pool it draws from, so "no more exchanges possible" is reached *because of the exchange's own destruction*, not because demand or supply was genuinely exhausted. Round 3 above is the proof.
3. **"Keeping it nice and simple"** — a mechanism whose first worked example needs a paragraph apologising for destroying 20% of the group's deal capacity (7 of 35) to serve one signal is neither.

B's only defence is "percentage is the scarce resource." But nothing in Louis's steers says percentage is scarce in this group at all: §5's group sits at 60 of 100 `max_total_pct`, with 40 points unallocated. B conserves the thing that is not scarce by destroying the thing (deal slots) that is the entire subject of the design.

**Severity:** FATAL
**Verdict:** attack **STANDS**.

---

## Attack 3 — The dust ledger double-counts: dust spent by a later lend cannot also be "unwound exactly" at give-back

**Claims attacked (§5 Step 2, §6, §7):**

> "A returns the borrowed deal by reversing its original ledger entry exactly: same lender, same counts, same points."
> "Dust at give-back: reversal of the original entry unwinds that entry's dust exactly. Dust can only outlive its entry if the entry was partially consumed by later lends…"

**Counterexample** (all numbers in B's own §6 units — lender L slice s_L = 2.00):

1. **Entry 1:** a borrower with slice 3.00 borrows. L surrenders ⌈3/2⌉ = 2 deals = 4.00 pts; borrower credited 3.00; **dust_L = 1.00**.
2. **Entry 2:** another borrow, need 3.00. Per B's consumption rule, L's dust is spent first: deals surrendered = ⌈(3.00 − 1.00)/2.00⌉ = 1 deal = 2.00 pts, plus the 1.00 dust = 3.00 cover. New dust = 0. State: L has surrendered **3 deals**, borrowers credited **6.00 pts**, dust 0. Consistent so far: eff_L = p_L − 6.00.
3. **Give-back of Entry 1** (a borrower deal closes). B's rule: reverse Entry 1 *exactly* — L receives **2 deals back** and its 4.00 pts back, and Entry 1's dust (1.00) is "unwound exactly."

But that 1.00 of dust no longer exists — it was spent covering Entry 2. Reversing Entry 1 exactly therefore forces one of three outcomes, and B specifies none of them:

- L's dust balance goes to **−1.00** (a negative claim B's own bound `0 ≤ dust_L < s_L` forbids);
- L is credited the full 4.00 pts for 2 deals while Entry 2's cover silently drops to 2.00 pts against a 3.00 borrow — **the borrow is now under-covered**, violating the steer's coverage rule retroactively; or
- Entry 2 is also re-priced/reversed — contradicting "reversing its original ledger entry exactly" and the one-entry-per-cycle LIFO rule.

The end state under the first reading exposes the corruption directly: L ends with 1 deal surrendered (Entry 2's) but 3.00 pts deducted (6.00 − 4.00 + 1.00 dust unwind), i.e. eff_L ≠ A_L × s_L and the ledger no longer reconciles deals to points in either direction. B noticed the seam ("dust can only outlive its entry if…") and waved at it; the seam is in fact a hole: **any lender that lends twice before a give-back — the normal case for the "most available" lender the selection rule keeps picking — can strand or double-count dust.** Partial give-backs make it worse, not better: reversing the *newest* entry first (LIFO, §7) is precisely the order that maximises the chance the reversed entry's dust was already consumed by an older still-open entry's successor lends.

**Severity:** FATAL
**Verdict:** attack **STANDS**.

---

## Attack 4 — B's allowance arithmetic connects to nothing enforceable, and its "display only" effective % contradicts the tracer's one genuine downstream consumer

**Claims attacked (§1 table, §3):**

> "`eff_i` | Effective percent (§3) | derived by the exchange, **display only**"

**Counter-evidence:** B designs allowances `A_i` and percentages `eff_i` in a vacuum. It never mentions a single enforcement site. The tracer and Member A establish, with file:line evidence, what B omits:

1. **Every deal-count cap clamps to the configured max** (tracer B1, consumers #11–#14): `soft_ceiling_max(...)` returns `min(affordability, user_max)` (`soft_ceiling_config.py:68-73`), the buy decision admits on that clamped number, and the batch, sequential, and bull-flag paths check the effective or raw config max. Under B's design as written, A is granted allowance 11 and deal #11 is **refused on every path** — B never says which function's `user_max` argument `A_i` replaces, at which of the four sites, or in the Rust mirror. An exchange arithmetic with no specified choke point is a display fiction, exactly the failure the tracer was commissioned to find.
2. **The overweight gate (tracer B2) MUST consume eff_i.** The gate compares deployed share against live `budget_percentage` + tolerance. Under the exchange nothing writes that field, so a borrower running its legitimate borrowed deal is marked overweight and restricted to open-position pairs — the exchange's benefit is clawed back by a gate B never mentions. The tracer's minimal remedy is explicit: the gate's allowance becomes configured % + the % value of net borrowed slots, i.e. **eff_i is a load-bearing math input to a gate, not "display only."** B's §1 table asserts the opposite. One of the two memos is wrong, and B doesn't even acknowledge the question exists.
3. **The sizing-divisor trap (tracer T2) is unaddressed.** B's §0 asserts per-position budget is `reserved_balance / max_concurrent_deals`. In split mode the code divides by the *effective* max (`batch_analyzer.py:86` uses the soft-ceiling-derived `max_concurrent_deals`; `_shared.py` divides by `effective_max_deals` when `split_budget_across_pairs` is on). If implementers wire `A_i` into that effective max to fix B1 — the obvious implementation — every borrow **shrinks the borrower's per-deal size**, violating Invariant 2 ("the exchange contributes NOTHING to sizing") through the back door. B's memo, which quotes that invariant verbatim and at length, never separates the counting max from the sizing divisor. That separation is, in the tracer's words, "the single most important implementation distinction in the redesign," and B is silent on it.

**Severity:** FATAL
**Verdict:** attack **STANDS**.

---

## Attack 5 — B's "equivalent" identity eff_i = A_i × s_i is false under B's own dust rule

**Claim attacked (§3):**

> "Equivalently, when slices are constant, `eff_i = A_i × s_i`"

**Counter-evidence:** Use B's own §6 example. Lender: p_L = 20, s_L = 2.00, so m_L = 10. It surrenders k = 2 deals: A_L = 8. Then A_L × s_L = 8 × 2.00 = **16.00**. But §6 computes eff_L = 20 − 4 + 1 (dust) = **17.00**. 16 ≠ 17, with slices perfectly constant. The identity holds only when dust = 0, a condition B does not state — and dust ≠ 0 is the *generic* case (§6 exists precisely because s_B/s_L "usually is not" an integer). The same failure kills §3's legibility rule:

> "A user must be able to recompute every effective percent on screen from three visible numbers: configured %, net deals, and the bot's own slice. No other formula is permitted for the tick."

With dust, recompute requires a fourth number (the dust balance) that is not among the three, is not a function of them, and depends on the lender's entire lend history. B's §6 tick quietly adds it ("+ 1.00 dust credit") in direct violation of §3's "no other formula." The memo's central display promise — Louis's derived, legible tick — is unkeepable as specified whenever dust exists.

**Severity:** SERIOUS
**Verdict:** attack **STANDS**.

---

## Attack 6 — Dust is not bounded as claimed: lender exit breaks conservation, and a config edit can make one dust balance worth many deals

**Claims attacked (§6, §7):**

> "`Σ eff_i` is unchanged (conservation, by construction)" / "Percentage is conserved… at every step."
> "any orphan dust left when a lender exits the group is written off… Its maximum size is under one slice of one bot — it can never accumulate into a deal."
> "Dust balances carry over, still bounded by the new slice for future events."

**Counter-evidence, two independent paths:**

1. **Write-off breaks the headline invariant.** A lender's eff includes its dust credit (eff_L = p_L − k·s_L + dust). Writing the dust off on exit reduces Σ eff by exactly the dust amount with no offsetting entry anywhere. So §4's "Σ eff_i is unchanged at every step" and §7's "the exchange can never push the group over max_total_pct — conservation gives this for free" are both false on the exit path B itself specifies. Conservation "by construction" apparently has an exception handler.
2. **The bound is per-event, not per-bot, and config edits void it.** The bound proven is `0 ≤ dust < s_L` *per event*. After a config edit, §7 says balances "carry over, still bounded by the new slice" — that is arithmetically impossible to assert: dust of 1.00 pt earned under s_L = 2.00 does not shrink when the user edits the bot to s_L = 0.10 (e.g. p = 10, m = 100). The carried dust is now worth **10 of the bot's new slices** — it *has* "accumulated into a deal," ten times over, contradicting §6's closing promise. B asserts the bound is maintained; no mechanism (cap, write-down, forced consumption) is specified that would maintain it.

**Severity:** SERIOUS
**Verdict:** attack **STANDS**.

---

## Attack 7 — The dust-consumption formula is undefined for need ≤ dust, and yields zero/negative surrenders

**Claim attacked (§6):**

> "the next time that lender lends, its dust is spent first: deals surrendered = ⌈(need − dust_L) / s_L⌉, and new dust is recomputed from that event."

**Counter-evidence:** Take dust_L = 1.00, s_L = 2.00, and a later borrow whose need is 0.50 (a small-slice borrower). The formula gives ⌈(0.50 − 1.00)/2.00⌉ = ⌈−0.25⌉ = **0 deals**. At need = dust exactly it also gives 0. B never defines this branch: Is the borrow covered by dust alone (borrower credited 0.50, lender surrenders nothing, new dust = 0.50)? Or does "new dust recomputed from that event" mean dust_new = k·s_L − need = 0 − 0.50 = **−0.50**? Both readings are compatible with the text; they give different ledgers. A formula whose sign flips in a reachable case is not a rule, and "exact rational arithmetic internally" does not rescue an unspecified branch. Combined with Attack 3, the dust ledger has *two* independent paths to negative or stranded balances.

**Severity:** SERIOUS
**Verdict:** attack **STANDS**.

---

## Attack 8 — Multi-lender cover is underspecified: "ceil per lender" vs remainder is never resolved, and dust attribution across lenders is undefined

**Claims attacked (§4, §7, §11):**

> "Draw from the first lender until the cover is met or that lender is exhausted, then the next."
> "lenders surrender integer deals totalling ≥ s_B pts, **ceil per lender**" (§11 summary)

**Counter-evidence:** Worked case: borrower need s_B = 4.00. First lender (slice 0.50) has only 3 lendable slots = 1.50 pts, then is exhausted. Remainder need = 2.50. Second lender has slice 2.00. Two readings, both consistent with B's text:

- **Ceil on the remainder:** second lender surrenders ⌈2.50/2.00⌉ = 2 deals = 4.00 pts; dust = (1.50 + 4.00) − 4.00 = 1.50, attributed to… whom? The first lender (whose cover was exact, no over-cover) or the second?
- **Ceil per lender on the full need (§11's literal wording):** second lender surrenders ⌈4.00/2.00⌉ = 2 deals — same count here by luck; change the second slice to 3.00 and the readings diverge (⌈2.50/3⌉ = 1 deal vs ⌈4.00/3⌉ = 2 deals, a full extra slot destroyed).

B also never says whether dust from a multi-lender event is one pooled credit or per-lender credits (its ledger records "percentage points moved" per event, singular). Since give-back reverses "same lender, same counts," a pooled dust credit cannot be reversed per-lender at all. The single-lender worked examples hide this; any group where the richest lender can't cover alone — exactly the groups where Attack 2's destruction is worst — hits the ambiguity on the first borrow.

**Severity:** SERIOUS
**Verdict:** attack **STANDS**.

---

## Attack 9 — The slice's claimed code grounding is wrong in two places: the divisor is not the configured max, and p_i conflates two different fields

**Claims attacked (§0, §2):**

> "The quote-currency form is exactly the per-position budget the code already computes (`reserved_balance / max_concurrent_deals`, §0)"
> "`p_i` | Configured percent | user-set slider target" — while §0 derives the configured budget from "`Bot.get_reserved_balance()`," i.e. `aggregate × budget_pct / 100`.

**Counter-evidence:**

1. **The divisor.** In the batch path, `min_per_position = reserved_balance / max(max_concurrent_deals, 1)` where `max_concurrent_deals` is the **soft-ceiling effective max** when the soft ceiling is enabled, not the configured `m_i` (`batch_analyzer.py:71-90`, confirmed in-tree). In the sequential/split path, the divisor is `effective_max_deals` if provided, else raw config, and *only when `split_budget_across_pairs` is on* — otherwise the per-position budget is the **full reserved balance, undivided** (`signal_processor/_shared.py:357-375`; `batch_analyzer.py:366-386` has the same split/full branch). So the code's per-position budget equals B's slice only in one configuration (split on, soft ceiling off). "Exactly" is false; the slice is a *new* quantity B is defining, dressed in the code's clothes.
2. **Which percent?** `get_reserved_balance()` reads `Bot.budget_percentage`. The slider target is a different column, `Bot.bot_rebalancer_target_pct` (Member A §2.1 and addendum). The two diverge in production today precisely because the adaptive pass overwrites `budget_percentage`. B's §0 chain therefore prices slices off the *live* field while B's §1 table defines p_i as the *slider target*. If they differ — the normal state of any group that has ever run adaptive — B's slice in $ (G × p_i/100 / m_i) does not equal the bot's actual per-position budget, and the "auditable, recompute it yourself" tick (§3) will not reconcile with any number the sizing code ever produced. B never acknowledges the two fields exist.

**Severity:** SERIOUS
**Verdict:** attack **STANDS**.

---

## Attack 10 — B's state model is incompatible with Member C's ledger design; the committee's two halves do not describe the same loan

**Claims attacked:** B §3/§5 (ledger of multi-lender *events*; one borrow event = 1 borrower deal covered by k_L lender deals) vs C §1.4(b–c).

**Counter-evidence:**

1. **Conservation invariant contradiction.** C's ledger invariants require the pass to assert "**per group, sum(net_slots) == 0**" before commit. B's headline example ends at net slots = +1 (A) − 8 (C) = **−7 ≠ 0**. Under C's invariant, B's Step 1 is an assertion failure that must not commit. Under B, C's invariant forbids every unequal-slice exchange. These are not two views of one design; they are mutually exclusive designs sharing a folder.
2. **Unit mismatch.** C: "One row per borrowed slot… a 2-slot move is two rows," each row carrying one `pct_delta` snapshotted at exchange time. B: one event in which the borrower gains 1 slot and 4.00 pts while the lender loses 8 slots. Expressed in C's rows, that is either 1 borrower row with pct_delta 4.00 and 8 lender rows with pct_delta 0.50 — a pairing C's schema (one lender, one borrower, one pct_delta per row) cannot represent — or 8 rows each carrying 4.00 pts, overstating the moved percentage 8×. Neither B nor C notes the discrepancy.
3. **Derived-% definition mismatch.** C §1.4(b): derived_effective_pct = "configured % adjusted by the open loans' pct_delta sum." B §3: eff from ledger points *net of dust*. With dust outstanding, C's formula (sum of pct_delta over open loans) and B's formula differ by exactly the dust balance — the two UIs would show different effective percentages for the same bot.
4. **Lender tie-breaks differ.** B §7: most lendable, then *larger total lendable percentage*, then lower bot id. C §2.3: most available, then *lowest utilisation*, then lowest bot id. Same group, same pass, different lender chosen — and per Attack 2, the choice of lender is worth 7 slots.

B was written as if C did not exist, and vice versa. The synthesis cannot average them; it must pick one state model and rewrite the other memo's arithmetic or ledger to match.

**Severity:** SERIOUS
**Verdict:** attack **STANDS**.

---

## Attack 11 — On lender selection, B keeps Louis's rule in its normative text, flags its cost, and recommends nothing — a dodge that leaves the most destructive reading in force

**Claims attacked (§7, §9/Open Question 2, §5):**

> "**Lender selection:** most lendable deals first (Louis's rule)…"
> "The most-available-first rule is Louis's stated selection; the committee should note the trade-off explicitly — see Open Question 2."

**Counter-evidence:** First, a point in B's favour that makes the dodge worse: Louis's rule *is* "the bot with the most deals available gives," so B is right not to silently replace it. But note what B's own cover rule did to that rule's meaning. In Louis's telling, the most-available lender gives up **one** deal — selection cost is bounded at 1 slot regardless of who is picked, so "most available" is a harmless, simple heuristic. Under B's §4, selection decides who pays ⌈s_B/s_L⌉ slots: picking C over B in §5 costs the group **6 extra slots** (8 surrendered vs 2) for the identical borrow. B transplanted a rule whose safety depended on 1:1 exchange into a regime where it is the single most destructive decision in the algorithm, kept it as the normative §7 rule, and escalated the problem as an "open question" with an alternative (best-fit cover) it declines to recommend for or against. That is not deference to Louis; Louis ruled on selection *for the 1:1 mechanism he described*. Whether his rule survives the cover mechanism B invented is a new question B should have put to him as a decision with a recommendation — B's own committee charter (§9 does exactly this for Open Question 1) — instead of burying it as OQ2 while §7 ships the destructive reading as settled. As written, an implementer following §7 builds the slot-destroying version, and OQ2's flag changes nothing.

**Severity:** SERIOUS
**Verdict:** attack **STANDS**.

---

## Attack 12 — B re-opens a question Louis settled and overstates how cleanly it left the open one open

**Claims attacked (§8, §9):**

> "This memo does not silently pick one [on the size question]. Everything else in the memo… is recommended as specified regardless of how Open Question 1 lands"

**Counter-evidence:** Partially fair, partially not.

- **Settled, re-opened:** lender selection (Attack 11) was settled by Louis ("borrows from the member with the most deals available"); B lists it as Open Question 2 with a named alternative. B is entitled to flag cost, but labelling a ruled item "open" while keeping it normative is having it both ways.
- **Open, pre-loaded:** on the size question B does escalate properly and its §9 is genuinely even-handed. But the claim that "everything else… is independent of the answer" is false: the entire ledger (§3, §5, §6) is denominated in configured slices, and reading (ii-a) — a live option B itself presents — requires dust in **$ space**, a second dust currency B's §9 admits ("a second dust currency" is listed as a cost of (ii-a)). If Louis rules (ii), §§3–6 are not "independent," they are redone. The memo should say so instead of promising independence it cannot deliver.
- **Settled, quietly narrowed:** Louis said "repeat… until no exchange is possible." B's §7 imposes one deal per borrower per pass, round-robin, and one give-back reversal per evaluation cycle (§5/§7). A borrower that closes all its borrowed deals at once gets its slots back one cycle at a time, holding idle borrowed allowances for multiple 300 s cycles, and a maxed bot with three signals waits three passes. Throttling may be wise (C proposes the same brake), but it is a *deviation* from the stated "until no more deals to exchange," presented in B as plain specification with no flag.

**Severity:** MINOR (escalation defect, not arithmetic)
**Verdict:** attack **PARTIALLY STANDS** — the §9 escalation itself is honest; the independence claim and the silent throttling are not.

---

## Attack 13 — "Conservation" in §4 is listed as a constraint the solver must satisfy; it is actually an identity manufactured by the dust definition, and it conserves a number nobody can spend

**Claim attacked (§4):**

> "find integers k_L ≥ 0… such that… Σ over the group of eff_i is unchanged (conservation, by construction)"

**Counter-evidence:** Given eff_L is *defined* as p_L − k_L·s_L + dust_L with dust_L := k_L·s_L − s_B, the sum is unchanged for **any** k_L whatsoever — including k_L = 1,000. Listing it among the constraints on the search for k_L is vacuous: it constrains nothing, and its presence in the "find k such that" list lends the rule a rigour it does not have. The substantive content is the opposite of what the framing suggests: the lender's tick includes a dust *claim* — percentage the lender cannot deploy (it is not an allowance, §6: "not a deal… never opens anything") — so the conserved Σ eff is a sum of unlike quantities: spendable percentage for the borrower, partly-unspendable claim-tokens for the lender. Conservation of the displayed number is achieved by construction; conservation of deployable budget share is not, and B never separates the two.

**Severity:** MINOR
**Verdict:** attack **PARTIALLY STANDS** — the identity is true; its presentation as a constraint, and the unspendable-dust gloss, are the defects.

---

## Attack 14 — The legible tick cannot survive B's own rounding rule

**Claims attacked (§3, §6):**

> "kept in exact rational arithmetic internally (floats displayed rounded to 2 dp only)"
> "A user must be able to recompute every effective percent on screen from three visible numbers"

**Counter-evidence:** Slices are generically repeating decimals: p = 10, m = 3 gives s = 3.333… The tick can only display 3.33. The user recomputes 10.00 + 1 × 3.33 = 13.33; the true eff is 13.333…, displayed as 13.33 — matching here by luck. Across a group, lender and borrower round in opposite directions and the on-screen Σ eff can read 59.99 or 60.01 against §5's triumphant "60.00 ✓ conserved." B demands exact conservation as the design's headline invariant and a tick the user can verify by hand, then specifies a display precision at which the user *cannot* verify it. Minor in isolation; corrosive because verification-by-eye is the stated purpose of the tick.

**Severity:** MINOR
**Verdict:** attack **STANDS**.

---

## Required changes — the attacks that survive

The following must change before the owner relies on this design. (Attack 1 failed and imposes nothing; Attacks 12–13 stand only in part and are folded in where noted.)

1. **Resolve the slot-destruction problem, don't annotate it (Attack 2, 11).** Put lender selection to Louis as a decision *with a committee recommendation*, in the new context B created: under percentage cover, "most available first" can cost 8 slots where best-fit costs 2. Either the cover rule or the selection rule must change — e.g. best-fit cover (fewest lender deals meeting the percentage, most-available as tie-break) — or Louis must explicitly accept unbounded net-slot destruction (35 → 28 → 26 in B's own group) as the price. Shipping §7 as-is is not an option.
2. **Rebuild the dust ledger so give-back cannot double-count (Attacks 3, 7).** Specify dust as a per-lender balance consumed and restored by *balance arithmetic*, not by per-entry exact reversal; or forbid dust consumption while any entry that generated dust is still open; and define the need ≤ dust branch (zero-deal cover, dust_new = dust − need). Prove, with a two-lends-then-give-back worked example in the memo, that deals and points reconcile after every sequence.
3. **Fix the conservation claims (Attacks 6, 13).** Either conservation holds on lender exit and config edit, or the memo must list those as named exceptions. Re-impose the dust bound after config edits (cap or write-down rule), and stop listing the dust identity as a solver constraint.
4. **Correct or delete the eff_i = A_i × s_i identity and the three-number tick rule (Attacks 5, 14).** State the identity's real precondition (dust = 0), add the dust balance to the tick's visible inputs, and reconcile the 2 dp display rule with the recompute-it-yourself promise (e.g. display slices to enough precision, or show the dust term explicitly in every affected tick).
5. **Wire the arithmetic to enforcement, or admit it's a display (Attack 4).** Specify: the single effective-max resolver that replaces `user_max` at all four admission sites plus the Rust mirror (tracer B1); the overweight gate's use of eff_i (tracer B2) — deleting "display only" from §1; and the counting-max vs sizing-divisor separation (tracer T2) so a borrow can never resize a deal.
6. **Correct the code grounding (Attack 9).** Restate the slice as a new defined quantity (not "exactly" the code's per-position budget), name the split/soft-ceiling conditions under which they coincide, and pick one field as p_i — slider target or `budget_percentage` — with the divergence between them addressed head-on.
7. **Reconcile B with C before synthesis (Attack 10).** One state model must win: C's `sum(net_slots) == 0` invariant and per-slot rows, or B's multi-slot events and non-conserved totals. Align the derived-% formula (dust in or out) and the lender tie-breaks. As written the two memos cannot both be implemented.
8. **Specify multi-lender cover completely (Attack 8).** Ceil applies to the *remaining* need per lender (state it), dust is attributed per lender per event (state it), and a worked two-lender example goes in the memo.
9. **Flag the deviations from Louis's literal steers (Attack 12).** One-per-pass borrowing and one-per-cycle give-back are throttles on "repeat until no exchange is possible" — present them as proposed deviations for approval, and drop the claim that §§3–6 are independent of the Open Question 1 ruling.
