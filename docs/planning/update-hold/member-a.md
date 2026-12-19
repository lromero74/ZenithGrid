# Member A — release engineering / industry practice

Question: how does the industry keep a published-but-uncleared release
from being offered to users, and which mechanism fits this repo?

Findings:

- The candidate mechanisms that act on the GitHub Release object —
  draft release (1), prerelease flag (2), a metadata flag on the
  release (4) — do not stop this project's main exposure at all. The
  web app's update check never consults GitHub Releases; it reads the
  newest `vX.Y.Z` tag in the install's own clone. A draft or prerelease
  flag on a Release object is invisible to that path. Candidate 2 also
  does not stop the desktop installer today, because its check does not
  exclude prereleases (worth fixing on its own merits).
- Candidate 5 — a process rule: do not push tags until the release has
  cleared its off-host gates — is the only candidate that is load
  bearing TODAY, because tags are the one artifact every surface
  reads. Its weakness is that it is discipline, not mechanism: one
  `git push --tags` defeats it, and the project's own deploy flow needs
  tags on origin before production verification.
- The industry pattern that resolves the tension is a promotion
  pointer: npm dist-tags, Chrome's channel rollout, Debian's suites
  all separate "the artifact exists" from "the artifact is promoted to
  the stable channel". The update check follows the pointer, not the
  newest artifact.

Recommendation: the hybrid — candidate 5 as the operative rule now,
draft staging for the installer channel, and candidate 3 (a
stable-channel pointer file the update check reads) as the built
successor. Fail closed in the notifier: offering a held build to every
install is worse than offering nothing for a cycle.
