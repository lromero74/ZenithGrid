"""Non-critical-pool migration tests for indicator evaluation logging.

log_indicator_evaluation acquires its own session (session_maker fallback) for
loss-tolerant telemetry, so it must route through app.database.run_noncritical_write:
identical rows when healthy; pool exhaustion -> loud CRITICAL drop returning None,
never raising, never blocking the caller with the exception.
"""

import asyncio
import logging
from contextlib import asynccontextmanager
from unittest.mock import patch

from sqlalchemy import select

from app.models import Account, Bot, IndicatorLog, User
from app.services import indicator_log_service as ils
from app.services.indicator_log_service import log_indicator_evaluation


def _mock_session_maker(db_session):
    """Yield the test db_session without managing its transaction."""

    @asynccontextmanager
    async def _maker():
        yield db_session

    return _maker


async def _create_bot(db_session, name="NoncritBot"):
    user = User(email=f"{name}@test.com", hashed_password="hash", is_active=True)
    db_session.add(user)
    await db_session.flush()
    account = Account(user_id=user.id, name="Acct", type="cex", is_active=True)
    db_session.add(account)
    await db_session.flush()
    bot = Bot(
        user_id=user.id, account_id=account.id, name=name,
        strategy_type="indicator_based", strategy_config={}, is_active=True,
    )
    db_session.add(bot)
    await db_session.flush()
    return bot


def _detail():
    return [{"type": "RSI", "timeframe": "1h", "operator": "<", "threshold": 30, "actual_value": 25, "result": True}]


class TestNoncriticalRouting:
    async def test_session_acquiring_write_routes_through_run_noncritical_write(self, db_session):
        """The isolated eval-log write must go through run_noncritical_write, not a raw pool session."""
        bot = await _create_bot(db_session)
        calls = []
        real = ils.run_noncritical_write

        async def recording(name, fn, **kwargs):
            calls.append((name, kwargs.get("session_factory")))
            return await real(name, fn, **kwargs)

        maker = _mock_session_maker(db_session)
        with patch.object(ils, "run_noncritical_write", side_effect=recording, create=True):
            result = await log_indicator_evaluation(
                db=db_session, bot_id=bot.id, product_id="ETH-BTC", phase="base_order",
                conditions_met=True, conditions_detail=_detail(), indicators_snapshot={"rsi_1h": 25.0},
                current_price=0.05, session_maker=maker,
            )
        assert result is not None
        assert len(calls) == 1
        assert calls[0][0] == "indicator-log"
        assert calls[0][1] is maker

    async def test_identical_rows_when_healthy(self, db_session):
        """Row written via the pool helper carries every field, unchanged."""
        bot = await _create_bot(db_session, name="HealthyBot")
        result = await log_indicator_evaluation(
            db=db_session, bot_id=bot.id, product_id="ETH-BTC", phase="base_order",
            conditions_met=True, conditions_detail=_detail(), indicators_snapshot={"rsi_1h": 25.0},
            current_price=0.05, evaluation_engine="stream", session_maker=_mock_session_maker(db_session),
        )
        await db_session.flush()
        assert result is not None
        rows = list((await db_session.execute(select(IndicatorLog).where(IndicatorLog.bot_id == bot.id))).scalars())
        assert len(rows) == 1
        row = rows[0]
        assert row.product_id == "ETH-BTC"
        assert row.phase == "base_order"
        assert row.conditions_met is True
        assert row.conditions_detail == _detail()
        assert row.indicators_snapshot == {"rsi_1h": 25.0}
        assert row.current_price == 0.05
        assert row.evaluation_engine == "stream"

    async def test_exhaustion_drops_loud_without_raising(self, db_session, monkeypatch, caplog):
        """Saturated pool -> CRITICAL 'DROPPED non-critical write', None returned, never raises."""
        async def _no_sleep(_delay):
            return None

        monkeypatch.setattr(asyncio, "sleep", _no_sleep)

        def exhausted():
            raise TimeoutError("QueuePool exhausted")

        with caplog.at_level(logging.CRITICAL, logger="app.database"):
            result = await log_indicator_evaluation(
                db=db_session, bot_id=1, product_id="ETH-BTC", phase="base_order",
                conditions_met=True, conditions_detail=_detail(), session_maker=exhausted,
            )
        assert result is None
        assert any(
            "DROPPED non-critical write" in r.getMessage() and "indicator-log" in r.getMessage()
            for r in caplog.records if r.levelno == logging.CRITICAL
        ), "exhaustion must log CRITICAL 'DROPPED non-critical write indicator-log'"
