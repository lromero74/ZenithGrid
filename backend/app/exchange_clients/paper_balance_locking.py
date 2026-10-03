"""Locking machinery for paper-account balance mutations.

Extracted from ``paper_trading_client.py`` (no behaviour change) so that the
one thing standing between paper balances and a silent lost update lives in a
module whose entire job is that: here are the locks, and here is why there are
two of them.

``Account.paper_balances`` is mutated as a whole JSON blob: read the row,
mutate the parsed dict, write the blob back. Two writers that read the same
starting value make the second write silently discard the first. So the
read-modify-write needs a lock, and it needs TWO, because the writers are not
always in the same process:

* :func:`lock_account_row` -- a real ``SELECT ... FOR UPDATE`` row lock, taken
  inside the same transaction that later commits the mutated blob. THIS is the
  real guard. It is the ONLY thing that serializes paper-balance writers across
  OS processes: production runs the two writers of ``Account.paper_balances``
  in two processes -- ``PROCESS_ROLE=web`` serves the paper deposit/withdraw
  routes (see ``app/routers/paper_trading_router.py``) and
  ``PROCESS_ROLE=trader`` fills paper orders through ``PaperTradingClient``.
  A ``threading.Lock`` cannot span two OS processes.

* :func:`_account_balance_lock` -- a process-local fallback. It serializes
  writers inside one process and is the ONLY guard on SQLite, which has no
  row-level locking at all (a single database-wide write lock instead), hence
  sqlite's deliberate absence from :data:`_ROW_LOCK_DIALECTS`.

Do not "simplify" this back to a single process-local lock: the second process
in production is exactly the writer that lock cannot see.

The symbols below are re-exported by ``paper_trading_client`` (and imported
from it by the router and the tests), which is deliberate -- both call paths
must resolve to the same helper object, or the web and trader processes stop
sharing one implementation of "take the lock".
"""

import asyncio
import threading
from contextlib import asynccontextmanager
from typing import Dict

from sqlalchemy import select

from app.models import Account

# Process-wide per-account locks to serialize paper balance operations.
# The app can run trading work on multiple event loops/threads. asyncio.Lock is
# loop-bound, so it does not protect the shared SQLite account row across loops.
#
# THIS LOCK IS A FALLBACK ONLY, NOT THE REAL GUARD. It is process-local: a
# threading.Lock cannot span two OS processes, and production runs the two
# writers of Account.paper_balances in two processes -- PROCESS_ROLE=web
# (paper deposit/withdraw routes) and PROCESS_ROLE=trader (PaperTradingClient
# order fills). Cross-process serialization comes from the database row lock in
# lock_account_row(); this lock covers the same-process case and the SQLite
# case, where SELECT ... FOR UPDATE does not exist.
_account_balance_locks: Dict[int, threading.Lock] = {}
_account_balance_locks_guard = threading.Lock()

# Dialects that implement real SELECT ... FOR UPDATE row locks. SQLite is
# deliberately absent: it has no row-level locking at all (a single
# database-wide write lock instead), so a row lock is meaningless there and we
# fall back to the process-local lock above.
_ROW_LOCK_DIALECTS = frozenset({"postgresql", "postgres", "mysql", "mariadb"})


def _get_account_lock(account_id: int) -> threading.Lock:
    """Return (or create) the process-wide lock for a paper account."""
    with _account_balance_locks_guard:
        if account_id not in _account_balance_locks:
            _account_balance_locks[account_id] = threading.Lock()
        return _account_balance_locks[account_id]


@asynccontextmanager
async def _account_balance_lock(account_id: int):
    """Acquire the process-wide account lock without blocking the event loop."""
    lock = _get_account_lock(account_id)
    while not lock.acquire(blocking=False):
        await asyncio.sleep(0.01)
    try:
        yield
    finally:
        lock.release()


def _dialect_supports_row_lock(db) -> bool:
    """True when this session's dialect implements SELECT ... FOR UPDATE.

    Explicit dialect decision, not feature-sniffing: SQLite has no row-level
    locking, so on SQLite the caller keeps only the process-local
    ``_account_balance_lock`` (correct within one process, which is all a
    single-process dev/test deployment needs).

    Resolves the dialect via ATTRIBUTE access (``db.bind``) rather than the
    ``db.get_bind()`` CALL: on an AsyncMock session ``get_bind()`` builds a
    coroutine that nobody awaits, emitting ``RuntimeWarning: coroutine ... was
    never awaited`` (the repo has a ZERO-WARNINGS rule). The ``isinstance(str)``
    guard also means a mocked/odd bind degrades to "no row lock" instead of
    trusting a Mock's attribute to be a dialect name.
    """
    bind = getattr(db, "bind", None)
    if bind is None:
        bind = getattr(getattr(db, "sync_session", None), "bind", None)
    name = getattr(getattr(bind, "dialect", None), "name", None)
    if not isinstance(name, str):
        return False
    return name in _ROW_LOCK_DIALECTS


async def lock_account_row(db, account_id: int):
    """SELECT an Account row for update, or plain SELECT on SQLite.

    This is the ONLY thing that serializes paper-balance writers across OS
    processes: production splits them (PROCESS_ROLE=web serves the paper
    deposit/withdraw routes, PROCESS_ROLE=trader fills paper orders), and a
    threading.Lock cannot span processes.

    ``populate_existing`` is REQUIRED, not decorative. Callers have usually
    already SELECTed this Account (the router resolves the id that keys the
    lock), so the row sits in the session's identity map with a stale
    ``paper_balances``. Without populate_existing, SQLAlchemy returns that same
    stale instance without refreshing its columns -- silently reintroducing the
    lost update the row lock exists to prevent.

    Lock lifetime: the lock is held by the surrounding transaction, i.e. until
    the caller commits or rolls back the session it passes in. Callers MUST
    therefore take this lock inside the same transaction that later writes the
    mutated balances -- a lock released before the write protects nothing. When
    the caller passes a task-bound trading session, the lock is held on THAT
    session and lives until that session's own transaction commits.
    """
    stmt = select(Account).where(Account.id == account_id)
    if _dialect_supports_row_lock(db):
        stmt = stmt.with_for_update()
    # Order matters: apply populate_existing after with_for_update so the
    # identity-map refresh is not dropped from the statement.
    stmt = stmt.execution_options(populate_existing=True)
    result = await db.execute(stmt)
    return result.scalar_one_or_none()
