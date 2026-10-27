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


# ── Resource bound: reject an oversize gap before any allocation, permit or fetch ──

def _capacity():
    from app.market_stream import exchange_trade_replay as module

    return module.DEFAULT_MAX_REPLAY_PAGES * module.EXCHANGE_TRADES_PAGE_SIZE


@pytest.mark.asyncio
async def test_oversize_gap_is_rejected_before_any_set_is_built(monkeypatch):
    """Regression (codex #7634): the expected-ID set was built before the size check,
    so a huge forwarded trade-ID jump allocated O(gap) memory before the first await."""
    from app.market_stream import exchange_trade_replay as module

    def trap(*_args, **_kwargs):
        raise AssertionError("expected-ID set materialized for an oversize gap")

    monkeypatch.setattr(module, "set", trap, raising=False)
    fetch_page = AsyncMock()
    budget = AsyncMock()
    replay = ExchangeTradeReplay(fetch_page=fetch_page, rest_budget=budget)

    with pytest.raises(ExchangeTradeReplayUnavailable, match="page limit"):
        await replay.replay_missing_exchange_trades(
            product_id="BTC-USD", observed_trade_id=0, heartbeat_trade_id=10**12,
        )

    budget.reserve_request.assert_not_awaited()
    fetch_page.assert_not_awaited()


@pytest.mark.asyncio
async def test_gap_one_over_capacity_is_rejected_without_a_permit_or_fetch():
    fetch_page = AsyncMock()
    budget = AsyncMock()
    replay = ExchangeTradeReplay(fetch_page=fetch_page, rest_budget=budget)
    observed = 100

    with pytest.raises(ExchangeTradeReplayUnavailable, match="page limit"):
        await replay.replay_missing_exchange_trades(
            product_id="BTC-USD", observed_trade_id=observed, heartbeat_trade_id=observed + _capacity() + 1,
        )

    budget.reserve_request.assert_not_awaited()
    fetch_page.assert_not_awaited()


@pytest.mark.asyncio
async def test_gap_exactly_at_capacity_is_accepted_and_reaches_the_fetch():
    """Boundary: gap == capacity is in bound, so the replay proceeds to fetch (and then
    fails coverage on an empty endpoint, not on the size bound)."""
    fetch_page = AsyncMock(return_value=ExchangeTradePage(records=(), after_cursor=None))
    budget = AsyncMock()
    replay = ExchangeTradeReplay(fetch_page=fetch_page, rest_budget=budget)
    observed = 100

    with pytest.raises(ExchangeTradeReplayUnavailable, match="complete ID coverage"):
        await replay.replay_missing_exchange_trades(
            product_id="BTC-USD", observed_trade_id=observed, heartbeat_trade_id=observed + _capacity(),
        )

    budget.reserve_request.assert_awaited_once_with("replay")
    fetch_page.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("observed,heartbeat", [(100, 100), (100, 99)])
async def test_zero_or_negative_gap_still_raises_value_error(observed, heartbeat):
    replay = ExchangeTradeReplay(fetch_page=AsyncMock(), rest_budget=AsyncMock())
    with pytest.raises(ValueError, match="increasing"):
        await replay.replay_missing_exchange_trades(
            product_id="BTC-USD", observed_trade_id=observed, heartbeat_trade_id=heartbeat,
        )
