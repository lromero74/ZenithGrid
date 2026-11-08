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
| pytest is capped at <9.2 (`backend/requirements.txt`) | Found 2026-11-08: pytest 9.2.0 makes collecting the full `backend/tests` tree balloon to ~7 GB on the CI runner (the full-suite dispatch run was killed ~40 s in); 9.1.1 peaks ~170 MB on the same tree. Bisected by pinning pydantic, pytest-asyncio and pytest individually on the runner; only pytest mattered. The trigger is the first 11 `tests/` directories plus `tests/market_stream/test_requirements.py` or `test_supervisor.py` in one process. Not yet minimized or reported upstream, so whether it is a pytest bug or something in our tests is unproven. | Check pytest's changelog/issues for 9.2.0; if no match, minimize the repro and file upstream, then lift the cap when a fixed release exists. Delete this row then. |
