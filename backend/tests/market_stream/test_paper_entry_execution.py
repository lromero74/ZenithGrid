import json
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.exchange_clients.paper_trading_client import PaperTradingClient
from app.exchange_clients.trading_client import TradingClient
from app.market_stream.entry_authorizer import (
    EntryAuthorizationOutcome,
    FinalEntryAuthorizer,
    build_rest_entry_authorization_session,
)
from app.market_stream.execution_fence import ExecutionDecision
from app.models import Account, Bot, Position, User
from app.trading_engine.buy_executor import execute_buy


@pytest.mark.asyncio
async def test_real_paper_client_completes_real_redis_authorization_after_booking(
    db_session,
    real_market_stream_redis,
):
    owner = User(email="paper-entry-auth@example.com", hashed_password="x", is_active=True)
    db_session.add(owner)
    await db_session.flush()
    account = Account(
        user_id=owner.id,
        name="Authorized paper",
        type="cex",
        exchange="coinbase",
        is_active=True,
        is_paper_trading=True,
        paper_balances=json.dumps({"USD": 1000.0, "BTC": 0.0, "ETH": 0.0}),
    )
    db_session.add(account)
    await db_session.flush()
    bot = Bot(
        user_id=owner.id,
        account_id=account.id,
        name="Paper authorization",
        strategy_type="indicator_based",
        strategy_config={"base_execution_type": "market"},
        is_active=True,
    )
    db_session.add(bot)
    await db_session.flush()
    position = Position(
        user_id=owner.id,
        account_id=account.id,
        bot_id=bot.id,
        product_id="BTC-USD",
        status="open",
        strategy_config_snapshot={"base_execution_type": "market"},
        total_quote_spent=0.0,
        total_base_acquired=0.0,
        user_deal_number=1,
        user_attempt_number=1,
    )
    db_session.add(position)
    await db_session.flush()

    real_client = MagicMock()
    real_client.get_current_price = AsyncMock(return_value=50_000.0)
    paper = PaperTradingClient(account, real_client=real_client)
    candle_start = int(time.time()) // 300 * 300 - 300
    decision = ExecutionDecision(
        account.id,
        bot.id,
        owner.id,
        "BTC-USD",
        "FIVE_MINUTE",
        candle_start,
        "base_order",
    )
    authorizer = FinalEntryAuthorizer(real_market_stream_redis)
    session = build_rest_entry_authorization_session(authorizer, paper, decision)
    assert await session.authorize() is EntryAuthorizationOutcome.ACQUIRED
    session.start_renewal()

    shutdown = MagicMock(is_shutting_down=False)
    shutdown.increment_in_flight = AsyncMock()
    shutdown.decrement_in_flight = AsyncMock()
    with (
        paper.use_db_session(db_session),
        patch("app.trading_engine.buy_executor.shutdown_manager", shutdown),
        patch(
            "app.trading_engine.buy_executor.validate_order_size",
            new_callable=AsyncMock,
            return_value=(True, None),
        ),
        patch("app.trading_engine.fill_reconciler.get_base_precision", return_value=8),
        patch("app.trading_engine.buy_executor.broadcast_backend", new_callable=AsyncMock),
        patch("app.trading_engine.buy_executor.log_order_to_history", new_callable=AsyncMock),
    ):
        trade = await execute_buy(
            db=db_session,
            exchange=paper,
            trading_client=TradingClient(paper),
            bot=bot,
            product_id="BTC-USD",
            position=position,
            quote_amount=100.0,
            current_price=50_000.0,
            trade_type="initial",
            entry_authorization=session,
        )

    assert trade.order_id == f"paper-{decision.stable_order_identity}"
    assert position.total_quote_spent == pytest.approx(100.0)
    assert paper.balances["USD"] == pytest.approx(900.0)
    assert await authorizer.authorize(session.request) is EntryAuthorizationOutcome.COMPLETED
