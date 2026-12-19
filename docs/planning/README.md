# Planning corpus — start here

This directory is the project's planning record, kept in the repo so
that a fresh host with only GitHub access can pick the work up cold
(the disaster-recovery requirement). Before Dec 19, 2026 these
documents lived only in a local deploy workspace; that workspace's
queue now defers to the copy here.

- **`QUEUE.md`** — the live work queue, canonical. Read it first;
  it states what is held, why, and the exact finishing recipe for
  each held item.
- **`trade-hold/`** — the trade-hold / coverage design of record:
  committee `DECISIONS.md` (decisions 1–34, FINAL), the final
  synthesis + addendum, all round/member/adversarial memos, the
  coverage simulations (S0–S9), the holiday-calendar mechanism, and
  the auto-release confidence policy. **This `DECISIONS.md` is the
  trade-hold committee record — a different document from the older
  architectural decisions log at `docs/DECISIONS.md`.**
- **`code-quality-review-2026-12-19/`** — the Dec 19, 2026
  whole-repo code quality review: FINDINGS.md synthesis + Python,
  Rust, and frontend member memos. Findings only; the fix order
  awaits the maintainer's approval.
- **`security-and-dr/`** — the security committee MASTER-PLAN.md
  and the disaster-recovery RECOVERY-PLAN.md, with their member
  memos (lens-a2/b/c, dr-member1/2).
- **`desktop-build-options/`** — the investigation into fast local
  desktop builds (Windows VM leg, Mac + pipeline leg) behind the
  every-release-gets-desktop-builds rule.

## Curation note

These are curated copies of working committee documents, published
because the repo is public (AGPL) and the design substance is meant
to be open. Redactions were minimal: local filesystem paths in
provenance lines were normalized (e.g. "canonical clone" for the
local clone path, bare filenames for the simulation harness); one
local VirtualBox VM uuid was omitted as a local identifier;
references to raw probe payloads were summarized — the payloads
themselves, the overnight run reports, and all scratch material are
working papers and were deliberately NOT brought into the repo; and
internal agent-tooling names (a local GitHub API helper and its
credential-store record name) were generalized to their function,
with the substantive requirement (a repo credential able to call
`uploads.github.com`) inlined where the design depends on it. No
credential values were present in the source material (verified by
scan before copying); public DNS records (DMARC/CAA) and host
config file *paths* already documented in `docs/DEPLOYMENT.md` were
left as written.
