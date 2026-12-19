# Deal-Exchange Rebalancing — design committee record

Louis commissioned a redesign of bot-group rebalancing on Dec 19,
2026: replace percent-first targeting with a **deal-slot exchange**
(bots borrow deal slots from group members, carbon-credit style;
effective % is derived from the exchange, never targeted; configured
% and max deals are read-only to the rebalancer).

**Start with `SYNTHESIS.md`** — the committee's single recommendation,
the two invariants, and the worked examples. **Then read
`DECISIONS.md`** — Louis ruled on all five open questions on Dec 19,
2026; two rulings went against the committee's recommendations (Q3
forced compliance reset, Q4 demand assumed at cap-reach), and the
design is FINAL except Q3's implementation details. **No build is
authorized yet** — it starts on Louis's explicit start signal.

Supporting record:

- `DECISIONS.md` — Louis's five rulings (Dec 19, 2026): the design of
  record alongside the synthesis.
- `member-a.md` — current-state archaeology of the percent rebalancer,
  with addendum: the defect that the adaptive pass writes into the
  user-edited `Bot.budget_percentage` column.
- `member-b.md` — the exchange arithmetic (slices, cover rule, dust,
  give-back) and both worked examples.
- `member-c.md` — state, execution point, parity, and UI design
  (note: its §1.4(d) sizing helper and `sum(net_slots) == 0` invariant
  were killed in adversarial review; the synthesis states the
  surviving forms).
- `consumer-trace.md` — 28 downstream consumers of bot allocation %;
  the two genuine breakages (deal-count caps, overweight gate).
- `adversarial-on-a.md`, `adversarial-on-b.md`, `adversarial-on-c.md`
  — the cross-review round: 10 FATAL attacks total, every one either
  resolved in the synthesis or escalated to Louis as an open question.
