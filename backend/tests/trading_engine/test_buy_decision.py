"""Tests for buy-side signal decision helpers."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.trading_engine.signal_processor import buy_decision


@pytest.mark.asyncio
async def test_sqlite_live_position_checkpoint_commits_before_order(monkeypatch):
    """SQLite live orders release the write transaction before exchange I/O."""
    db = AsyncMock()
    exchange = MagicMock()
    exchange.is_paper_trading.return_value = False
    position = MagicMock(id=123)
    monkeypatch.setattr(buy_decision, "settings", SimpleNamespace(is_postgres=False))

    await buy_decision._commit_sqlite_live_position_before_order(db, exchange, position)

    db.commit.assert_awaited_once()
    db.refresh.assert_awaited_once_with(position)


@pytest.mark.asyncio
async def test_sqlite_paper_position_checkpoint_stays_atomic(monkeypatch):
    """Paper orders keep the existing atomic paper balance transaction."""
    db = AsyncMock()
    exchange = MagicMock()
    exchange.is_paper_trading.return_value = True
    position = MagicMock(id=123)
    monkeypatch.setattr(buy_decision, "settings", SimpleNamespace(is_postgres=False))

    await buy_decision._commit_sqlite_live_position_before_order(db, exchange, position)

    db.commit.assert_not_awaited()
    db.refresh.assert_not_awaited()


@pytest.mark.asyncio
async def test_sqlite_live_checkpoint_handles_async_is_paper_trading(monkeypatch):
    """An ASYNC is_paper_trading(False) must still take the live path.

    Regression: the old sync check treated the unawaited coroutine as truthy
    and silently skipped the live checkpoint (paper path)."""
    db = AsyncMock()
    exchange = MagicMock()
    exchange.is_paper_trading = AsyncMock(return_value=False)
    position = MagicMock(id=123)
    monkeypatch.setattr(buy_decision, "settings", SimpleNamespace(is_postgres=False))

    await buy_decision._commit_sqlite_live_position_before_order(db, exchange, position)

    db.commit.assert_awaited_once()
    db.refresh.assert_awaited_once_with(position)


@pytest.mark.asyncio
async def test_postgres_live_position_checkpoint_is_not_needed(monkeypatch):
    """Postgres can keep the transaction open without SQLite's single-writer lane."""
    db = AsyncMock()
    exchange = MagicMock()
    exchange.is_paper_trading.return_value = False
    position = MagicMock(id=123)
    monkeypatch.setattr(buy_decision, "settings", SimpleNamespace(is_postgres=True))

    await buy_decision._commit_sqlite_live_position_before_order(db, exchange, position)

    db.commit.assert_not_awaited()
    db.refresh.assert_not_awaited()
