"""Trading-pair availability filtering.

DB helper used by the monitor to determine which products are currently listed.
"""

from sqlalchemy.ext.asyncio import AsyncSession


async def get_cached_available_trading_products(_db: AsyncSession) -> set[str] | None:
    """Return the monitor's in-memory product snapshot without fetching Coinbase."""
    from app.services.monitors.delisted_pair_monitor import trading_pair_monitor

    cached = getattr(trading_pair_monitor, "_available_products", set()) or set()
    return set(cached) if cached else None


async def get_available_trading_products(db: AsyncSession) -> set[str]:
    """Return currently listed products, using the delisted-pair monitor cache."""
    from app.services.monitors.delisted_pair_monitor import trading_pair_monitor

    cached = await get_cached_available_trading_products(db)
    if cached:
        return cached
    return await trading_pair_monitor.get_available_products(db)
