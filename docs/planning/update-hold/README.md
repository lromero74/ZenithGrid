# Update hold (release promotion) — planning record

Problem (Louis, Dec 19, 2026): ZenithGrid is open source (AGPLv3, public
repo). A release can be tagged on origin before it has cleared every
gate — the project's own deploys need the tag to exist — but every other
install's update check reads "newest tag" and immediately surfaces
"update available", so users can apply a release we have deliberately
held back. Live case: v5.0.20, whose frontend shipped while its Rust
half (rust-0.9.92) failed the full parity gate and must not be
activated.

Contents:

- `DECISIONS.md` — exposure verdict, options considered, the committee
  decision, the adversarial fixes folded in, and the honest scope of
  the v5.0.20 hold. Read this first.
- `member-a.md` — release-engineering / industry-practice review.
- `member-b.md` — client-impact / failure-mode review.
- `member-c.md` — codebase-fit / minimal-change review.
- `adversarial.md` — adversarial review of the consensus; every BREAKS
  verdict produced a fix that is part of the decision.

Decision criteria, in Louis's words (Dec 19, 2026): "whatever makes
sense, whatever would be industry standard. Whatever is best for our
clients."

Status: mechanism DECIDED; built for the Python backend, the
installer, and zgctl (PR #114). The Rust mirror is still owed
(QUEUE.md item 14; see the corrected entry in DECISIONS.md §5). The
stable channel currently promotes app v5.0.19 / installer
installer-v5.0.18; v5.0.20 is not promoted.
