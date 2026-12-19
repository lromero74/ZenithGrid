# Tracked Tech Debt

Queued structural work that is too large for a single fix. Every entry names
its seam and split order so the next pass can start without re-deriving it.
The queue should shrink over successive audits, not grow.

## Oversized frontend files (cap ~1200 lines, CLAUDE.md)

Guarded by `frontend/src/test/fileSizes.test.ts`: each file below is pinned at
its current length (it may shrink, never grow). When a split lands, lower
(never raise) its ceiling in `RATCHETED`, and delete the entry once the file
fits the base cap.

| File | Seam and split order |
|---|---|
| `frontend/src/pages/Settings.tsx` (1193), `frontend/src/components/positions/DealChart.tsx` (1182), `frontend/src/contexts/ArticleReaderContext.tsx` (1173) | Within 27 lines of the 1,200 cap (Frontend L3, Dec 19 code-quality review). Not defects; split along component/context boundaries when next materially edited, before the cap blocks a fix. |
| `frontend/src/pages/Reports.tsx` (1456 lines, pinned 2026-12-12) | One `Reports()` component with three tab renderers: goals (~597-879), schedules (~880-1033), history (~1034-1456). Split order: shared helpers (`formatDate`, status badges, account labels) into `pages/reports/shared.tsx` first, then extract `GoalsTab`, `SchedulesTab`, `HistoryTab` in that order; delete this row and the `RATCHETED` entry when the file fits the base cap. |

## Dated deadlines

| Deadline | Item | Why / how found |
|---|---|---|
| 2027-10-03 | Move the backend to Python 3.13 (dev venv, `zenith-box` on fedora.local) | `google.api_core` (pulled in by `google-generativeai`) emits a `FutureWarning` for Python 3.12 starting 365 days before its 2028-10-02 end-of-life. From that date the backend suite stops being warning-free and production logs the warning. Found by running the suite under a clock shifted to 2028-02-29; the suite itself has no date-dependent failures at 2026-12-31, 2027-09-24 or 2028-02-29. |

## Tooling

Scripts that import `backend/app` are now covered for import integrity only (`backend/tests/test_script_app_imports.py`, selected by any app or script change). These four have no behavioral tests, so a logic regression in them would not be caught.

| Item | Why / how found | Next step |
|---|---|---|
| `scripts/purge_account.py` (dry-run vs `--yes`, FK-safe delete order) | Found by the 2026-11-09 selector audit: no test references it. It deletes financial history. | Test dry-run changes nothing, `--yes` calls `purge_account_history` for exactly one account_id, refuses a missing/unknown id. |
| `scripts/backfill_spot_trade_fees.py` | Same audit: fee backfill logic is untested. | Characterization test on a seeded DB: only rows with missing fees change, idempotent second run. |
| `scripts/check_stream_acceptance.py` / `scripts/check_stream_resources.py` | Same audit: the deploy-success gate thresholds are untested. | Table-driven tests feeding synthetic health payloads: each threshold passes/fails at its boundary. |

## CI

| Item | Why / how found | Next step |
|---|---|---|
| pytest is capped at <9.2 (`backend/requirements.txt`) | Known upstream bug [pytest-dev/pytest#15281](https://github.com/pytest-dev/pytest/issues/15281) (open, 2026-10-28; a contributor has offered to fix it). pytest 9.2.0's new `FixtureManager._find_wrapped_fixture_def` runs `inspect.unwrap` on every module attribute; `unittest.mock.call` returns a fresh object for `__wrapped__` forever, so the walk only stops at `sys.getrecursionlimit()`. Some library our tests import raises the recursion limit, and `tests/market_stream/test_requirements.py` and `test_supervisor.py` import `call` at module level, so collecting the full tree balloons to ~7 GB and the CI runner dies (the full-suite dispatch run). 9.1.1 peaks ~170 MB. Found and bisected 2026-11-08. | When a pytest release fixes #15281, lift the cap (`pytest>=9.0.0`) and confirm with a full-suite dispatch run. Delete this row then. No upstream report needed. |
