# PURPOSE_TEMPLATE.md — skeleton for every coder branch/worktree PURPOSE.md

Copy this to `PURPOSE.md` at the worktree root BEFORE any coding, replace every
example value with the real one, and keep the key order and section order.
`PURPOSE.md` is never committed (git-ignored) and is deleted with the branch.

Rules (enforced by `python3 scripts/check_purpose.py [PURPOSE.md]`):
- Header: exactly these 10 keys, `Key: value`, none blank. No `<...>` / `TODO` /
  `TBD` / `...` placeholders anywhere.
- `Task` matches `^[A-Za-z][A-Za-z0-9_.-]*$`. `Created`/`Updated` are UTC ISO-8601
  minute precision (`2026-11-01T04:57Z`). `Line` is `v5` (main, current) | `v3` (release/v3.x, retired) | `v4`
  (main, superseded) | `tooling`. `Status` is `ACTIVE` | `AWAITING-REVIEW` |
  `CHANGES-REQUESTED` | `MERGED-PENDING-CLEANUP` | `ABANDONED`. `Base` has `@`
  and a 40-hex sha (7+ hex accepted for tooling).
- Sections: exactly these 8 `##` headings, in this order, each with at least 20
  non-space characters of real content. Unknown future Coinbase-style wording
  changes to this contract are conscious edits, not silent drift.
- The file must NOT be tracked by git.
- Reviewers run the validator before reviewing; coders before handing off; the
  orchestrator before merging.

```
# PURPOSE
Task: T-example-id
Owner: <seat-id>
Created: 2026-11-01T04:57Z
Updated: 2026-11-01T05:30Z
Branch: fix/example
Line: v5
Base: origin/main @ 378924ea8c0e0000000000000000000000000000
Requested-by: Louis, room event #0000
Reviewers: claude, muse-code
Status: ACTIVE
## Why this branch exists
## What it must accomplish
## Scope (files you may change)
## Out of scope
## Acceptance
## Release notes
## Current state
## If abandoned or picked up by someone else
```
