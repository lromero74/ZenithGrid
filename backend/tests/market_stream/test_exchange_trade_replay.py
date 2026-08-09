from unittest.mock import AsyncMock

import pytest

from app.market_stream.exchange_trade_replay import (
    ExchangeTradePage,
    ExchangeTradeReplay,
    ExchangeTradeReplayUnavailable,
)


def _record(trade_id: int) -> dict[str, str | int]:
    return {
        "trade_id": trade_id,
        "price": "100.25",
        "size": "0.5",
        "side": "buy",
        "time": "2026-08-09T14:00:00.123456Z",
    }


@pytest.mark.asyncio
async def test_replay_returns_exact_missing_exchange_trades_in_chronological_order():
    fetch_page = AsyncMock(return_value=ExchangeTradePage(
        records=(_record(103), _record(102), _record(101), _record(100)),
        after_cursor="99",
    ))
    budget = AsyncMock()
    replay = ExchangeTradeReplay(fetch_page=fetch_page, rest_budget=budget)

    trades = await replay.replay_missing_exchange_trades(
        product_id="BTC-USD",
        observed_trade_id=100,
        heartbeat_trade_id=103,
    )

    assert [trade.trade_id for trade in trades] == ["101", "102", "103"]
    assert [trade.side for trade in trades] == ["BUY", "BUY", "BUY"]
    assert all(trade.snapshot is False for trade in trades)
    assert all(trade.event_time.tzinfo is not None for trade in trades)
    budget.reserve_request.assert_awaited_once_with("replay")


@pytest.mark.asyncio
async def test_replay_paginates_until_it_proves_the_observed_anchor_and_target():
    fetch_page = AsyncMock(side_effect=[
        ExchangeTradePage(records=(_record(105), _record(104), _record(103)), after_cursor="102"),
        ExchangeTradePage(records=(_record(102), _record(101), _record(100)), after_cursor="99"),
    ])
    replay = ExchangeTradeReplay(fetch_page=fetch_page, rest_budget=AsyncMock())

    trades = await replay.replay_missing_exchange_trades(
        product_id="BTC-USD",
        observed_trade_id=100,
        heartbeat_trade_id=105,
    )

    assert [trade.trade_id for trade in trades] == ["101", "102", "103", "104", "105"]
    assert fetch_page.await_args_list[0].kwargs["after"] is None
    assert fetch_page.await_args_list[1].kwargs["after"] == "102"


@pytest.mark.asyncio
async def test_replay_fails_closed_when_the_endpoint_cannot_prove_full_id_coverage():
    replay = ExchangeTradeReplay(
        fetch_page=AsyncMock(side_effect=[
            ExchangeTradePage(records=(_record(103), _record(101), _record(100)), after_cursor="99"),
            ExchangeTradePage(records=(), after_cursor=None),
        ]),
        rest_budget=AsyncMock(),
    )

    with pytest.raises(ExchangeTradeReplayUnavailable, match="coverage"):
        await replay.replay_missing_exchange_trades(
            product_id="BTC-USD",
            observed_trade_id=100,
            heartbeat_trade_id=103,
        )


@pytest.mark.asyncio
async def test_replay_stops_after_its_bounded_page_limit():
    replay = ExchangeTradeReplay(
        fetch_page=AsyncMock(side_effect=[
            ExchangeTradePage(records=(_record(103),), after_cursor="102"),
            ExchangeTradePage(records=(_record(102),), after_cursor="101"),
        ]),
        rest_budget=AsyncMock(),
        max_pages=2,
    )

    with pytest.raises(ExchangeTradeReplayUnavailable, match="page limit"):
        await replay.replay_missing_exchange_trades(
            product_id="BTC-USD",
            observed_trade_id=100,
            heartbeat_trade_id=103,
        )
