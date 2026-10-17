"""Pool-exhaustion hardening for the new-position base-order fail-mark.

Covers the 2026-10-01 #5160 gap in
``app.trading_engine.signal_processor.buy_decision._fail_new_position``:
both marking attempts share the caller DB session's fate, so a doomed
session/connection (e.g. pool ``TimeoutError``) leaves the row stuck open.
The last-resort fresh session (``mark_position_failed_fresh_session``)
must land the mark anyway — and never raise.

Also guards the HARD-NO-GO class: the DCA order-SIZE path
(``buy_executor._validate_and_reject`` with ``commit_on_error=True``)
runs on an EXISTING OPEN position and must NEVER set status.
"""
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import Position
from app.trading_engine.buy_executor import _validate_and_reject
from app.trading_engine.signal_processor.buy_decision import (
    _fail_new_position,
    mark_position_failed_fresh_session,
)


def _pool_timed_out(*args, **kwargs):
    raise PoolTimeoutError("QueuePool limit of size 5 overflow 10 reached")


class _ExhaustedSession:
    """Fresh-session stand-in whose pool is also exhausted."""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def commit(self):
        _pool_timed_out()

    async def rollback(self):
        return None


@pytest.mark.asyncio
async def test_dca_size_rejection_never_touches_status(db_session):
    """DCA size rejection records error text but leaves status open."""
    position = Position(status="open")
    db_session.add(position)
    await db_session.flush()
    bot = MagicMock(id=41)
    exchange = MagicMock()

    with patch(
        "app.trading_engine.buy_executor.validate_order_size",
        AsyncMock(return_value=(False, "Order size too small")),
    ):
        with pytest.raises(ValueError, match="Order size too small"):
            await _validate_and_reject(
                db=db_session,
                bot=bot,
                product_id="XSGD-USDC",
                position=position,
                quote_amount=0.01,
                current_price=1.0,
                trade_type="dca",
                commit_on_error=True,
                exchange=exchange,
            )

    await db_session.refresh(position)
    assert position.status == "open"
    assert position.last_error_message == "Order size too small"
    assert position.last_error_timestamp is not None


@pytest.mark.asyncio
async def test_doomed_caller_session_fails_over_to_fresh_session(
    async_engine, db_session
):
    """PoolTimeoutError on the caller session still lands failed+closed_at."""
    position = Position(status="open")
    db_session.add(position)
    await db_session.flush()
    await db_session.commit()
    pid = position.id
    db_session.expunge_all()

    doomed = AsyncMock()
    doomed.commit.side_effect = _pool_timed_out
    doomed.add = MagicMock()  # sync on a real AsyncSession
    real_factory = async_sessionmaker(
        async_engine, class_=AsyncSession, expire_on_commit=False
    )
    stub = SimpleNamespace(id=pid, status="open")

    await _fail_new_position(
        doomed, stub, "Initial buy failed: pool exhausted",
        session_factory=real_factory,
    )

    async with real_factory() as check:
        row = await check.get(Position, pid)
        assert row.status == "failed"
        assert row.closed_at is not None
        assert row.last_error_message == "Initial buy failed: pool exhausted"


@pytest.mark.asyncio
async def test_persistent_exhaustion_never_raises_and_logs_critical(caplog):
    """TimeoutError everywhere: no raise, CRITICAL logged."""
    doomed = AsyncMock()
    doomed.commit.side_effect = _pool_timed_out
    doomed.add = MagicMock()  # sync on a real AsyncSession
    stub = SimpleNamespace(id=999999, status="open")

    with caplog.at_level(logging.CRITICAL, logger="app.trading_engine.signal_processor.buy_decision"):
        await _fail_new_position(
            doomed, stub, "Initial buy failed: pool exhausted",
            session_factory=_ExhaustedSession,
        )

    assert any(
        r.levelno >= logging.CRITICAL for r in caplog.records
    ), "expected a CRITICAL log when the fresh-session resort also fails"


@pytest.mark.asyncio
async def test_fresh_session_helper_never_raises_when_factory_dead(caplog):
    """Direct helper call with a dead factory returns False, never raises."""
    with caplog.at_level(logging.CRITICAL):
        ok = await mark_position_failed_fresh_session(
            999999, "boom", session_factory=_ExhaustedSession
        )
    assert ok is False
