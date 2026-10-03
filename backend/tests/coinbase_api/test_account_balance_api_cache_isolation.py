"""
Cross-user cache-collision regression tests for account_balance_api.

Background
----------
`api_cache` (app/cache.py) is a single PROCESS-WIDE cache: its keys are not
namespaced per user or per account. Every balance/accounts cache key in
account_balance_api was built as ``f"..._{account_id or 'none'}"``, so any caller
that passed ``account_id=None`` wrote to a key such as ``balance_btc_none`` /
``accounts_list_none`` that EVERY OTHER caller with ``account_id=None`` then read.

The sharpest instance is ``POST /api/settings/test-connection``
(app/routers/settings_router.py), which builds ``CoinbaseClient()`` with **no**
account_id, assigns the CALLER-SUPPLIED api_key/api_secret, then calls
``get_btc_balance()`` / ``get_eth_balance()``. Two different users testing
different credentials inside BALANCE_CACHE_TTL seconds therefore shared one cache
entry: user B could be shown user A's BTC/ETH balance.

These tests pin the invariant: **no None-scoped call may read or write a shared
cache key.** For credential-bearing paths with no account_id the correct
behaviour is a per-call (uncached) read; for the position-summing aggregates the
correct behaviour is to fail closed, matching the existing
"cross-account contamination guard" convention in the same module.
"""

import pytest
from unittest.mock import AsyncMock

from app.cache import api_cache
from app.coinbase_api.account_balance_api import (
    calculate_aggregate_btc_value,
    calculate_market_budget,
    get_accounts,
    get_btc_balance,
    get_currency_balance,
    get_eth_balance,
    get_usd_balance,
    get_usdc_balance,
    get_usdt_balance,
)


@pytest.fixture(autouse=True)
async def clear_cache():
    """Clear the process-wide cache around each test."""
    await api_cache.clear()
    yield
    await api_cache.clear()


def _accounts(*pairs):
    """Build a Coinbase accounts payload: _accounts(("BTC", "1.5"), ("ETH", "3.0"))."""
    return {
        "accounts": [
            {"currency": cur, "available_balance": {"value": val}}
            for cur, val in pairs
        ],
        "cursor": "",
    }


def _user_request(accounts_payload):
    """Stand-in for one user's credential-bound `request_func`.

    Each caller gets its OWN mock, so the only way user B can observe user A's
    numbers is through the process-wide cache.
    """
    return AsyncMock(return_value=accounts_payload)


# ===========================================================================
# The leak itself: two users, two credentials, one shared `*_none` cache key
# ===========================================================================


class TestCrossUserNoneScopeCollision:
    """RED tests: account_id=None must never share a cache entry."""

    @pytest.mark.asyncio
    async def test_eth_balance_does_not_leak_between_users(self):
        """User B must not be handed user A's cached ETH balance.

        Mirrors POST /api/settings/test-connection, which calls
        get_eth_balance() on a client built with account_id=None and
        caller-supplied credentials.
        """
        user_a = _user_request(_accounts(("ETH", "1.1111111")))
        user_b = _user_request(_accounts(("ETH", "9.9999999")))

        a_result = await get_eth_balance(user_a, "hmac", account_id=None)
        b_result = await get_eth_balance(user_b, "hmac", account_id=None)

        assert a_result == pytest.approx(1.1111111)
        # The leak: 1.1111111 is user A's balance.
        assert b_result == pytest.approx(9.9999999), (
            f"CROSS-USER LEAK: user B received {b_result} ETH, which belongs to "
            "user A — the shared 'balance_eth_none' key was read across users"
        )

    @pytest.mark.asyncio
    async def test_btc_balance_does_not_leak_between_users(self):
        """get_btc_balance (via get_accounts) must not leak either."""
        user_a = _user_request(_accounts(("BTC", "1.0")))
        user_b = _user_request(_accounts(("BTC", "4.0")))

        a_result = await get_btc_balance(user_a, "hmac", account_id=None)
        b_result = await get_btc_balance(user_b, "hmac", account_id=None)

        assert a_result == pytest.approx(1.0)
        assert b_result == pytest.approx(4.0), (
            f"CROSS-USER LEAK: user B received {b_result} BTC from user A's "
            "cached 'accounts_list_none' entry"
        )

    @pytest.mark.asyncio
    async def test_accounts_list_does_not_leak_between_users(self):
        """get_accounts must not serve one user's account list to another."""
        user_a = _user_request(_accounts(("BTC", "1.0"), ("USD", "1000")))
        user_b = _user_request(_accounts(("ETH", "5.0")))

        a_result = await get_accounts(user_a, account_id=None)
        b_result = await get_accounts(user_b, account_id=None)

        assert [a["currency"] for a in a_result] == ["BTC", "USD"]
        assert [b["currency"] for b in b_result] == ["ETH"], (
            f"CROSS-USER LEAK: user B was served user A's accounts {b_result} "
            "from the shared 'accounts_list_none' key"
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "balance_fn,currency",
        [
            (get_usd_balance, "USD"),
            (get_usdc_balance, "USDC"),
            (get_usdt_balance, "USDT"),
            (get_currency_balance, "USD"),
        ],
    )
    async def test_quote_balance_fns_do_not_leak_between_users(self, balance_fn, currency):
        """Every cached balance getter must be isolated when unscoped."""
        user_a = _user_request(_accounts((currency, "111.0")))
        user_b = _user_request(_accounts((currency, "222.0")))

        if balance_fn is get_currency_balance:
            a_result = await balance_fn(user_a, currency, account_id=None)
            b_result = await balance_fn(user_b, currency, account_id=None)
        else:
            a_result = await balance_fn(user_a, account_id=None)
            b_result = await balance_fn(user_b, account_id=None)

        assert a_result == pytest.approx(111.0)
        assert b_result == pytest.approx(222.0), (
            f"CROSS-USER LEAK: {balance_fn.__name__} returned user A's value "
            f"{b_result} to user B"
        )

    @pytest.mark.asyncio
    async def test_no_none_scoped_keys_are_written_at_all(self):
        """Belt-and-braces: None-scoped calls must not create `*_none` keys."""
        request = _user_request(_accounts(("BTC", "1.0"), ("USD", "10")))

        await get_accounts(request, account_id=None)
        await get_btc_balance(request, "hmac", account_id=None)
        await get_eth_balance(request, "hmac", account_id=None)
        await get_usd_balance(request, account_id=None)
        await get_usdc_balance(request, account_id=None)
        await get_usdt_balance(request, account_id=None)
        await get_currency_balance(request, "USD", account_id=None)

        leaked = sorted(k for k in api_cache._cache if k.endswith("_none"))
        assert leaked == [], (
            f"None-scoped calls wrote shared cache keys {leaked} — these collide "
            "across every user in this process"
        )


# ===========================================================================
# Fail-closed for the position-summing aggregates
# ===========================================================================


class TestMarketBudgetGuardPrecedesCacheRead:
    """calculate_market_budget must raise on account_id=None BEFORE any cache read.

    The `account_id is None` guard previously sat AFTER the cache read, so a
    None-scoped caller could be served another scope's cached budget out of
    `aggregate_quote_{cur}_none` instead of raising.
    """

    @pytest.mark.asyncio
    async def test_raises_on_unscoped_call(self):
        request = _user_request(_accounts(("USD", "1000")))

        with pytest.raises(ValueError, match="cross-account contamination guard"):
            await calculate_market_budget(request, "USD", None, account_id=None)

    @pytest.mark.asyncio
    async def test_does_not_return_cached_unscoped_value(self):
        """A poisoned `aggregate_quote_usd_none` entry must NOT be served."""
        await api_cache.set("aggregate_quote_usd_none", 424242.0, ttl_seconds=300)
        request = _user_request(_accounts(("USD", "1000")))

        with pytest.raises(ValueError, match="cross-account contamination guard"):
            await calculate_market_budget(request, "USD", None, account_id=None)

    @pytest.mark.asyncio
    async def test_guard_also_precedes_bypass_cache_read(self):
        """bypass_cache=True must not be a way around the guard either."""
        request = _user_request(_accounts(("USD", "1000")))

        with pytest.raises(ValueError, match="cross-account contamination guard"):
            await calculate_market_budget(
                request, "USD", None, bypass_cache=True, account_id=None
            )

    @pytest.mark.asyncio
    async def test_scoped_caller_still_reads_its_own_cache(self):
        """The guard must not disturb legitimate account-scoped cache hits."""
        await api_cache.set("aggregate_quote_usd_555", 7777.0, ttl_seconds=300)
        request = AsyncMock()

        result = await calculate_market_budget(
            request, "USD", None, bypass_cache=False, account_id=555
        )

        assert result == pytest.approx(7777.0)
        request.assert_not_called()


class TestAggregateBtcValueGuardPrecedesCacheRead:
    """Same ordering defect in calculate_aggregate_btc_value (same module)."""

    @pytest.mark.asyncio
    async def test_raises_on_unscoped_call(self):
        request = _user_request(_accounts(("BTC", "1.0")))

        with pytest.raises(ValueError, match="cross-account contamination guard"):
            await calculate_aggregate_btc_value(request, "hmac", account_id=None)

    @pytest.mark.asyncio
    async def test_does_not_return_cached_unscoped_value(self):
        await api_cache.set("aggregate_btc_none", 9.99, ttl_seconds=300)
        request = _user_request(_accounts(("BTC", "1.0")))

        with pytest.raises(ValueError, match="cross-account contamination guard"):
            await calculate_aggregate_btc_value(request, "hmac", account_id=None)
