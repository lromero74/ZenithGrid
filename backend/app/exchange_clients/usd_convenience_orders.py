"""
Shared implementation of the USD/ETH convenience order helpers.

Four convenience methods used to be pasted byte-for-byte into
``ByBitAdapter``, ``MT5BridgeClient`` and ``PropGuardClient``. Byte-identical
copies still drift silently, and these helpers place REAL live orders, so the
bodies now live here once. Each client keeps its public method (they are called
from ``trading_client.py``, ``rebalance_monitor.py`` and
``auto_buy_monitor.py``) as a thin delegation to the matching function below.

Each helper is a plain ``async`` function whose first argument is the client.
Calling it with ``self`` means ``client.create_market_order`` is resolved by
normal dynamic dispatch — which is deliberate and load-bearing for
``PropGuardClient``: the shared helper calls ``client.create_market_order``,
NOT ``client._inner.create_market_order``, so the prop guard's pre-flight block
and volatility adjustment still run on every one of these orders. See
``backend/tests/exchange_clients/test_usd_convenience_orders_parity.py``.
"""

from typing import Any, Dict

__all__ = [
    "buy_eth_with_btc",
    "sell_eth_for_btc",
    "buy_with_usd",
    "sell_for_usd",
    "SHARED_CONVENIENCE_METHODS",
]


async def buy_eth_with_btc(
    client: Any, btc_amount: float, product_id: str = "ETH-BTC"
) -> Dict[str, Any]:
    """Buy ETH with a BTC-denominated quote amount."""
    return await client.create_market_order(
        product_id=product_id,
        side="BUY",
        funds=str(btc_amount),
    )


async def sell_eth_for_btc(
    client: Any, eth_amount: float, product_id: str = "ETH-BTC"
) -> Dict[str, Any]:
    """Sell ETH for BTC, sized in base units."""
    return await client.create_market_order(
        product_id=product_id,
        side="SELL",
        size=str(eth_amount),
    )


async def buy_with_usd(
    client: Any, usd_amount: float, product_id: str
) -> Dict[str, Any]:
    """Buy with a USD-denominated quote amount."""
    return await client.create_market_order(
        product_id=product_id,
        side="BUY",
        funds=str(usd_amount),
    )


async def sell_for_usd(
    client: Any, base_amount: float, product_id: str
) -> Dict[str, Any]:
    """Sell a USD-quoted pair, sized in base units."""
    return await client.create_market_order(
        product_id=product_id,
        side="SELL",
        size=str(base_amount),
    )


#: Name -> helper, used by the parity test to pin the single-source invariant.
SHARED_CONVENIENCE_METHODS = {
    "buy_eth_with_btc": buy_eth_with_btc,
    "sell_eth_for_btc": sell_eth_for_btc,
    "buy_with_usd": buy_with_usd,
    "sell_for_usd": sell_for_usd,
}
