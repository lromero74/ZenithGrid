"""Bounded Coinbase Exchange trade replay for heartbeat-proven stream gaps."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from app.market_stream.models import TradeEvent


COINBASE_EXCHANGE_API_URL = "https://api.exchange.coinbase.com"
DEFAULT_MAX_REPLAY_PAGES = 3
EXCHANGE_TRADES_PAGE_SIZE = 1000


class ExchangeTradeReplayUnavailable(RuntimeError):
    """The Exchange endpoint could not prove a heartbeat gap was fully recovered."""


@dataclass(frozen=True)
class ExchangeTradePage:
    """One reverse-chronological Coinbase Exchange trades page."""

    records: tuple[dict[str, Any], ...]
    after_cursor: str | None


async def fetch_exchange_trade_page(product_id: str, *, after: str | None = None) -> ExchangeTradePage:
    """Fetch one Exchange trades page, using ``cb-after`` to continue toward older trades."""
    params = {"after": after} if after is not None else None
    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.get(
            f"{COINBASE_EXCHANGE_API_URL}/products/{product_id}/trades",
            params=params,
        )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, list) or not all(isinstance(item, dict) for item in payload):
        raise ExchangeTradeReplayUnavailable("Exchange trades response was not a record list")
    cursor = response.headers.get("cb-after")
    return ExchangeTradePage(records=tuple(payload), after_cursor=cursor)


class ExchangeTradeReplay:
    """Prove and convert an exact heartbeat gap into normal pipeline trade events."""

    def __init__(
        self,
        *,
        rest_budget: Any,
        fetch_page: Callable[..., Awaitable[ExchangeTradePage]] = fetch_exchange_trade_page,
        max_pages: int = DEFAULT_MAX_REPLAY_PAGES,
    ) -> None:
        if not isinstance(max_pages, int) or isinstance(max_pages, bool) or max_pages <= 0:
            raise ValueError("Exchange trade replay max_pages must be a positive integer")
        self.rest_budget = rest_budget
        self.fetch_page = fetch_page
        self.max_pages = max_pages

    async def replay_missing_exchange_trades(
        self,
        *,
        product_id: str,
        observed_trade_id: int,
        heartbeat_trade_id: int,
    ) -> tuple[TradeEvent, ...]:
        """Return every missing trade only after proving contiguous Exchange ID coverage."""
        if observed_trade_id < 0 or heartbeat_trade_id <= observed_trade_id:
            raise ValueError("Exchange trade replay requires an increasing non-negative trade ID range")

        # Bound the integer gap before materializing anything: a forwarded trade-ID jump
        # must never allocate O(gap) memory or CPU ahead of the page-limit rejection.
        if heartbeat_trade_id - observed_trade_id > self.max_pages * EXCHANGE_TRADES_PAGE_SIZE:
            raise ExchangeTradeReplayUnavailable("Exchange trade replay exceeds its bounded page limit")
        expected_ids = set(range(observed_trade_id + 1, heartbeat_trade_id + 1))

        records_by_id: dict[int, dict[str, Any]] = {}
        after = None
        previous_page_oldest: int | None = None
        reached_page_limit = True
        for _page_number in range(self.max_pages):
            await self.rest_budget.reserve_request("replay")
            page = await self.fetch_page(product_id, after=after)
            if not page.records:
                reached_page_limit = False
                break
            page_ids = self._page_trade_ids(page.records)
            if previous_page_oldest is not None and page_ids[0] >= previous_page_oldest:
                raise ExchangeTradeReplayUnavailable("Exchange trade replay pagination was not strictly older")
            previous_page_oldest = page_ids[-1]
            for record, trade_id in zip(page.records, page_ids, strict=True):
                if observed_trade_id <= trade_id <= heartbeat_trade_id:
                    if trade_id in records_by_id:
                        raise ExchangeTradeReplayUnavailable("Exchange trade replay returned duplicate trade IDs")
                    records_by_id[trade_id] = record
            if expected_ids.issubset(records_by_id):
                return tuple(
                    self._to_trade_event(product_id, trade_id, records_by_id[trade_id])
                    for trade_id in sorted(expected_ids)
                )
            if page.after_cursor is None:
                reached_page_limit = False
                break
            after = page.after_cursor

        if not reached_page_limit:
            raise ExchangeTradeReplayUnavailable("Exchange trade replay could not prove complete ID coverage")
        raise ExchangeTradeReplayUnavailable("Exchange trade replay reached its bounded page limit")

    @staticmethod
    def _page_trade_ids(records: tuple[dict[str, Any], ...]) -> tuple[int, ...]:
        trade_ids = []
        for record in records:
            try:
                trade_id = int(record["trade_id"])
            except (KeyError, TypeError, ValueError) as exc:
                raise ExchangeTradeReplayUnavailable("Exchange trade record had an invalid trade ID") from exc
            if trade_id < 0:
                raise ExchangeTradeReplayUnavailable("Exchange trade record had a negative trade ID")
            trade_ids.append(trade_id)
        if any(later >= earlier for earlier, later in zip(trade_ids, trade_ids[1:])):
            raise ExchangeTradeReplayUnavailable("Exchange trade page was not strictly reverse chronological")
        return tuple(trade_ids)

    @staticmethod
    def _to_trade_event(product_id: str, trade_id: int, record: dict[str, Any]) -> TradeEvent:
        try:
            event_time = datetime.fromisoformat(str(record["time"]).replace("Z", "+00:00"))
            price = Decimal(str(record["price"]))
            size = Decimal(str(record["size"]))
            side = str(record["side"]).upper()
        except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
            raise ExchangeTradeReplayUnavailable("Exchange trade record was malformed") from exc
        try:
            return TradeEvent(
                product_id=product_id,
                trade_id=str(trade_id),
                price=price,
                size=size,
                side=side,
                event_time=event_time,
                sequence_num=None,
                snapshot=False,
            )
        except ValueError as exc:
            raise ExchangeTradeReplayUnavailable("Exchange trade record failed stream validation") from exc
