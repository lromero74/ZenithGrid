# Tracked Tech Debt

Queued structural work that is too large for a single fix. Every entry names
its seam and split order so the next pass can start without re-deriving it.
The queue should shrink over successive audits, not grow.

## Oversized frontend files (cap ~1200 lines, CLAUDE.md)

Guarded by `frontend/src/test/fileSizes.test.ts`: each file below is pinned at
its current length (it may shrink, never grow). When a split lands, lower
(never raise) its ceiling in `RATCHETED`, and delete the entry once the file
fits the base cap.

Nothing queued — every frontend source file fits the base cap (2026-09-24).
A new oversized file gets a row here (file, lines, seam, split order) and a
matching `RATCHETED` entry.

## Dated deadlines

| Deadline | Item | Why / how found |
|---|---|---|
| 2027-10-03 | Move the backend to Python 3.13 (dev venv, `zenith-box` on fedora.local, the Lightsail standby) | `google.api_core` (pulled in by `google-generativeai`) emits a `FutureWarning` for Python 3.12 starting 365 days before its 2028-10-02 end-of-life. From that date the backend suite stops being warning-free and production logs the warning. Found by running the suite under a clock shifted to 2028-02-29; the suite itself has no date-dependent failures at 2026-12-31, 2027-09-24 or 2028-02-29. |

## CI

| Item | Why / how found | Next step |
|---|---|---|
| Full-suite CI run (`gh workflow run ci.yml --ref main`) is killed during pytest collection | Found 2026-11-08. Collecting all of `backend/tests` in one process grows to ~7 GB on the ubuntu runner (7.9 GB total) and the job is cancelled ~40 s in. Each `tests/` subdirectory alone peaks at <=221 MB on the runner, and the whole tree collects at ~300 MB on a Mac, so the growth is cumulative across directories and CI-specific (Python 3.12.16, Linux). Cause not found. Push/diff-mode runs are unaffected. | Collect directories cumulatively in CI, printing peak RSS (`/usr/bin/time -f %M`) to find where it jumps; fix the cause. Stopgap: run full mode one directory per pytest process. Delete this row once a full dispatch run is green. |
