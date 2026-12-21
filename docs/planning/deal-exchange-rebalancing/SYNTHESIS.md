# Deal-Exchange Rebalancing — Committee Synthesis & Recommendation

**Status: DESIGN ONLY. No build is authorized.** Commissioned by Louis
Dec 19, 2026 (voice call) after he found the current percent-first
rebalancer unintuitive. Three member memos (archaeology, algorithm,
data/UI/parity), a downstream-consumer trace, and an adversarial
cross-review round produced this synthesis. Member documents:
`member-a.md` (archaeology, with addendum), `member-b.md` (algorithm),
`member-c.md` (data/UI/parity), `consumer-trace.md`,
`adversarial-on-a.md`, `adversarial-on-b.md`, `adversarial-on-c.md`.
Where the adversarial round killed a member claim, this synthesis says
so and states the surviving form; the member memos are NOT silently
edited.

---

## Rulings (Dec 19, 2026) — read first

Louis ruled on all five open questions the same day; the rulings of
record are in `DECISIONS.md` in this folder. Two went AGAINST this
synthesis's recommendations, and this text is deliberately NOT
edited to hide that:

- **Q4 (demand evidence): decided against the recommendation.** No
  live-demand gate: demand is assumed the moment a bot reaches its
  cap, and the borrow fires then if a lender is available. The
  "with live demand" condition in §1 item 2 is superseded on this
  point — do not re-litigate it.
- **Q3 (legacy `budget_percentage` pollution): decided against the
  audit-and-preserve recommendation, and settled in final form the
  same day.** Louis directed a forced compliance reset. Its final
  form: his own bots are reset to equal shares immediately (a
  separate action he directed on the call, executed outside the
  build, while everything is paper); users keep individual
  percentage control going forward, unequal shares allowed; and any
  percentage change follows the planes-in-flight principle — open
  deals are planes in flight, new deals go by the new hard numbers.

Q1 (best-fit lender selection), Q2 (1:1 counts, shares fall out),
and Q5 (retire lend strength) accepted the committee's
recommendations. Status: design FINAL, all five rulings complete,
no revisit flags open; no build is commissioned until Louis gives
the start signal.

---

## 1. The recommendation in brief

Replace percent-target rebalancing with a **deal-slot exchange**:

1. Each bot in a rebalancing group keeps its user-configured allocation
   % (`p_i`, the rebalancer slider value) and configured max deals
   (`m_i`). Both are **read-only** to the exchange.
2. A bot at its effective allowance **with live demand** (a pair that
   passed evaluation this cycle and was blocked solely by the cap) may
   borrow **one deal slot at a time**, repeating within a pass until no
   exchange is possible.
3. The borrower's extra deal is **covered in percentage**: lenders
   surrender integer deals totalling at least the borrower's per-deal
   slice `s_B = p_B / m_B` points. Lender selection is **best-fit**
   (fewest lender deals that meet the cover; most-available as
   tie-break) — a deliberate amendment of Louis's most-available-first
   wording, escalated as Open Question 1 because the cost difference is
   large (see §5).
4. **Effective % is derived, never targeted and never persisted into
   config:** `eff_i = p_i + points gained − points surrendered (net of
   dust)`. The rebalancing tick displays configured %, net deals
   (+n/−n), and effective %.
5. **Give-back is exact ledger reversal**, one borrowed deal per cycle:
   when a borrower's open deals fall below its allowance, its newest
   loan reverses — same lenders, same counts, same points — trending
   back to configuration with no drift and no re-pricing.
6. Fractional cover residue is held as **dust**: a per-lender points
   balance, spent first when that lender lends again, unwound by
   balance arithmetic on give-back (not by per-entry reversal — the
   adversarial round proved per-entry dust reversal double-counts when
   a lender lends twice before a give-back).
7. Enforcement is a **single effective-max resolver used for counting
   only**, called at every deal-count cap site (§7). Sizing never sees
   the exchange (§2, Invariant 2).
8. All exchanges persist in an **append-only ledger** (one borrow event,
   one or more lender legs, dust movements, reversal links), scoped per
   `account_id`. Derived state is computed from open ledger rows at
   read time — there is no derived-state table and no column on
   `trading.bots` (§8).

## 2. The two invariants (Louis, verbatim in substance)

**Invariant 1 — config is user-owned.** Rebalancing must never change a
bot's configured percent allocation or configured max deals. Effective
percent is a derived value only: for a bot that has given up deals it
reflects those deals not being available to it; for a borrower, the
deals gained. Effective state lives separately from config and is
recomputed each tick.

**Invariant 2 — the exchange contributes NOTHING to sizing.** "A
borrowed deal is indistinguishable in size from an organic one; it
uses the borrower's current base order at open time, whatever the
account-value math has made it. The exchange only ever changes HOW
MANY deals a bot may open." Per-deal size keeps floating with account
value through the existing math, exactly as today (if profit moved a
bot's base order from $2.00 to $2.02, a borrowed deal opens at $2.02).

## 3. What exists today, and the defect (Member A + addendum)

Today's adaptive pass (`backend/app/services/rebalance/`) targets
percentages directly: it moves % pro-rata from all below-capacity bots
to all full bots at once, priced by each bot's own per-deal %. There is
no ranking, no richest-lender-first, no one-deal-at-a-time exchange,
and no loan record. "Lend strength" (Light/Medium/Heavy) only changes
ask/reserve parameters inside that % engine. A borrowed deal is
impossible today: the soft ceiling clamps to the configured max
(`soft_ceiling_config.py:68-73`) and raw paths check the config max
directly (`bot_runner.py:532`), so the current system can only buy a
full bot more per-deal capital — never deal #max+1.

**The defect (Louis asked for this to be called out explicitly):**
the adaptive pass persists its computed percentage into
`Bot.budget_percentage` (`adaptive_budgets.py:377`, plus a write-through
on the rebalancer save path, `bot_rebalancer_router.py:235`). That
column is **also a user-configured field** — edited in the bot form
(`BotFormModal.tsx:475,486`) and written from user input by bot
create/update (`bot_crud_router.py:196,627`). Rebalancing therefore
silently overwrites a user-owned setting, the written value survives
restarts, and it is re-read on the next pass. The group slider field
(`bot_rebalancer_target_pct`) is never written by rebalance code, and
configured max deals in `strategy_config` are read-only to it — the
defect is specific to `budget_percentage`, and it survives in three
forms the fix must each address: pre-enrolment value destruction,
opt-out leftovers, and non-form writers (see `adversarial-on-a.md`
Attack 4 and `member-a.md` addendum; also the rebalancer lock in
`BudgetSection.tsx:43-52`). Two propagation paths make it worse:
cloning copies the polluted % (`bot_link_service.py:186`), and
link/sync overwrites siblings' `strategy_config`.

**Step 0 of any build under this design is stopping those writes** —
before the exchange itself ships — with a regression test proving a
bot's stored config is byte-identical across a rebalance pass (Member
C's requirement, endorsed).

A second pre-existing condition, escalated as Open Question 3:
production bots may already carry adaptive-written `budget_percentage`
values, and the user's original values are **unrecoverable** (no record
exists). The exchange cannot be designed as if that field were pristine.

## 4. The exchange algorithm (Member B, as amended by adversarial review)

**Slice.** Bot *i*'s per-deal slice is `s_i = p_i / m_i` percentage
points per deal, where `p_i` is the group slider target
(`bot_rebalancer_target_pct`) — the design names this one field as the
configured % of record; the divergence between it and
`budget_percentage` is a pre-existing defect (§3), not a design input.
The slice is a *defined accounting quantity*; it coincides with the
code's per-position budget (`reserved / max_concurrent_deals`) only
under the split/soft-ceiling conditions Member B §0 names — it is not
claimed to be "exactly" that code value (adversarial-on-b Attack 9).

**Borrow.** Borrower B must be at its effective allowance **and** have
live demand (§1.2). B gains +1 deal and +`s_B` points of effective %.
Lenders surrender integer deals totalling ≥ `s_B` points, taking the
ceiling **per lender against the remaining need**, with dust (§4,
below) attributed per lender per event. Exchanges repeat within a pass
until no exchange is possible — Louis's literal rule; Member B's
one-per-pass throttle is **not** adopted (adversarial-on-b Attack 12).

**Lender selection — best-fit (amended).** Louis's stated rule was
"the bot with the most deals available gives up a deal." Under
percentage cover, that rule can be the most slot-destructive choice:
in the §5 example it spends 8 of C's slots where a best-fit cover
spends 2 of B's for the same 4.00 points, and run forward on Member
B's own group the totals go 35 → 28 → 26 allowances while A gains 2
deals — the exchange eats the pool it is supposed to redistribute
(adversarial-on-b Attack 2, FATAL). The committee therefore recommends
**best-fit cover** (fewest lender deals meeting the cover;
most-available breaks ties; lendable = allowance − open − pending,
with an explicit cap on stacked unused borrowed slots). This deviates
from Louis's words and is put to him as Open Question 1 with the
numbers in front of him — it is not adopted silently.

**Dust.** When lender L surrenders `k_L` deals worth `k_L·s_L ≥` its
share of the cover, the over-cover `k_L·s_L − share` is L's dust: a
points balance recorded in the ledger. Dust is spent first the next
time L lends (a lend whose need is fully met by dust surrenders **zero**
deals — the branch Member B's draft omitted), and give-back restores
dust by balance arithmetic. Dust is bounded by one lender slice per
open loan; a config edit that would strand dust above the new bound
writes the excess down in the ledger (a recorded event, never a silent
adjustment). The tick shows dust wherever it affects a displayed
effective % (adversarial-on-b Attacks 3, 6, 7, 14).

**Give-back.** One borrowed deal per evaluation cycle (retained
hysteresis, named as a deliberate pacing choice): the borrower's
newest loan reverses exactly — same lender legs, same counts, same
points — so the group returns to configured values exactly, as in §5
Step 2. Slots return via the ledger entries that created them, not to
a common pool, because the points accounting is per-lender.

**Conservation.** Under the cover rule, group effective % is conserved
(Σ eff = Σ configured) at every step. Group deal count is **not**
conserved and cannot be under unequal slices — that is the honest
price of the cover rule, and it is why Open Question 1 exists.

**Eligibility edges** (Member B §7, adopted): a lender never lends
below its open + pending deals; a bot with `m_i = 0` or `p_i = 0` has
no slice and neither borrows nor lends; a group of 2 works unchanged;
all bots maxed → no exchange; config edits mid-flight re-price only
*future* exchanges — open loans keep their struck points and reverse
exactly (dust write-down rule above excepted).

## 5. Worked examples (arithmetic independently recomputed in review)

**Louis's confirming example.** Lender at $2/deal lends to a borrower
at $2/deal: the lender's next deal is still $2 (it opens fewer), the
borrower's extra deal is still $2 (it opens one more). Equal sizes ⇒
1:1 count exchange also conserves percentage exactly. If profit had
already moved the borrower's base order to $2.02, the borrowed deal
opens at $2.02 (Invariant 2).

**Unequal allocation (Member B §5; recomputed clean).** Group budget
$10,000. A: 40%, max 10 → slice 4.00 pts ($400/deal). B: 10%, max 5 →
2.00 pts ($200). C: 10%, max 20 → 0.50 pts ($50). Configured total
60.00 pts, 35 allowances. A is 10/10 with a live signal; B is 3/5,
C is 12/20.

- *Louis's most-available selection:* C lends ⌈4.00/0.50⌉ = 8 deals.
  A: allowance 11, eff 44.00. C: allowance 12, eff 6.00. B unchanged.
  Σ eff = 60.00 ✓. Allowances 35 → **28**.
- *Committee's best-fit selection:* B lends ⌈4.00/2.00⌉ = 2 deals.
  A: allowance 11, eff 44.00. B: allowance 3, eff 6.00. C unchanged.
  Σ eff = 60.00 ✓. Allowances 35 → **34**.
- *Give-back (either variant):* one of A's deals closes → the loan
  reverses exactly; the group returns to 40/10/10 and full allowances.

**Unequal per-deal size (Member B §9).** X ($2/deal) and Y ($5/deal),
10 allowances each, group capacity $70. X maxed, wants an 11th deal.
1:1 counts: X 11 ($22), Y 9 ($45), capacity $67 — shares fall out,
$-conserved nowhere. Conserving $ requires 0.4 of a Y deal — impossible
except via dust-in-$ (same endpoint counts, conservation only in a
ledger) or 5-for-2 block trades (X jumps five deals at once,
contradicting borrow-one-at-a-time). Escalated as Open Question 2;
committee recommends 1:1 counts in the size dimension (§10).

## 6. Sizing: verified untouched (consumer trace, as corrected)

The trace verified from code that per-deal sizing is anchored on
account value: the aggregate is `calculate_market_budget` × configured
`Bot.budget_percentage` via `get_reserved_balance`
(`trading.py:315-319`), and **no sizing consumer needs an effective
figure**. The exchange therefore changes no sizing input, no sizing
formula, and no sizing divisor — ever. Two traps are named so a future
implementer cannot fall into them: **T1** — never re-point the sizing
source-of-truth at an effective-% field; **T2** — never let borrowed
slots enter the SPLIT-mode per-position divisor, or deal sizes shrink
through the back door.

Member C's draft proposed an `effective_budget_pct` helper consumed at
sizing time (§1.4(d) of that memo). **The adversarial round killed it
from two directions (FATAL in both adversarial-on-a and
adversarial-on-c): it violates Invariant 2 and is exactly trap T1. It
is withdrawn.** Derived figures have exactly two engine consumers —
the counting resolver and the overweight-gate allowance (§7) — plus
display.

One honesty correction to the trace's headline: "no sizing consumer
breaks" is true of the *design*, but production sizing today runs on a
field the legacy pass has already overwritten (§3). The design does
not fix that by itself; see Open Question 3.

## 7. Enforcement wiring (tracer breakages B1/B2, as corrected)

Only two things genuinely break if the engine never sees the exchange,
and both are counting/gating, not sizing:

**B1 — every deal-count cap clamps to the configured max.** The caps
sit at more sites than any single memo first listed: the soft-ceiling
config clamp (`soft_ceiling_config.py:68-73`), `buy_decision.py:296-301`,
`batch_analyzer.py:130-155`, `bot_runner.py:532-548`,
`bull_flag_processor.py:309-311`, **and the shadow evaluator
(`shadow_evaluator.py:206-207`)**, which the tracer initially
misclassified as unaffected — plus the soft-ceiling-off early return,
the dynamic-cap clamp, the rebalancer-gated hysteresis anchor, the
monitor preflight, bot stats, and speculative-bucket accounting
(adversarial-on-c Attack 2's exhaustive list is the checklist of
record). Member C's "one choke point" framing does **not** survive:
the remedy is **one effective-max resolver** — `configured max + net
borrowed slots`, computed from the ledger — **called at every site on
that list**, each site explicitly classified counting-only. Paper-bot
enforcement must be traced to the same standard before this is costed
(adversarial-on-a Attack 12).

**B2 — the overweight gate would punish legitimate borrows.** The gate
compares deployed share against the configured budget % + tolerance
(`scannable_pairs.py:407-457`, `rebalancer_gates.py:163-174`; the
bull-flag variant compares against target — a pre-existing divergence
to fix in the same pass). A borrower holding a borrowed slot is
deployed above its configured % by construction. Remedy, on one basis
at both sites: **gate allowance = configured % + net borrowed slots ×
the borrower's configured slice (Member B §2)**, and any position
opened under a currently-borrowed slot is exempt from the overweight
determination while that slot remains borrowed (the deal-counted
backstop for the case where floating sizes push deployed share past
what the configured slice predicts — adversarial-on-a Attack 10). The
gate's *measurement* of deployed share is not touched.

## 8. State model (B's event model wins; C's tables reconciled)

- **Ledger (new, append-only, account-scoped):** one row per borrow
  event; one or more lender legs per event (`k_L` slots, per-leg
  points, dust created); dust consumption/write-down as its own entry
  types; give-backs as reversal entries linked to the original event.
  Member C's `sum(net_slots) == 0` invariant and one-loan-per-pair cap
  are **deleted** — slot totals are not conserved under the cover rule
  (adversarial-on-c Attacks 3/13, adversarial-on-b Attack 10).
- **No derived-state table.** Per-bot net slots / effective max /
  effective % are computed from open ledger rows at pass time and at
  each resolver/gate read, by one derivation in one place
  (adversarial-on-c Attack 7). Nothing derived is ever written to
  `trading.bots` or to config (Invariant 1); disabling a group needs
  no config restoration because config was never touched.
- **Lifecycle (adversarial-on-c Attack 8):** FK policies declared for
  the ledger; bot deletion is blocked (or loans force-closed) in
  **both** stacks — bot DELETE is Rust-served; group disable/delete
  settles or freezes outstanding loans explicitly; account purge,
  clone, and link/sync **exclude** exchange state (clone/sync must
  never propagate loans or derived values — the same paths that today
  propagate the polluted %); settlement on lifecycle events is
  executed by the event handler, not deferred to the next pass.
- **Parity (adversarial-on-c Attack 9):** the ledger is the single
  stored source; derived values are computed per-stack from identical
  rows under parity tests (never stored in one stack and read by the
  other). GET `/api/bots/rebalancer` is Rust-served and PUT is
  Python-pinned, so response fields land in both together; the
  resolver's Rust mirror (`soft_ceiling` / `buy_preflight` /
  `buy_budget` / `entry` inputs) is specified before build. Rollout:
  `deal_exchange_enabled` defaults off per group; an old binary
  ignores the flag and the ledger, so a mixed-version window degrades
  to today's behavior, never to a half-exchange.
- **Prerequisites inherited from the Dec 19 code-quality review:** the
  exchange never prices eligibility off the reserved-balance fallback
  (review item C2) and never consumes the degraded-budget cache
  (review item C1) for an exchange decision; both stay on the review's
  own fix order and are named here so the build cannot quietly lean
  on them.

## 9. The tick (UI)

Slot-first, per Member C §4 as amended: configured % and configured
max shown read-only (they are the user's); open/allowed deals
(e.g. `11/11` where the second number is the effective allowance);
**+n/−n slot chips**; effective % shown **with its derivation**
(configured slice and net deals visible, dust shown wherever it
affects the number — a user must be able to recompute every displayed
figure from displayed inputs); lender/borrower relationship lines
("lent 2 slots to A"); a group audit panel backed by the paginated
ledger. `null` renders as "not computable", never as a default number.
Committee-settled display questions (demoted from owner calls,
adversarial-on-a Attack 13): the tick **leads with the slot-derived
effective %**; grid and bull-flag bots **do not participate** in
borrowing/lending in v1 (their caps still get the §7 resolver, on
configured values); dynamic-max **enforcement is retired** (its
tighten/loosen hysteresis survives only as the give-back pacing idea),
its status display stays.

## 10. Open questions for Louis (committee recommendation attached to each)

1. **Cover rule and lender selection.** Percentage cover with
   **best-fit** selection (committee recommendation — §5: the same
   borrow costs 2 slots instead of 8, allowances 34 instead of 28),
   *or* your stated most-available-first under percentage cover
   (accepting 35 → 28 → 26-style pool shrinkage), *or* pure 1:1 count
   exchange everywhere (simplest, matches every concrete example you
   gave, but effective % is then created/destroyed in slice terms —
   in §5, A would gain 4.00 pts for C's surrendered 0.50).
2. **Unequal per-deal sizes.** 1:1 counts with shares falling out
   (committee recommendation, Member B §9: sizes float, so
   $-conservation chases drift and buys ledger-only precision), or
   $-conservation via dust/blocks despite that?
3. **Legacy `budget_percentage` pollution.** Some production bots'
   stored % may already be the old rebalancer's output; originals are
   unrecoverable. Committee recommendation: a read-only audit first
   (which bots diverge from their slider target, by how much), values
   left operative unless you direct otherwise — nobody guesses a
   user's setting back into existence. Reset-to-target per bot is
   available as your call after the audit.
4. **Demand evidence and pacing.** Committee recommendation: a borrow
   requires a pair that passed evaluation in the current cycle and was
   blocked solely by the cap (no pre-borrowing on speculation);
   exchanges repeat within a pass until none is possible (your literal
   rule); give-backs stay one per cycle. Confirm, or name a different
   demand signal.
5. **Lend strength (Light/Medium/Heavy).** Its parameters belong to
   the % engine being replaced and have no meaning in slot exchange.
   Committee recommendation: retire the setting with the old engine
   rather than leave a dead control in the UI. Confirm retirement, or
   say what behavior you want it to govern instead.

## 11. If a build is authorized (shape only — not authorized here)

0. Stop the `budget_percentage` writes (§3) + byte-identical-config
   regression test; run the Open Question 3 audit.
1. Ledger + derivation + resolver at the §7 site list (Python first,
   Rust mirror under parity tests), flag off.
2. Exchange pass on the existing group tick with §4 rules; overweight
   gate remedy at both sites.
3. Tick UI (§9) + audit panel; flag on per group, starting with a
   paper account.

---
*Committee record: member-a.md, member-b.md, member-c.md,
consumer-trace.md, adversarial-on-a.md, adversarial-on-b.md,
adversarial-on-c.md in this directory. Findings are stated as
verified only where a memo cites file:line evidence; items any memo
marked UNVERIFIED remain open and are not relied on above.*
