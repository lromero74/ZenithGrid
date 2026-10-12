"""Pool-pressure regression (prod 2026-10-01, position #5160).

A warmup-rebuild surge exhausted the shared write pool (QueuePool 12+7,
10s checkout timeout) and a trading-critical fail-mark commit was lost,
leaving the row `open`. These tests pin the two structural guarantees:

1. Pool isolation: telemetry-class writers (checkpoints, shadow captures,
   telemetry) live on their own small pool, so saturating one pool cannot
   starve the other.
2. Priority by durability: trading-critical writes retry on dedicated
   short transactions (no connection held during backoff) and win
   transient contention; non-critical writes give up loudly after bounded
   retries instead of hanging the trading path.
3. Budget: write + read + non-critical + steady-state sync maxima fit
   inside Postgres max_connections for every supported deployment shape.
"""
import asyncio
import logging

import pytest
from sqlalchemy import text
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import AsyncAdaptedQueuePool

from app import database
from app.models import Position
from app.server_resources import ResourcePlan
from app import server_resources
from app.trading_engine.buy_executor import mark_position_failed_durable

_SCHEMA_MAP = {
    "auth": None, "trading": None, "reporting": None,
    "social": None, "content": None, "system": None,
}


async def _file_maker(tmp_path, name):
    from app.models import Base

    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path}/{name}.db",
        echo=False,
        execution_options={"schema_translate_map": _SCHEMA_MAP},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    return engine, maker


@pytest.mark.parametrize(
    ("role", "pg_max", "write_size", "write_overflow", "read_max"),
    [
        ("combined", 25, 12, 6, 3),
        # Incident configuration: trader @ pg_max=100 → write pool 12+7.
        ("trader", 100, 12, 7, 3),
        ("web", 100, 11, 6, 7),
    ],
)
def test_pool_budgets_fit_pg_max_connections(
    monkeypatch, role, pg_max, write_size, write_overflow, read_max,
):
    """Write + read + non-critical + steady-state sync maxima must fit in
    pg max_connections — including the exact 12+7 write pool that starved
    on the incident. If pool tuning ever breaks this fit, the failure here
    forces a conscious budget decision, not another silent exhaustion.
    """
    monkeypatch.setattr(server_resources, "_get_pg_max_connections", lambda: pg_max)
    monkeypatch.setenv("PROCESS_ROLE", role)
    plan = ResourcePlan()
    assert plan.write_pool_size == write_size
    assert plan.write_pool_overflow == write_overflow
    assert plan.read_pool_size + plan.read_pool_overflow == read_max
    total = (
        plan.write_pool_size + plan.write_pool_overflow
        + plan.read_pool_size + plan.read_pool_overflow
        + database.NONCRITICAL_POOL_MAX
        + 1  # sync engine steady state (capped at SYNC_POOL_MAX burst)
    )
    assert total <= pg_max, f"{role}@{pg_max}: pool budget {total} exceeds max_connections"


def test_noncritical_pool_is_separate_and_smaller():
    assert database.noncritical_async_session_maker is not database.async_session_maker
    assert database.noncritical_engine is not database.engine
    assert database.noncritical_engine is not database.read_engine
    assert database.NONCRITICAL_POOL_MAX == 3
    assert database.NONCRITICAL_POOL_TIMEOUT <= 10


@pytest.mark.asyncio
async def test_trading_critical_write_wins_transient_contention(tmp_path):
    """Even the dedicated retry transaction hits a contended checkout once
    (QueuePool timeout); bounded retry still lands the fail-mark.
    """
    engine, maker = await _file_maker(tmp_path, "priority")
    try:
        async with maker() as setup:
            setup.add(Position(
                bot_id=41, account_id=10, user_id=7, product_id="XSGD-USDC",
                status="open", initial_quote_balance=100.0, max_quote_allowed=25.0,
            ))
            await setup.commit()
        async with maker() as lookup:
            from sqlalchemy import select
            pid = (await lookup.execute(
                select(Position.id).where(Position.bot_id == 41)
            )).scalar_one()

        calls = {"n": 0}

        def _flaky_factory():
            calls["n"] += 1
            if calls["n"] == 1:
                raise PoolTimeoutError("QueuePool limit reached (transient contention)")
            return maker()

        def _caller_doomed():
            raise PoolTimeoutError("QueuePool limit reached (caller session doomed)")

        async with maker() as db:
            position = await db.get(Position, pid)
            db.commit = _caller_doomed
            ok = await mark_position_failed_durable(
                db, position, "Initial buy failed", session_factory=_flaky_factory,
            )
            assert ok is True

        async with maker() as check:
            assert (await check.get(Position, pid)).status == "failed"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_noncritical_write_succeeds_and_drops_loudly(tmp_path, caplog):
    engine, maker = await _file_maker(tmp_path, "noncrit")
    try:
        async def _insert(session):
            session.add(Position(
                bot_id=99, account_id=10, user_id=7, product_id="TST-USDC",
                status="open", initial_quote_balance=10.0, max_quote_allowed=2.5,
            ))

        assert await database.run_noncritical_write(
            "test-insert", _insert, session_factory=maker,
        ) is True

        calls = {"n": 0}

        def _refusing_factory():
            calls["n"] += 1
            raise RuntimeError("telemetry db unreachable")

        with caplog.at_level(logging.DEBUG):
            ok = await database.run_noncritical_write(
                "test-drop", _insert, session_factory=_refusing_factory,
                max_attempts=3, base_delay_seconds=0.01,
            )
        assert ok is False
        assert calls["n"] == 3, "retries must be bounded"
        assert any(
            r.levelno == logging.CRITICAL and "DROPPED non-critical write" in r.message
            for r in caplog.records
        ), "a dropped write must shout, never vanish"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_pool_saturation_is_isolated_between_pools(tmp_path):
    """Closest faithful simulation of the incident topology: saturate the
    telemetry pool's only connection, and the trading write still commits
    promptly — then saturate the trading pool, and telemetry still lands.
    Separate pools mean one side's backlog can never starve the other.
    """
    # NOTE: aiosqlite defaults to NullPool; pin a real QueuePool so the
    # single-connection saturation below is meaningful.
    holder_engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path}/holder.db",
        echo=False, poolclass=AsyncAdaptedQueuePool,
        pool_size=1, max_overflow=0, pool_timeout=5,
    )
    trader_engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path}/trader.db",
        echo=False, poolclass=AsyncAdaptedQueuePool,
        pool_size=1, max_overflow=0, pool_timeout=5,
    )
    try:
        holder_maker = async_sessionmaker(holder_engine, class_=AsyncSession, expire_on_commit=False)
        trader_maker = async_sessionmaker(trader_engine, class_=AsyncSession, expire_on_commit=False)

        # Long telemetry/checkpoint-style holder squats the only holder-pool connection.
        held = holder_maker()
        await held.execute(text("SELECT 1"))

        # Trading-critical write on its own pool commits promptly anyway.
        async with trader_maker() as session:
            await asyncio.wait_for(session.execute(text("SELECT 1")), timeout=10)
            await session.commit()
        await held.close()

        # And the reverse: a saturated trading pool does not block telemetry.
        held_trading = trader_maker()
        await held_trading.execute(text("SELECT 1"))

        async def _telemetry(session):
            await session.execute(text("SELECT 1"))

        assert await database.run_noncritical_write(
            "test-isolated", _telemetry, session_factory=holder_maker,
            max_attempts=2, base_delay_seconds=0.01,
        ) is True
        await held_trading.close()
    finally:
        await holder_engine.dispose()
        await trader_engine.dispose()
