# Covered-Item Trade Hold — Committee Synthesis

Louis's ask (Dec 18, 2026, 23:12 PST): for budget items that are "covered," offer a
checkbox to reserve that covered amount from being able to be traded, N business
days before AND after the item's scheduled date; items with no schedule can't be
reserved. Steers added while the panel worked: the lock is windowed, not
continuous (23:14); the toggle should exist when adding the item, on the items
list, and in the web report, all reading/writing the SAME config entry (23:16).

Members: A (money principles), B (trading engine), C (data/UX). All read against
origin/main `e0280fe54`. Memos: member-a-principles.md, member-b-engine.md,
member-c-data-ux.md.

## Verdict: unanimous build, with modifications

All three members say the idea is sound and buildable at moderate size, and
Louis's windowed steer fixes its worst property (idle capital). Nobody endorsed
building it exactly as first phrased; the modifications below are the consensus.

## Where the panel agrees

1. **Name it "Hold from trading" (trade hold), never "reserve."** The existing
   savings-target "Reserved" is a planning earmark that never restricts trading;
   Louis needed three rounds of Q&A on Dec 18 to separate the concepts. The word
   "reserve" stays with the earmark. Editor copy carries one disambiguation line.
2. **Armed vs. holding are different states.** The checkbox arms the item; the
   hold engages only inside the window around the scheduled date and only if the
   item is covered at window open. Capital works the rest of the month (Louis's
   23:14 steer, adopted by all three).
3. **Lock amount = the covered amount, snapshotted at window open and frozen
   for the whole window.** A and C converged on this independently. Partial
   coverage holds the covered portion only (Claude at 9.6% holds $1.92, not
   $20), shown with dual numbers. If the item is uncovered at window open, no
   hold that occurrence; the arm survives to the next one. Mid-window coverage
   moves neither release nor resize the hold.
4. **Windows are business days, sized per side.** The two sides protect against
   different mechanisms. A derived both from rail mechanics: before ≈ ACH-out
   time + commitment lead → 3 business days; after ≈ posting lag + one
   failed-debit retry cycle → 3 business days. Schema stores before/after
   separately regardless of the defaults chosen.
5. **The hold binds new risk only.** Sells, exits, and stop-losses always pass
   (B: the sell path is structurally separate from budget code). The hold is
   subtractive on available-to-trade math; it never force-sells. On Louis's
   mostly-deployed account the window will often be underfunded: v1 is honestly
   a *sizing lock, not a guarantee*.
6. **Enforcement point (B):** subtract the held total from the free-balance
   component inside `calculate_market_budget` BEFORE per-bot budget percentages
   are applied (otherwise a 15%-budget bot feels only 15% of the hold). Applied
   there, the Python trader, per-bot budgets, soft ceilings, and the Rust
   strangler (which receives the aggregate from the Python boundary) all inherit
   it. Also close the `reserved_balance == 0` raw-balance fallback in
   `_shared.py`, which bypasses budget math. Window evaluation is a stateless
   pure function of (now, schedule, N) evaluated per signal cycle: no scheduler,
   no stuck-lock state.
7. **Fail open, loudly.** If coverage data is stale or the hold computation
   errors, trading proceeds and an alarm fires. A lock that silently freezes a
   trading account is worse than a missed hold.
8. **Expenses only in v1.** Savings targets keep their plan-side earmark and
   stay out of this feature.
9. **Per-account binding is the sharp edge.** `ExpenseItem` has no
   `account_id` (only user_id/goal_id). The hold must bind to the account the
   report ran against, recorded explicitly, never inferred from the user (the
   repo's known cross-account contamination class). Goals with no bound account
   are ineligible. The arm flag must be excluded from `link_group_id` sync so a
   hold never silently appears on a linked goal/account.
10. **Surfaces (Louis's 23:16 steer + C's finding).** One config entry is the
    single source of truth; the toggle lives in the add-item form and the items
    list/editor. CONSTRAINT: the web report is a sandboxed iframe of generated
    HTML with scripts/forms disabled by design, so a live checkbox cannot exist
    inside the report document itself. Faithful options: (a) the report shows
    the hold state as a baked badge + a "Held from trading: $X until <date>"
    summary line, and the tweak happens in the list (same config, one click
    away); (b) the report modal's app-side chrome (outside the iframe) hosts
    per-item toggles that write the same config and regenerate the report.
    Louis to pick; the panel leans (a) for v1.

## The one real disagreement: DCA safety orders

A recommends exempting safety orders on positions opened before the window (the
engine already treats a deal's full multiplier ladder cost as committed at
entry, so arguably that capital was never the bill's). B frames the dilemma
honestly: exempt, and one deal's ladder can lawfully drain the entire hold;
gate them, and deals strand mid-ladder in unplanned risk states. No middle
setting avoids both horns. This is a genuine risk-appetite call for Louis.

## Other risks the panel flagged

- **Self-defeating loop (A):** coverage is computed from projected income, which
  comes from trading profit. Over-holding eats the income that makes coverage
  real. Mitigations: a stacking cap worked in waterfall priority order, plus a
  user-set free-cash floor the holds may never eat into.
- **Stacked windows (A):** Louis's first-of-month cluster (alimony, debt
  settlement, loans) coincides almost exactly under 3+3 windows; without the
  cap/priority rules the account can sit near zero free cash for a week.
- **Python/Rust divergence (B, C):** the coverage waterfall exists twice
  (Python `expense_service.py`, Rust `backend-rs/src/routes/reports.rs`). The
  covered amount and hold state must be derived identically in both or the
  editor and the report will disagree about held money. Budget math here has a
  documented live subtraction bug in its history: parity tests are not optional.
- **Schedule gaps (A):** a concrete next date exists for monthly/quarterly/
  yearly, every-N-days (anchored), weekly, and biweekly (anchored) items, but
  NOT for due-day-less items, daily items, or anchor-less biweekly. Those stay
  ineligible, per Louis's own rule. A general next-occurrence function is new
  build surface (the existing one is display-scoped to the current month).

## Decisions for Louis

1. **DCA safety orders during a window:** exempt (A's lean) or gated (B's
   warning noted)? The panel cannot settle this one for you.
2. **Partial coverage:** hold the covered portion (A + C recommend) or only
   allow holds at 100% covered?
3. **Window defaults:** accept the derived 3 business days before / 3 after?
   One global default, per-item N, or global default with per-item override
   (schema supports any of these)?
4. **Business-day definition:** Mon–Fri only for v1 (no holiday calendar exists
   in the codebase), or build US-holiday awareness now? And weekend due dates:
   anchor the window to the calendar due date or to the business day the
   payment actually moves?
5. **Free-cash floor:** what minimum ($ or % of account) may holds never touch?
6. **Which items are actually paid out of the trading account** vs. out of your
   bank? (A's sleeper question: if most bills are bank-paid, the window may
   belong around a transfer-out date rather than the due date, which shifts the
   design's center of gravity.)
7. **Percent-of-income items** (Tithes, Buffer %): eligible? Their amount is a
   projection snapshot at window open, never a final number.
8. **Report surface:** option (a) badge + summary in the report, toggle in the
   list; or option (b) live toggles in the report modal chrome?
9. **Audit trail:** an append-only hold-events log in v1 (the only way to
   answer "why didn't my bot trade on the 12th?" later), or a named fast-follow?
10. **Release:** fixed after-window + manual release (v1), or is payment-posted
    detection required? (No such detection exists today.)

## Panel's recommended v1, if Louis wants the short version

Expenses only; "Hold from trading" naming; arm in the add form + items list,
badge + summary in the report; covered-portion snapshot at window open; 3
business days before / 3 after (Mon–Fri); subtractive sizing lock at
`calculate_market_budget`; sells/exits never gated; fail-open with alarm;
per-account binding recorded on the item; stacking cap + free-cash floor;
hold-events log included. DCA treatment and the floor value are Louis's calls.
