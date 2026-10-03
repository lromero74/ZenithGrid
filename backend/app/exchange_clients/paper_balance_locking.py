"""Locking machinery for paper-account balance mutations.

This module's entire job: decide which lock serialises a paper-balance
read-modify-write, on the dialect in front of us.

``Account.paper_balances`` is mutated as a whole JSON blob: read the row,
mutate the parsed dict, write the blob back. Two writers that read the same
starting value make the second write silently discard the first. So the
read-modify-write needs a lock, and which lock depends on the dialect.

THE SPLIT (this is the crux -- read it before changing anything)
---------------------------------------------------------------

* :func:`balance_write_lock` -- the entry point every WRITE path uses. It
  acquires the process-local ``_account_balance_lock`` **only** on dialects
  without row-level locking (SQLite). On a row-lock dialect (PostgreSQL,
  MySQL, MariaDB) it acquires NOTHING, because the row lock is already the
  guard there:

  * the row lock (:func:`lock_account_row`) is the ONLY thing that serialises
    writers across OS processes -- production runs the two writers of
    ``Account.paper_balances`` in two processes (``PROCESS_ROLE=web`` serves
    ``app/routers/paper_trading_router.py``, ``PROCESS_ROLE=trader`` fills
    paper orders through ``PaperTradingClient``) and a ``threading.Lock``
    cannot span two OS processes;
  * it also serialises writers *inside* one process, because each writer runs
    on its own session and ``SELECT ... FOR UPDATE`` blocks the second one.

  Taking BOTH on a row-lock dialect is a lock-ordering DEADLOCK, not belt and
  braces. The two locks have different lifetimes: the process lock is released
  at the end of its ``with`` block, while the row lock is held by the
  surrounding TRANSACTION until that transaction commits. So two tasks on one
  account can build a cycle that PostgreSQL's deadlock detector cannot see,
  because one edge is a Python lock:

      task A (session tx1): get_all_balances()
          takes the process lock, releases it; takes FOR UPDATE on tx1 -- HELD
      task B (session tx2): get_all_balances()
          takes the process lock -- HELD; blocks inside FOR UPDATE on A's row
      task A: place_order()
          waits for the process lock B holds                    -> DEADLOCK

  Both coroutines hang forever holding pool connections. Demo accounts run
  four bots each, so this is reachable in production. Regression test:
  ``tests/exchange_clients/test_paper_balance_deadlock.py``.

* READS TAKE NO ROW LOCK. ``read_account_row`` is a plain SELECT. A read that
  FOR UPDATEs serialises the whole account for an entire trading transaction
  -- price fetches included -- which is both the deadlock above and a
  throughput bug on its own. Row locks belong to the write paths only.

Do not "simplify" this back to a single process-local lock: the second process
in production is exactly the writer that lock cannot see.
"""

import asyncio
import json
import threading
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any, Dict, Optional

from sqlalchemy import select

from app.models import Account

# The trading session a task has bound paper-balance work to, if any. Set by
# PaperTradingClient.use_db_session() during order execution so the balance,
# the position and the trade commit as one unit under one row lock. It lives
# here, with the locking machinery, because which session the lock is taken
# ON is part of the lock decision.
bound_balance_session: ContextVar[Any] = ContextVar(
    "paper_balance_session", default=None
)

# Process-wide per-account locks, used ONLY on dialects with no row-level
# locking (SQLite). The app can run trading work on multiple event
# loops/threads; asyncio.Lock is loop-bound, so it does not protect the
# shared SQLite account row across loops.
#
# THIS LOCK IS A FALLBACK, NOT THE PRIMARY GUARD, and it must never be
# combined with the row lock on a dialect that has one -- see the module
# docstring for the deadlock that combination causes.
_account_balance_locks: Dict[int, threading.Lock] = {}
_account_balance_locks_guard = threading.Lock()

# Dialects that implement real SELECT ... FOR UPDATE row locks. SQLite is
# deliberately absent: it has no row-level locking at all (a single
# database-wide write lock instead), so a row lock is meaningless there and
# the process-local lock above is the guard instead.
_ROW_LOCK_DIALECTS = frozenset({"postgresql", "postgres", "mysql", "mariadb"})


class _BindView:
    """Exposes ``.bind.dialect`` for a bare engine, so one probe serves all."""

    def __init__(self, dialect):
        self.bind = type("_B", (), {"dialect": dialect})()


def dialect_from_session_maker(session_maker) -> object:
    """A ``.bind.dialect``-shaped view of a session maker's engine.

    Lets the lock split be decided for a code path that has not opened a
    session yet (the client decides before it opens its reload session).
    A Mock or odd session maker degrades to "no row lock" rather than being
    trusted -- the safe direction, since it means "use the process lock".
    """
    kw = getattr(session_maker, "kw", None)
    bind = None
    if isinstance(kw, dict):
        bind = kw.get("bind")
    return _BindView(getattr(bind, "dialect", None))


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


@asynccontextmanager
async def balance_write_lock(db, account_id: int):
    """Serialise a paper-balance read-modify-write on ``account_id``.

    THE DIALECT SPLIT, in one place:

    * row-lock dialect (postgresql/mysql/mariadb): takes NOTHING. The row lock
      taken by ``lock_account_row`` inside this block is the guard, and it is
      held by the surrounding transaction until it commits -- which is also
      why adding the process-local lock here would deadlock (module docstring).
    * SQLite: takes the process-local lock, which is the only guard available
      because SQLite has no row-level locking.

    ``db`` only has to answer the dialect probe (``db.bind.dialect.name``); it
    may be a session, an AsyncSession, or a ``dialect_from_session_maker`` view.
    """
    if _dialect_supports_row_lock(db):
        yield
        return
    async with _account_balance_lock(account_id):
        yield


def _default_session_maker():
    from app.database import async_session_maker

    return async_session_maker


def balance_lock_target(session_maker=None):
    """Object used for the dialect probe behind ``balance_write_lock``.

    Prefers the task-bound trading session (the one whose transaction will
    hold the row lock), else a view of the session maker's engine. Only
    ``.bind.dialect.name`` is read from the result -- see
    ``dialect_from_session_maker``.
    """
    bound_db = bound_balance_session.get()
    if bound_db is not None:
        return bound_db
    return dialect_from_session_maker(
        session_maker or _default_session_maker()
    )


async def _adopt_balances(account_id: int, session_maker, fetch):
    """Run ``fetch`` against the bound session, or a short-lived fresh one.

    Returns the parsed balances dict, or None when there is nothing to adopt.
    The bound session is preferred so the caller's transaction -- and the row
    lock taken on it -- covers the read.
    """
    bound_db = bound_balance_session.get()
    if bound_db is not None:
        fresh = await fetch(bound_db)
        return json.loads(fresh.paper_balances) if fresh and fresh.paper_balances else None

    sm = session_maker or _default_session_maker()
    async with sm() as db:
        fresh = await fetch(db)
        return json.loads(fresh.paper_balances) if fresh and fresh.paper_balances else None


async def read_balances(account_id: int, session_maker=None) -> Optional[dict]:
    """READ path: fresh balances from a plain SELECT, no lock of any kind.

    A read that took ``SELECT ... FOR UPDATE`` would serialise the whole
    account for the enclosing transaction -- which for a trading task spans
    the price fetch and the fill -- and would be one half of the lock-ordering
    deadlock documented at module level.

    A read may therefore observe a value a concurrent writer commits moments
    later. That is correct: the write paths re-read under the row lock before
    deciding anything.
    """
    return await _adopt_balances(
        account_id,
        session_maker,
        lambda db: read_account_row(db, account_id),
    )


async def reload_balances(account_id: int, session_maker=None) -> Optional[dict]:
    """WRITE path: fresh balances from a ``SELECT ... FOR UPDATE``.

    Call inside ``balance_write_lock``: the re-read and the mutation that
    follows must be one atomic read-modify-write against every other writer.

    On a row-lock dialect the lock is taken because the other writer of this
    column lives in a DIFFERENT OS process (web deposit/withdraw routes vs.
    trader order fills) where the process-local lock cannot reach. It is held
    by the surrounding transaction -- for the bound session until the trading
    transaction commits -- which is what makes the fill atomic against the
    web process.
    """
    return await _adopt_balances(
        account_id,
        session_maker,
        lambda db: lock_account_row(db, account_id),
    )


def _account_select(account_id: int, *, for_update: bool):
    stmt = select(Account).where(Account.id == account_id)
    if for_update:
        stmt = stmt.with_for_update()
    # Order matters: apply populate_existing after with_for_update so the
    # identity-map refresh is not dropped from the statement.
    return stmt.execution_options(populate_existing=True)


async def read_account_row(db, account_id: int) -> Optional[Account]:
    """Plain SELECT of the account row -- NO row lock.

    This is the read path. It must never emit ``FOR UPDATE``: a read that
    locks the row serialises the whole account for the enclosing transaction
    (price fetches included) and is one half of the lock-ordering deadlock
    documented at module level. ``populate_existing`` still applies, so a
    caller that already has the row in its identity map gets the committed
    values rather than a stale copy.
    """
    result = await db.execute(_account_select(account_id, for_update=False))
    return result.scalar_one_or_none()


async def lock_account_row(db, account_id: int) -> Optional[Account]:
    """SELECT an Account row FOR UPDATE (plain SELECT on SQLite).

    WRITE paths only. This is the ONLY thing that serializes paper-balance
    writers across OS processes: production splits them (PROCESS_ROLE=web
    serves the paper deposit/withdraw routes, PROCESS_ROLE=trader fills paper
    orders), and a threading.Lock cannot span processes.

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
    stmt = _account_select(
        account_id, for_update=_dialect_supports_row_lock(db)
    )
    result = await db.execute(stmt)
    return result.scalar_one_or_none()
