"""
Parity tests for the shared USD convenience order helpers.

These four convenience methods place REAL live orders, so their bodies must
exist in exactly one place. Historically they were pasted byte-for-byte into
ByBitAdapter, MT5BridgeClient and PropGuardClient; identical bodies still
drift silently, so the invariant is now pinned by test:

  1. there is ONE shared implementation, in
     ``app.exchange_clients.usd_convenience_orders``;
  2. all three clients' public methods delegate to it and produce byte-identical
     ``create_market_order`` arguments;
  3. ``PropGuardClient`` routes through its OWN guarded ``create_market_order``
     (never straight to ``self._inner``), so unifying the helpers cannot
     silently bypass the prop-firm pre-flight block.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.exchange_clients.usd_convenience_orders import (
    SHARED_CONVENIENCE_METHODS,
    buy_eth_with_btc,
    buy_with_usd,
    sell_eth_for_btc,
    sell_for_usd,
)


# ==========================================================
# Fixtures / helpers
# ==========================================================


def _spy_client():
    """Minimal client that records create_market_order calls."""
    client = MagicMock()
    client.create_market_order = AsyncMock(
        return_value={"success": True, "order_id": "spy-1"}
    )
    return client


def _make_prop_guard(inner=None):
    """Build a PropGuardClient with a mocked inner client and no guard trips."""
    from app.exchange_clients.prop_guard import PropGuardClient

    if inner is None:
        inner = _spy_client()
    guard = PropGuardClient.__new__(PropGuardClient)
    guard._inner = inner
    guard._account_id = 4242
    guard._daily_dd_limit = 5.0
    guard._total_dd_limit = 10.0
    guard._initial_deposit = 100_000.0
    guard._max_daily_trades = 50
    guard._trade_count = 0
    guard._vol_reduction = 0.5
    return guard


def _make_bybit():
    from app.exchange_clients.bybit_adapter import ByBitAdapter

    adapter = ByBitAdapter.__new__(ByBitAdapter)
    adapter._client = AsyncMock()
    adapter._position_mode = "one_way"
    adapter._balance_cache = None
    return adapter


def _make_mt5():
    from app.exchange_clients.mt5_bridge_client import MT5BridgeClient

    client = MT5BridgeClient.__new__(MT5BridgeClient)
    client.create_market_order = AsyncMock(
        return_value={"success": True, "order_id": "mt5-1"}
    )
    return client


# (method name, positional args, expected create_market_order kwargs)
# Pinned against the ACTUAL pre-refactor bodies of all three clients.
CASES = [
    (
        "buy_eth_with_btc",
        (0.5, "ETH-BTC"),
        {"product_id": "ETH-BTC", "side": "BUY", "funds": "0.5"},
    ),
    (
        "sell_eth_for_btc",
        (2.25, "ETH-BTC"),
        {"product_id": "ETH-BTC", "side": "SELL", "size": "2.25"},
    ),
    (
        "buy_with_usd",
        (100.0, "BTC-USD"),
        {"product_id": "BTC-USD", "side": "BUY", "funds": "100.0"},
    ),
    (
        "sell_for_usd",
        (0.125, "BTC-USD"),
        {"product_id": "BTC-USD", "side": "SELL", "size": "0.125"},
    ),
]

SHARED_BY_NAME = {
    "buy_eth_with_btc": buy_eth_with_btc,
    "sell_eth_for_btc": sell_eth_for_btc,
    "buy_with_usd": buy_with_usd,
    "sell_for_usd": sell_for_usd,
}


# ==========================================================
# 1. The shared implementation exists and is the only copy
# ==========================================================


def test_shared_module_exposes_exactly_the_four_helpers():
    assert set(SHARED_CONVENIENCE_METHODS) == {
        "buy_eth_with_btc",
        "sell_eth_for_btc",
        "buy_with_usd",
        "sell_for_usd",
    }


def test_no_client_module_still_defines_the_bodies_itself():
    """No client may re-implement a convenience body; all must delegate."""
    from app.exchange_clients import (
        bybit_adapter,
        mt5_bridge_client,
        prop_guard,
    )

    for mod in (bybit_adapter, mt5_bridge_client, prop_guard):
        for name in SHARED_CONVENIENCE_METHODS:
            fn = getattr(mod, name, None)
            assert fn is not None, f"{mod.__name__} must still expose {name}"
            assert (
                fn is SHARED_BY_NAME[name]
            ), (
                f"{mod.__name__}.{name} must be the shared helper, not a "
                f"per-module copy"
            )


# ==========================================================
# 2. Parity: all three clients behave identically to the shared helper
# ==========================================================


@pytest.mark.parametrize("name,args,expected", CASES, ids=[c[0] for c in CASES])
@pytest.mark.asyncio
async def test_client_matches_shared_helper(name, args, expected):
    """Every client's public method == the shared helper's behavior."""
    bybit, mt5, guard_inner = _make_bybit(), _make_mt5(), _spy_client()
    guard = _make_prop_guard(guard_inner)

    bybit.create_market_order = AsyncMock(return_value={"ok": "bybit"})
    mt5.create_market_order = AsyncMock(return_value={"ok": "mt5"})
    # Spy on the guard's OWN create_market_order so we can assert the exact
    # arguments the shared helper passes, with pre-flight and volatility
    # adjustment short-circuited (covered separately below).
    guard.create_market_order = AsyncMock(return_value={"ok": "guard"})
    guard_inner.create_market_order = AsyncMock(return_value={"ok": "inner"})

    # The shared implementation, on a bare spy client.
    spy = _spy_client()
    shared_result = await SHARED_BY_NAME[name](spy, *args)
    assert spy.create_market_order.await_args.kwargs == expected
    assert shared_result == {"success": True, "order_id": "spy-1"}

    for label, client in (("bybit", bybit), ("mt5", mt5), ("prop_guard", guard)):
        result = await getattr(client, name)(*args)
        target = client.create_market_order
        assert target.await_args.kwargs == expected, (
            f"{label}.{name} drifted from the shared helper"
        )
        assert target.await_count == 1
        assert result == {
            "bybit": {"ok": "bybit"},
            "mt5": {"ok": "mt5"},
            "prop_guard": {"ok": "guard"},
        }[label], f"{label}.{name} must return create_market_order's result verbatim"


@pytest.mark.asyncio
async def test_string_conversion_is_str_not_float_repr():
    """Amounts reach the venue as str(amt); str(1e-07) must survive."""
    spy = _spy_client()
    await buy_with_usd(spy, 1e-07, "DOGE-USD")
    assert spy.create_market_order.await_args.kwargs == {
        "product_id": "DOGE-USD",
        "side": "BUY",
        "funds": str(1e-07),
    }


@pytest.mark.asyncio
async def test_default_product_id_is_eth_btc():
    spy = _spy_client()
    await sell_eth_for_btc(spy, 1.0)
    assert spy.create_market_order.await_args.kwargs["product_id"] == "ETH-BTC"


# ==========================================================
# 3. PropGuard keeps enforcing its guard through the shared helper
# ==========================================================


@pytest.mark.asyncio
@pytest.mark.parametrize("name,args,_expected", CASES, ids=[c[0] for c in CASES])
async def test_prop_guard_still_applies_preflight(name, args, _expected):
    """A blocked order must never reach the inner client, and the convenience
    method must report the guard's block result verbatim."""
    inner = _spy_client()
    guard = _make_prop_guard(inner)
    block = {
        "success": False,
        "error": "daily drawdown limit reached",
        "blocked_by": "propguard",
    }

    async def _blocked(product_id):
        return block["error"]

    guard._preflight_check = _blocked

    result = await getattr(guard, name)(*args)
    assert result == block
    assert inner.create_market_order.await_count == 0, (
        "prop_guard bypassed its guard — order reached the inner client"
    )


@pytest.mark.asyncio
async def test_prop_guard_routes_through_its_own_create_market_order():
    """The shared helper must be invoked with the guard as the client, so
    dynamic dispatch hits PropGuardClient.create_market_order (the guard),
    not PropGuardClient._inner.create_market_order."""
    inner = _spy_client()
    guard = _make_prop_guard(inner)
    seen = {}

    async def _record(**kwargs):
        seen.update(kwargs)
        return {"success": True, "order_id": "guarded"}

    guard.create_market_order = _record

    result = await guard.buy_with_usd(50.0, "ETH-USD")
    assert result == {"success": True, "order_id": "guarded"}
    assert seen == {
        "product_id": "ETH-USD",
        "side": "BUY",
        "funds": "50.0",
    }
    assert inner.create_market_order.await_count == 0
