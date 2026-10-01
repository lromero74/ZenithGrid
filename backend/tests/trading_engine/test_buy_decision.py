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


def _restricted_hold_ctx():
    """Minimal TradeContext for a new-position market buy on a spot bot."""
    from app.trading_engine.trade_context import TradeContext

    exchange = MagicMock()
    exchange.get_btc_usd_price = AsyncMock(return_value=100_000.0)
    bot = SimpleNamespace(
        id=7,
        account_id=41,
        user_id=1,
        market_type="spot",
        strategy_config={},
        account=SimpleNamespace(exchange="coinbase"),
    )
    return TradeContext(
        db=AsyncMock(),
        exchange=exchange,
        trading_client=MagicMock(),
        bot=bot,
        product_id="XSGD-USDC",
        current_price=1.0,
        strategy=None,
        entry_authorization=None,
    )


def _quiet_prevalidates(monkeypatch):
    """Stub the holds that run before the restricted-pair guard."""
    monkeypatch.setattr(buy_decision, "_prevalidate_buy_order", AsyncMock(return_value=None))
    monkeypatch.setattr(buy_decision, "_verify_buy_balance_toctou", AsyncMock(return_value=None))
    monkeypatch.setattr(
        buy_decision, "_prevalidate_new_entry_slippage", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(buy_decision, "venue_for_bot", AsyncMock(return_value="coinbase"))


class TestRestrictedPairHold:
    """A wound-down book holds the buy BEFORE any position row is created."""

    @pytest.mark.asyncio
    async def test_limit_only_book_holds_with_no_position_row(self, monkeypatch):
        _quiet_prevalidates(monkeypatch)
        monkeypatch.setattr(
            buy_decision,
            "check_pair_tradable",
            AsyncMock(return_value="Pair XSGD-USDC is limit_only on Coinbase (no market orders)"),
        )
        create_position = AsyncMock()
        monkeypatch.setattr(buy_decision, "_create_position_for_buy", create_position)
        dispatch = AsyncMock()
        monkeypatch.setattr(buy_decision, "_dispatch_buy_order", dispatch)

        result = await buy_decision._execute_buy_trade(
            _restricted_hold_ctx(), None, 1.0, 100.0, {"direction": "long"},
            None, "test signal",
        )

        assert result["action"] == "hold"
        assert "limit_only" in result["reason"]
        # No position row, no order dispatch, no failed deal row.
        create_position.assert_not_awaited()
        dispatch.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_healthy_book_proceeds_to_position_creation(self, monkeypatch):
        _quiet_prevalidates(monkeypatch)
        monkeypatch.setattr(buy_decision, "check_pair_tradable", AsyncMock(return_value=None))
        position = MagicMock(id=99)
        monkeypatch.setattr(
            buy_decision, "_create_position_for_buy", AsyncMock(return_value=position)
        )
        trade = MagicMock(id=5)
        monkeypatch.setattr(
            buy_decision, "_dispatch_buy_order", AsyncMock(return_value=(trade, position, None))
        )
        monkeypatch.setattr(buy_decision, "_record_signal", AsyncMock(return_value=None))

        result = await buy_decision._execute_buy_trade(
            _restricted_hold_ctx(), None, 1.0, 100.0, {"direction": "long"},
            None, "test signal",
        )

        assert result["action"] == "buy"

    @pytest.mark.asyncio
    async def test_hold_takes_no_entry_lease(self, monkeypatch):
        # The guard runs BEFORE entry authorization: a hold must never take
        # (and leak) a stream entry lease. Regression: the first placement
        # held AFTER authorize()/start_renewal() with no release.
        _quiet_prevalidates(monkeypatch)
        monkeypatch.setattr(
            buy_decision,
            "check_pair_tradable",
            AsyncMock(return_value="Pair XSGD-USDC is limit_only on Coinbase (no market orders)"),
        )
        create_position = AsyncMock()
        monkeypatch.setattr(buy_decision, "_create_position_for_buy", create_position)
        entry_authorization = AsyncMock()

        ctx = _restricted_hold_ctx()
        ctx.entry_authorization = entry_authorization
        result = await buy_decision._execute_buy_trade(
            ctx, None, 1.0, 100.0, {"direction": "long"},
            None, "test signal",
        )

        assert result["action"] == "hold"
        entry_authorization.authorize.assert_not_awaited()
        entry_authorization.start_renewal.assert_not_called()
        create_position.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_limit_execution_bots_skip_the_guard(self, monkeypatch):
        # Limit orders still fill on limit-only books — never hold them.
        _quiet_prevalidates(monkeypatch)
        check = AsyncMock(return_value=None)
        monkeypatch.setattr(buy_decision, "check_pair_tradable", check)
        position = MagicMock(id=99)
        monkeypatch.setattr(
            buy_decision, "_create_position_for_buy", AsyncMock(return_value=position)
        )
        monkeypatch.setattr(
            buy_decision,
            "_dispatch_buy_order",
            AsyncMock(return_value=(None, position, None)),
        )
        monkeypatch.setattr(buy_decision, "_record_signal", AsyncMock(return_value=None))

        ctx = _restricted_hold_ctx()
        ctx.bot.strategy_config = {"base_execution_type": "limit"}

        await buy_decision._execute_buy_trade(
            ctx, None, 1.0, 100.0, {"direction": "long"}, None, "test signal",
        )
        check.assert_not_awaited()


class TestDcaRestrictedPairHold:
    """Safety-order (DCA) market buys on a wound-down book hold too.

    The pre-trade guard only sees new positions; an existing position in a
    limit-only pair would otherwise retry a rejected market DCA every cycle.
    """

    @pytest.mark.asyncio
    async def test_restricted_book_holds_dca_without_order(self, monkeypatch):
        monkeypatch.setattr(buy_decision, "venue_for_bot", AsyncMock(return_value="coinbase"))
        monkeypatch.setattr(
            buy_decision,
            "check_pair_tradable",
            AsyncMock(return_value="Pair XSGD-USDC is limit_only on Coinbase (no market orders)"),
        )
        submit = AsyncMock()
        monkeypatch.setattr(buy_decision, "execute_buy", submit)

        ctx = _restricted_hold_ctx()
        ctx.bot.strategy_config = {"dca_execution_type": "market"}
        position = MagicMock(id=77)
        trade, kept_position, early_result = await buy_decision._dispatch_buy_order(
            ctx, position, 1.0, {"direction": "long"}, "dca reason",
            trade_type="dca", is_new_position=False, is_short=False,
        )

        assert trade is None
        assert kept_position is position
        assert early_result is not None
        assert early_result["action"] == "hold"
        assert "limit_only" in early_result["reason"]
        submit.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_healthy_book_submits_dca(self, monkeypatch):
        monkeypatch.setattr(buy_decision, "venue_for_bot", AsyncMock(return_value="coinbase"))
        monkeypatch.setattr(buy_decision, "check_pair_tradable", AsyncMock(return_value=None))
        trade = MagicMock(id=8)
        submit = AsyncMock(return_value=trade)
        monkeypatch.setattr(buy_decision, "execute_buy", submit)

        ctx = _restricted_hold_ctx()
        ctx.bot.strategy_config = {"dca_execution_type": "market"}
        position = MagicMock(id=77)
        trade_out, _, early_result = await buy_decision._dispatch_buy_order(
            ctx, position, 1.0, {"direction": "long"}, "dca reason",
            trade_type="dca", is_new_position=False, is_short=False,
        )

        assert early_result is None
        assert trade_out is trade
        submit.assert_awaited_once()
