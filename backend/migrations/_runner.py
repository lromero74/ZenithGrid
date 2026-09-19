"""
Universal migration runner.

update.py's run_migrations() shells out to this script (inside the backend
venv, so migrations get the app's real dependencies) instead of running a
migration file directly, because migration scripts come in two shapes:

- Legacy: a synchronous script with ``if __name__ == "__main__": run()`` —
  executing the file directly (``python migrations/foo.py``) already works
  for these, since Python sets ``__name__ == "__main__"`` for the file being
  run.
- Current (see db_utils.py's docstring): an ``async def run_migration(db)``
  function with NO ``__main__`` block. Running that file directly does
  nothing — it only defines names and exits silently. update.py's caller
  used to treat that silent, empty stdout as "already applied" and record it
  as successfully applied in the ledger, permanently masking that the
  migration never actually ran (found 2026-09-19: a real ALTER TABLE never
  reached production because of exactly this). This runner instead executes
  the file with ``runpy`` (which still triggers the legacy ``__main__``
  pattern correctly) and then, if the module defines an async
  ``run_migration``, awaits it directly against the app's real DB session so
  it actually runs.
"""
import asyncio
import inspect
import logging
import runpy
import sys

# Migrations use `logging.info(...)` for idempotent-skip / no-op messages.
# update.py classifies "Already applied" vs "Applied" from captured stdout,
# so route logging there or those messages are invisible and everything
# silently misreports as "Applied".
logging.basicConfig(level=logging.INFO, format="%(message)s")


async def _run_async(run_migration):
    from app.database import async_session_maker

    async with async_session_maker() as session:
        await run_migration(session)
        await session.commit()


def main() -> None:
    path = sys.argv[1]
    namespace = runpy.run_path(path, run_name="__main__")

    run_migration = namespace.get("run_migration")
    if run_migration is not None and inspect.iscoroutinefunction(run_migration):
        asyncio.run(_run_async(run_migration))


if __name__ == "__main__":
    main()
