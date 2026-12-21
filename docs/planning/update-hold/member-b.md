# Member B — client impact / failure modes

Question: what does each option do to the people running ZenithGrid,
including when it fails?

Findings:

- Same hybrid as Member A: process rule operative now, draft releases
  for the installer channel, the pointer as the built successor,
  fail-closed throughout for the notifier. A notifier that cries wolf
  (offers a build that then breaks installs) converts one contained
  internal failure into distributed field breakage; a silent notifier
  leaves clients on a running, known version. Fail closed.
- The installer already fails closed (any error returns "no update")
  and, in the v5.0.20 incident, desktop users are exactly the
  population that was NOT exposed — there is no installer-v5.0.20
  release, so nothing was offered. Not a coincidence: the channel that
  fails closed is the channel that did not leak.
- The pointer's characteristic failure mode is the stale pointer: a
  release clears, ships, and nobody advances the pointer, so clients
  silently never see it. Mitigations: an `updated_at` field in the
  pointer, the promotion step written into the release checklist as
  one atomic reviewed commit, and the alarm being ours (release
  process) rather than the clients' problem.
- Honest client wording matters: v5.0.20 was published by tag before
  clearance and is not recommended. Never "v5.0.20 is held" — nothing
  retroactively holds a tag other installs have already fetched, and
  claiming otherwise would be false comfort.

Strongest counterargument (recorded against my own recommendation):
the pointer is a permanent second source of truth built to solve a
discipline failure, and it fails silently in exactly the
stale-pointer scenario. Accepted with the mitigations above, because
the alternative (tags as the only signal) has already failed once in
production.
