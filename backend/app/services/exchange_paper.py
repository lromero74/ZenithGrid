"""Shared helpers for exchange paper-trading detection."""

import asyncio


async def exchange_is_paper(exchange) -> bool:
    """True if the client reports paper trading (sync or async ``is_paper_trading``).

    Handles:
    - missing method → False
    - sync bool method → await-free
    - async method / AsyncMock coroutine → awaited
    """
    if not hasattr(exchange, "is_paper_trading") or not callable(exchange.is_paper_trading):
        return False
    maybe = exchange.is_paper_trading()
    if asyncio.iscoroutine(maybe) or asyncio.isfuture(maybe):
        maybe = await maybe
    return maybe is True
