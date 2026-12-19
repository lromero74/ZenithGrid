# Deal-Exchange Rebalancing — Member B Memo: The Exchange Algorithm

**Author:** Member B, design committee (exchange-algorithm design)
**Date:** 2026-12-19
**Status:** DESIGN ONLY. No code, no commits, no production contact.
**Repo state read:** `origin/main @ 725dd39e8`, worktree `~/workspace/zg-deal-exchange`.

---

## 0. Code facts this design is grounded in

Read directly from the tree above; these are the quantities the exchange
arithmetic has to plug into.

- **A rebalancer group** is `BotRebalancerGroup` (`backend/app/models/trading.py`):
  one row per `(account_id, base_currency)`, where `base_currency` in fact holds
  the group's **quote currency** (USD, USDC, BTC, …). It carries
  `max_total_pct` (default 100.0) — the cap on the group's summed percentage.
- **Configured percent** lives on the bot as `Bot.bot_rebalancer_target_pct`
  (the slider target). **Configured max deals** lives in
  `strategy_config["max_concurrent_deals"]` (legacy fallback
  `max_concurrent_positions`, default 1), read by
  `get_configured_max_concurrent_deals()` in
  `backend/app/trading_engine/soft_ceiling_config.py`.
- **A bot's configured budget** is `aggregate × budget_pct / 100`
  (`Bot.get_reserved_balance()`), where `aggregate` is the account's market
  budget for the quote currency (`exchange.calculate_market_budget(...)`).
- **Per-position budget today** is `reserved_balance / max_concurrent_deals`
  (`min_per_position` in `backend/app/monitor/batch_analyzer.py`). Base order
  size is then derived from that per-position budget by
  `calculate_base_order_size()` in
  `backend/app/strategies/safety_order_calculator.py`: either a flat
  `base_order_percentage` of it, or — with auto-calculation — the per-position
  budget divided by `get_total_multiplier(config)`, the full-cycle multiplier
  (base order + all safety orders, geometric under volume scaling). So one
  deal's full-cycle size is anchored to total account value through exactly
  this chain, and it floats as account value floats.
- **The current adaptive pass** (`backend/app/services/rebalance/adaptive_budgets.py`)
  is the thing being redesigned: it moves *percentage points* pro-rata from
  idle bots to full bots, prices a deal as
  `largest_quote_minimum × get_total_multiplier(config)` (`required_per_deal_pct`),
  and **persists the result into the live `Bot.budget_percentage`**. The deal
  exchange replaces that mechanism: it moves *deal-count allowances*, derives
  effective percentage, and writes nothing back into configuration (see §1).

---

## 1. Definitions, and the two invariants that bound everything

For each bot `i` in a group, with group budget `G` (quote currency; the
deployable aggregate for the group's quote currency):

| Symbol | Meaning | Source |
|---|---|---|
| `p_i` | **Configured percent** (% of `G`) | user-set slider target |
| `m_i` | **Configured max deals** (count) | user-set `max_concurrent_deals` |
| `A_i` | **Effective allowance**: deals bot `i` may currently have open | derived by the exchange |
| `o_i` | **Open deals**: deals bot `i` actually has open right now | live state |
| `n_i` | **Net borrowed count**: `A_i − m_i` (positive = net borrower, negative = net lender) | exchange ledger |
| `s_i` | **Per-deal slice** (§2) | derived from `p_i`, `m_i` |
| `d_i(t)` | Bot `i`'s **current per-deal size** in quote currency at time `t` (full-cycle: base + safety orders, per §0) | existing sizing math |
| `eff_i` | **Effective percent** (§3) | derived by the exchange, display only |

**Invariant 1 — configuration is read-only to the exchange (Louis, Dec 19).**
A bot's configured percent and configured max-deals are user-owned and
read-only inputs to the exchange; the effective percent is derived from deal
counts gained/given and is never written back into config. The exchange reads
`p_i` and `m_i`; it never writes them, and it never writes any field the user
would later read as their configuration. (This is a deliberate break from the
current adaptive pass, which persists into `Bot.budget_percentage`.)

**Invariant 2 — sizing is out of the exchange's reach (Louis, Dec 19, verbatim):**

> "the exchange contributes NOTHING to sizing. A borrowed deal is
> indistinguishable in size from an organic one; it uses the borrower's
> current base order at open time, whatever the account-value math has made
> it. The exchange only ever changes HOW MANY deals a bot may open."

Consequences, stated once and applied everywhere below:

- Base order and DCA/safety sizing stay anchored to total account value
  exactly as today (§0). Borrowing a slot does **not** resize any of the
  borrower's deals; lending a slot does **not** resize any of the lender's
  deals. The lender simply opens *fewer* deals at its unchanged size; the
  borrower simply opens *one more* deal at its unchanged size.
- `d_i(t)` is a floating, account-value-derived quantity. The exchange may
  *read* it for accounting at the moment of an event; it never sets it, and
  no exchange formula feeds back into it. "Per-deal size is constant" in
  Louis's examples means constant **with respect to the exchange**, not
  constant over time: if profit has already moved a bot's base order from
  $2.00 to $2.02 with no deal-shifting involved, a borrowed extra deal opens
  at $2.02 — the bot's current, natural base order — and that is correct.

---

## 2. The per-deal slice

**Definition (configured slice, the exchange's unit of account).**

```
s_i  =  p_i / m_i                      [percentage points per deal]
     =  (G × p_i / 100) / m_i          [quote currency per deal]
```

The quote-currency form is exactly the per-position budget the code already
computes (`reserved_balance / max_concurrent_deals`, §0), expressed as a
percent of `G`. The slice is a **configured** quantity: it changes only when
the user changes `p_i` or `m_i`. That stability is what makes the exchange
auditable — an exchange rate set by the user's own configuration, not by a
market price that drifts between borrow and give-back.

**Current-size form (for the display tick, §3).** At any moment, bot `i`'s
current per-deal size as a percent of the group budget is
`σ_i(t) = 100 × d_i(t) / G(t)`. When sizing tracks configuration,
`σ_i(t) = s_i` and the two forms agree. When account-value drift moves
`d_i(t)` away from its configured value, the exchange ledger (§3, §5) still
settles in configured slices `s_i`; `σ_i(t)` is reported, never settled in.
Why is in §8 — it is part of the open question.

**Degenerate slices.** If `m_i = 0`, `s_i` is undefined (division by zero):
the bot sits out the exchange entirely (§7). If `p_i = 0`, `s_i = 0`: the
bot also sits out — a zero-percent bot has nothing to lend and a borrowed
deal for it would be worth zero percent, which the steer’s coverage rule
cannot price. Both match the current code's posture (the adaptive pass
requires `target_pct > 0` and `effective_max ≥ 1` to participate).

---

## 3. Effective percentage — derived, never targeted

The exchange keeps, per group, a **ledger** of exchange events. Each event
records: borrower, lender(s), deals gained by the borrower (always exactly
the deals the borrower asked for, one per event in the base rule), deals
surrendered per lender, and the percentage points moved. Two derived values
fall out of the ledger and nothing else:

```
A_i    =  m_i + (deals gained) − (deals surrendered)          [integer]
eff_i  =  p_i + (percentage points gained) − (percentage points surrendered, net of dust, §5)
```

**The UI tick must show its work.** The effective-percentage tick is
rendered from the ledger line, e.g.:

```
44.00%  (configured 40.00%  + 1 deal × 4.00%/deal)
 6.00%  (configured 10.00%  − 8 deals × 0.50%/deal)
```

A user must be able to recompute every effective percent on screen from
three visible numbers: configured %, net deals, and the bot's own slice.
No other formula is permitted for the tick.

Equivalently, when slices are constant, `eff_i = A_i × s_i` — allowance
times own slice — which is the form Louis specified: effective percentage
comes purely from the extra (or missing) count at the bot's own per-deal
value. The ledger form is primary because it stays exact when a bot's
configuration changes mid-flight (§7).

---

## 4. The exchange-rate rule

**Rule (percentage conservation in configured-slice space).** When borrower
`B` takes on one extra deal, it takes on `s_B` percentage points. That
percentage must be **covered** by percentage surrendered by lenders. A
lender `L` surrendering `k_L` deals surrenders `k_L × s_L` points. The
exchange for one borrowed deal is:

```
find integers k_L ≥ 0, one per lender, such that
    Σ_L  k_L × s_L   ≥   s_B
    A_L − k_L  ≥  o_L        for every lender   (never strand an open deal, §6)
    Σ over the group of eff_i  is unchanged     (conservation, by construction)
```

The borrower's allowance rises by exactly 1 (`A_B → A_B + 1`); each lender's
allowance falls by `k_L`. The borrower is credited exactly `s_B` points —
never the (possibly larger) surrendered total; any over-cover is dust and
belongs to the lender (§5). One borrow event = one extra deal for the
borrower, however many lender deals cover it. The borrower may borrow again
in a later pass while it remains eligible (§6); each deal is its own event
with its own ledger entry.

**The equal case falls out exactly.** If every bot has the same configured
percent and the same configured max, every slice is equal (`s_L = s_B`), so
`k_L = 1` covers exactly, dust is zero, and the exchange is precisely
Louis's 1:1 count exchange. Count exchange is not a rival rule; it is this
rule evaluated at equal slices (see §8 for the one place a genuine question
remains).

**What is conserved, and what is not.** Percentage is conserved:
`Σ eff_i = Σ p_i ≤ max_total_pct` at every step. **Total deal count is NOT
invariant.** `Σ A_i` changes by `1 − Σ k_L` per event: it holds at equal
slices, and shrinks when a large-slice borrower is covered by small-slice
lenders. That is the honest price of the steer's rule — the group's scarce
resource is percentage (budget share), and deal slots are denominated in
it. Any UI or invariant test that assumes a constant group deal total is
wrong under this design and must not be carried over.

---

## 5. Worked example — unequal ALLOCATION (Louis will sanity-check this)

Group budget `G = $10,000`. Three bots:

| Bot | `p_i` (configured %) | `m_i` (configured max) | Configured budget | Slice `s_i = p_i / m_i` | Slice in $ |
|---|---|---|---|---|---|
| A | 40% | 10 | $4,000 | **4.00 pts/deal** | $400/deal |
| B | 10% | 5 | $1,000 | **2.00 pts/deal** | $200/deal |
| C | 10% | 20 | $1,000 | **0.50 pts/deal** | $50/deal |

Configured totals: % = 60.00 (≤ `max_total_pct` = 100; the other 40% is
simply unallocated and never enters the exchange). Allowances = 35 deals.

**Step 0 — baseline.** A open 10/10, B open 3/5, C open 12/20.
`eff = (40.00, 10.00, 10.00)`, sum **60.00**. `A = (10, 5, 20)`.

**Step 1 — borrow.** A is at its max and has a live signal for an 11th deal.
A's extra deal is worth `s_A = 4.00` pts. Spare capacity: B has
`A_B − o_B = 2` lendable slots; C has `A_C − o_C = 8`. Lender selection (§6)
takes the bot with the **most deals available first: C**. Cover from C:
`⌈4.00 / 0.50⌉ = 8` deals × 0.50 = exactly 4.00 pts. Dust = 0.

| Bot | Allowance | Open | Effective % | Tick |
|---|---|---|---|---|
| A | 10 → **11** | 10 (11th may now open) | 40.00 → **44.00** | 40.00 + 1 × 4.00 |
| B | 5 | 3 | 10.00 | unchanged |
| C | 20 → **12** | 12 | 10.00 → **6.00** | 10.00 − 8 × 0.50 |

Sum of effective %: 44.00 + 10.00 + 6.00 = **60.00 ✓ conserved.**
Total allowances: 35 → **28** (not conserved — §4). Note C is now exactly at
its effective allowance (12 open / 12 allowed): it can open nothing new
until it receives slots back, which is correct — it has lent its headroom.

*Cost made visible:* covering A through C destroyed 7 net slots. B could
have covered exactly too (2 deals × 2.00 = 4.00), leaving the group at 34
allowances. The most-available-first rule is Louis's stated selection; the
committee should note the trade-off explicitly — see Open Question 2 (§9).

**Step 2 — give-back (mean reversion).** One of A's deals closes: A open
11 → 10, so A holds a borrowed allowance it is no longer using
(`o_A = 10 < A_A = 11`, net borrowed +1). At the next evaluation, A returns
the borrowed deal by **reversing its original ledger entry exactly**: same
lender, same counts, same points. C receives its 8 slots back.

| Bot | Allowance | Open | Effective % |
|---|---|---|---|
| A | 11 → **10** | 10 | 44.00 → **40.00** |
| B | 5 | 3 | 10.00 |
| C | 12 → **20** | 12 | 6.00 → **10.00** |

Sum: **60.00 ✓.** The group is back at configured values exactly — mean
reversion is ledger reversal, not a fresh negotiation, so no drift, no
re-pricing at possibly-changed slices, and no residue. Give-backs happen
**one borrowed deal at a time**: if A had borrowed 3 and two deals close,
two entries reverse (newest first, §6), one per evaluation cycle, trending
back toward configuration exactly as Louis specified.

---

## 6. The discreteness problem — dust (residue) rule

Deals are integers; `s_B / s_L` usually is not. Example: borrower slice
3.00 pts, lender slice 2.00 pts. Exact cover needs 1.5 lender deals.

**Rule: round UP (ceil) + a residue ("dust") ledger.**

- Lender surrenders `k = ⌈s_B / s_L⌉ = 2` deals = 4.00 pts. Borrower is
  credited exactly `s_B = 3.00` pts. The over-cover,
  `dust = k × s_L − s_B = 1.00` pt, is recorded as a **dust credit owned by
  the lender** in the ledger.
- The lender's effective percent reflects reality plus its claim:
  `eff_L = p_L − k × s_L + dust_L`. If `p_L = 20`: tick reads
  **17.00% (20.00 − 2 deals × 2.00 + 1.00 dust credit)**. Group sum is
  still exactly conserved: borrower +3.00, lender −3.00 net.
- Dust is **not** a deal, not an allowance, and never opens anything. It is
  a percentage-point claim, bounded above by one lender slice
  (`0 ≤ dust_L < s_L` per event) and kept in exact rational arithmetic
  internally (floats displayed rounded to 2 dp only).
- **Dust consumption:** the next time that lender lends, its dust is spent
  first: deals surrendered = `⌈(need − dust_L) / s_L⌉`, and new dust is
  recomputed from that event. Dust therefore trends to zero through use,
  not through decay or expiry.
- **Dust at give-back:** reversal of the original entry (§5, Step 2) unwinds
  that entry's dust exactly. Dust can only outlive its entry if the entry
  was partially consumed by later lends; any orphan dust left when a lender
  exits the group is written off with an audit-log line. Its maximum size
  is under one slice of one bot — it can never accumulate into a deal.

**Alternatives considered and rejected.** Round *down*: under-covers the
borrower — directly violates the steer's "the percentage taken on must be
covered." Round to *nearest*: under-covers half the time, same objection.
Fractional allowances: deals are integers; a 0.5 allowance is not a thing a
bot can open. Pro-rata partial credit (borrower gains 0.75 of a deal's
percent): breaks the tick's legibility rule (§3) — a deal gained must read
as one full slice of the borrower.

---

## 7. Selection, ordering, and edge cases

**Borrower eligibility.** A bot may borrow one deal when ALL hold:
(a) `o_i ≥ A_i` — it is at its *effective* allowance (not merely its
configured max; a bot already holding unused borrowed allowance does not
borrow more);
(b) it has **live demand**: an actual signal/pending intent to open one
more deal now — being at max alone is not enough, otherwise idle maxed
bots would drain the group on speculation;
(c) it is an active, participating bot with `p_i > 0` and `m_i ≥ 1`.
**Ordering among borrowers:** FIFO by the time each bot first became
maxed-and-wanting; ties by bot id. One deal per borrower per pass,
round-robin, so one hot bot cannot monopolise a pass.

**Lender eligibility and the allowance/open distinction.** Lendable slots
are `lendable_L = A_L − o_L − pending_L`, where `pending_L` counts slots
already committed to the lender's own open/pending orders. This is the
crucial distinction: a slot is spare only if it is in the bot's allowance
**and** not backing an open deal **and** not already committed. A lender
never surrenders a slot below its open count (`A_L − k_L ≥ o_L` is a hard
floor in §4) — lending never forces, blocks, or resizes a deal already
open. **Lender selection:** most lendable deals first (Louis's rule);
tie-breaks: larger total lendable percentage, then lower bot id. Draw from
the first lender until the cover is met or that lender is exhausted, then
the next. A bot never lends to itself, and a net borrower in the same pass
does not lend.

**Give-back ordering.** Trigger: a net borrower has `o_i < A_i` (a borrowed
slot is idle — a deal closed, or a borrowed slot never filled because the
signal passed). One entry reverses per evaluation cycle, **newest entry
first (LIFO)**, so the oldest, most-settled loans persist longest.
Destination: the **original lender first**, restoring it toward — never
above — its configured max. The original lender being at its *effective*
max is not a blocker: receiving its own slots back only moves it toward
its configured max, which is always permitted. If the original lender has
left the group, slots go to the lender with the largest remaining deficit
(`m_j − A_j` greatest among net lenders); if no deficit exists, the
borrowed slot simply evaporates (`A_i` falls toward `m_i`) — allowances
were lent capacity, not a conserved token that must land somewhere.

**Edge cases.**

- **Group of 2.** Works unchanged: one possible lender, cover is
  `⌈s_B / s_L⌉` of its lendable slots or the borrow fails. Dust rule
  unchanged.
- **All bots maxed / no lendable slots.** No exchange. The borrower stays
  queued (its FIFO position is kept) and is re-evaluated next pass. No
  partial deal, no negative allowances, no error state.
- **`m_i = 0` or `p_i = 0`.** Bot sits out entirely (§2): cannot borrow,
  cannot lend, slice never computed. If `p_i > 0` with `m_i = 0`, surface
  it as a configuration warning — the user has allocated budget the bot
  can never deploy — but the exchange itself does not act on it.
- **Config changes mid-flight.** The user's new `p_i`/`m_i` become the
  baseline immediately (they are the user's, Invariant 1). Outstanding
  ledger entries keep their original counts and points and still reverse
  exactly. New exchanges price at the new slices. Allowances recompute as
  `A_i = m_i(new) + net_i`; if the user lowers `m_i` below `o_i`, nothing
  is force-closed — the bot simply cannot open or borrow until
  `o_i < A_i` again. Dust balances carry over, still bounded by the new
  slice for future events.
- **Bot leaves the group / is deactivated.** It cannot borrow or open on
  borrowed slots further; its borrowed entries reverse as its deals close.
  Slots it lent are recalled through the normal give-back path (borrowers
  are not force-closed either). Its dust settles per §6.
- **Group total cap.** Because `Σ eff_i = Σ p_i` at all times, the exchange
  can never push the group over `max_total_pct` — conservation gives this
  for free, unlike the current pass, which must check it.

---

## 8. Conflict watch — count exchange vs percentage conservation

Louis's first telling was pure count exchange (most-available lender gives
**one** deal; borrower gains **one** deal). The later steer conserves
percentage. Are they in conflict?

**In configured-allocation space: no conflict.** Percentage conservation
with slice `s_i = p_i / m_i` is the general rule, and 1:1 count exchange is
exactly its special case when slices are equal (§4). §5 is the general rule
working as specified, and nothing in it contradicts the first telling —
the first telling simply never exercised an unequal case.

**In per-deal-$SIZE space: a genuine, narrower question remains**, created
by Louis's confirming example (Dec 19 ~11:22 PST): a $2-per-deal lender
gives a deal to a $2-per-deal borrower; sizes unchanged; borrower opens one
more $2 deal. There, 1:1 count exchange *also* conserves percentage,
because the sizes are equal. The question is open **only** for bots with
different current per-deal sizes, and Louis has explicitly left it to the
committee. It is presented as Open Question 1 below with both readings
worked in full. **This memo does not silently pick one.** Everything else
in the memo — slices, ledger, dust, selection, give-back — is recommended
as specified regardless of how Open Question 1 lands, because it is all
stated in configured-slice space, where the steer is binding.

---

## 9. Worked example — unequal per-deal SIZE, both readings (Open Question 1)

Distinct from §5: here the *allocations* are symmetric and only the
**current per-deal sizes differ**. Two bots, X and Y, each with allowance
10. X's current per-deal size `d_X = $2`; Y's `d_Y = $5` (sizes float per
§0/Invariant 2 — e.g. different strategies on the same account). Group
deployed capacity at baseline: `10 × $2 + 10 × $5 = $70`. Effective shares
of that capacity (`allowance × own size`, Louis's derived form):

| Bot | Allowance | Size | Capacity | Share |
|---|---|---|---|---|
| X | 10 | $2 | $20 | 28.57% |
| Y | 10 | $5 | $50 | 71.43% |

X is maxed and wants an 11th deal.

**Reading (i) — exchange stays 1:1 in counts.** Y surrenders 1 slot; X
gains 1 slot.

| Bot | Allowance | Capacity | Share |
|---|---|---|---|
| X | 11 | $22 | 22/67 = **32.84%** |
| Y | 9 | $45 | 45/67 = **67.16%** |

Group capacity $70 → **$67 (−$3)**: percentage is **not** conserved. X
gained $2 of capacity; Y lost $5. The shares simply fall out of the counts,
exactly as derived values should — nothing was targeted.

**Reading (ii) — counts adjust so percentage (capacity) is conserved.**
X's extra deal is $2 of capacity; Y must surrender $2 worth = **0.4 of a
deal** — impossible. The two integer escapes:

- **(ii-a) Ceil + dust:** Y surrenders 1 deal ($5), X gains 1 ($2), and Y
  holds a **$3 dust credit** (the §6 mechanism in $ space). Counts end
  identical to reading (i) — allowances 11 and 9, capacity $67 — and
  conservation holds only in the ledger, via Y's $3 claim on the next
  exchange.
- **(ii-b) Block exchange:** trade in least-common blocks — 5 X-deals
  ($10) against 2 Y-deals ($10). X allowance 15 ($30), Y allowance 8
  ($40), total still $70, shares 42.86% / 57.14%, exactly conserved with
  no dust. But X jumps five deals at once, not one — it answers a demand
  for one deal with five, which contradicts the borrow-one-at-a-time,
  mean-reverting shape of the whole design.

**Committee recommendation (for Louis to rule on, not adopted silently):**
adopt **reading (i)** for the size dimension, while keeping percentage
conservation in configured-slice space (§4). Reasons: (1) Invariant 2 —
the exchange moves counts only; making counts chase dollar sizes feeds
sizing back into the exchange through the back door. (2) `d_i(t)` floats
with account value, so any $-conservation struck at borrow time is already
approximate by give-back time; configured slices `s_i` do not drift, so
conservation there is exact and stays exact. (3) Readings (ii-a)/(ii-b)
buy precision in a floating unit at the cost of either a second dust
currency or lumpy block trades. The cost of (i) is real and stated plainly
above: group deployed capacity is not conserved when sizes differ (−$3 in
this example), and effective shares move by more or less than one
configured slice. If Louis values capacity conservation over that
simplicity, (ii-a) is the fallback — the dust machinery already exists.

---

## 10. Open questions escalated

1. **(Louis to rule; §9.)** Unequal per-deal *sizes*: 1:1 counts with
   shares falling out (recommended), or $-conservation via ceil+dust /
   block trades? Everything else in this memo is independent of the answer.
2. **(Committee/Louis; §5.)** Lender selection "most deals available
   first" can be the most slot-destructive cover (C's 8 slots vs B's 2 for
   the same 4.00 pts). Alternative: best-fit cover (fewest lender deals
   that meet the percentage, most-available as tie-break). This memo keeps
   Louis's stated rule; flagging the cost for a conscious decision.
3. **(Committee.)** Borrow demand evidence: §7 requires a live signal
   before borrowing. Which concrete signal/pending-order state counts as
   "wanting a deal" is an implementation-facing definition Member A/C
   should pin against the monitor's actual pending-intent state.

---

## 11. Summary of the recommended arithmetic

- Slice: `s_i = p_i / m_i` (pts/deal; `G × p_i/100 / m_i` in quote).
- Exchange: borrower +1 deal, +`s_B` pts; lenders surrender integer deals
  totalling ≥ `s_B` pts, ceil per lender, over-cover held as lender dust.
- Effective %: `eff_i = p_i + ledger points gained − surrendered (net of
  dust)`; tick shows configured %, net deals, and slice. Never targeted,
  never written to config.
- Conserved: group percentage, always. Not conserved: group deal count.
- Mean reversion: exact LIFO reversal of ledger entries, one borrowed deal
  at a time, original lender first.
- Sizing: untouched by the exchange, always (Invariant 2, verbatim in §1).
