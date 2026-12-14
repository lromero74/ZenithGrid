"""fetch_token_prices: negative cache for tokens CoinGecko has no price for.

CoinGecko (faked here) answers HTTP 200 with an empty body for an unknown token; that
miss is remembered per (chain, token address) so the next calls do not pay one request each.
"""

import logging
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import app.cache as cache_module
import app.services.dex_wallet_service as dws
from app.cache import api_cache
from app.services.dex_wallet_service import DexWalletService, TokenBalance

UNPRICED = "0x15D4c048F83bd7e37d49eA4C83a07267Ec4203dA"
PRICED = "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48"
MISS_TTL = dws.PRICE_MISS_TTL


class FakeMonotonic:
    def __init__(self):
        self.now = 10_000.0

    def monotonic(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


@pytest.fixture(autouse=True)
async def _isolate(monkeypatch):
    clock = FakeMonotonic()
    monkeypatch.setattr(cache_module, "time", clock)  # SimpleCache negative-cache expiry clock
    dws._price_cache.clear()
    await api_cache.delete_prefix("dex_price_miss:")
    yield clock
    dws._price_cache.clear()
    await api_cache.delete_prefix("dex_price_miss:")


def fake_coingecko(bodies, status=200):
    """Patch aiohttp so each GET answers the next body; returns the session mock to count calls."""
    answers = iter(bodies)

    def _get(url, timeout=None):
        response = MagicMock()
        response.status = status
        response.json = AsyncMock(return_value=next(answers))
        response.text = AsyncMock(return_value="")
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=response)
        cm.__aexit__ = AsyncMock(return_value=False)
        return cm

    session = MagicMock()
    session.get.side_effect = _get
    session_cm = MagicMock()
    session_cm.__aenter__ = AsyncMock(return_value=session)
    session_cm.__aexit__ = AsyncMock(return_value=False)
    return session, patch("app.services.dex_wallet_service.aiohttp.ClientSession", return_value=session_cm)


def no_sleep():
    patcher = patch("app.services.dex_wallet_service.asyncio")
    return patcher


async def fetch(service, chain_id, addresses, bodies, status=200):
    session, session_patch = fake_coingecko(bodies, status)
    with session_patch, no_sleep() as mock_asyncio:
        mock_asyncio.sleep = AsyncMock()
        prices = await service.fetch_token_prices(chain_id, addresses)
    return prices, session


class TestNegativeCache:
    async def test_empty_answer_is_remembered_so_the_next_call_makes_no_request(self, caplog):
        service = DexWalletService()
        prices, session = await fetch(service, 1, [UNPRICED], [{}])
        assert prices == {} and session.get.call_count == 1

        caplog.clear()  # the first call legitimately warned once
        with caplog.at_level(logging.INFO, logger="app.services.dex_wallet_service"):
            prices, session = await fetch(service, 1, [UNPRICED], [])
        assert prices == {}
        assert session.get.call_count == 0
        assert "No price data returned" not in caplog.text  # no repeat warning either

    async def test_miss_expires_after_the_ttl(self, _isolate):
        clock = _isolate
        service = DexWalletService()
        await fetch(service, 1, [UNPRICED], [{}])

        clock.advance(MISS_TTL - 1)
        _, session = await fetch(service, 1, [UNPRICED], [])
        assert session.get.call_count == 0

        clock.advance(2)
        _, session = await fetch(service, 1, [UNPRICED], [{}])
        assert session.get.call_count == 1  # remembered long enough, then asked again

    def test_miss_ttl_is_about_ten_minutes(self):
        assert MISS_TTL == 600

    async def test_miss_does_not_leak_across_chains(self):
        service = DexWalletService()
        await fetch(service, 1, [UNPRICED], [{}])
        _, session = await fetch(service, 137, [UNPRICED], [{}])
        assert session.get.call_count == 1  # chain 137 never learned chain 1's miss

    async def test_miss_is_per_token_other_tokens_are_still_priced(self):
        service = DexWalletService()
        await fetch(service, 1, [UNPRICED], [{}])
        prices, session = await fetch(service, 1, [UNPRICED, PRICED], [{PRICED.lower(): {"usd": 1.0}}])
        assert session.get.call_count == 1  # only the priced token was requested
        assert prices == {PRICED.lower(): 1.0}

    async def test_rate_limit_and_http_errors_are_not_remembered_as_misses(self):
        service = DexWalletService()
        _, session = await fetch(service, 1, [UNPRICED], [{}], status=429)
        assert session.get.call_count == 1
        _, session = await fetch(service, 1, [UNPRICED], [{}], status=500)
        assert session.get.call_count == 1  # asked again: neither failure was cached
        _, session = await fetch(service, 1, [UNPRICED], [{}])
        assert session.get.call_count == 1

    async def test_a_positive_price_is_not_negative_cached_and_wins_over_a_stale_miss(self):
        service = DexWalletService()
        await api_cache.mark_not_found(dws._price_miss_key(1, PRICED.lower()), 600)
        dws._price_cache[1, PRICED.lower()] = (2.5, __import__("time").time())
        prices, session = await fetch(service, 1, [PRICED], [])
        assert prices == {PRICED.lower(): 2.5}
        assert session.get.call_count == 0

    async def test_unpriced_token_is_valued_exactly_as_before(self):
        """A negative-cached token has no price entry, so valuation falls back as it always did."""
        service = DexWalletService()
        await fetch(service, 1, [UNPRICED], [{}])
        portfolio = SimpleNamespace(
            chain_id=1, wallet_address="0xw", native_balance=Decimal("0"), native_symbol="ETH",
            token_balances=[TokenBalance(symbol="GALA", address=UNPRICED, balance=Decimal("100"),
                                         decimals=8, raw_balance=10_000_000_000)],
        )
        with patch("app.services.dex_wallet_service.aiohttp.ClientSession") as client_session:
            result = await service.format_portfolio_for_api(portfolio, eth_usd_price=3000.0, btc_usd_price=90000.0)
        client_session.assert_not_called()  # no request for the remembered miss
        holding = result["holdings"][0]
        assert holding["current_price_usd"] == 0 and holding["usd_value"] == 0.0
        assert result["total_usd_value"] == 0.0

    @pytest.mark.parametrize("status", [200, 429, 503, None])
    async def test_price_failure_blocks_wallet_cache(self, status):
        portfolio = dws.WalletPortfolio(
            chain_id=1, wallet_address="0xw", native_balance=Decimal("0"), native_symbol="ETH",
            token_balances=[TokenBalance("GALA", UNPRICED, Decimal("1"), 8, 100_000_000)],
        )
        session, mocked = fake_coingecko([{}], status=status)
        if status is None:
            session.get.side_effect = TimeoutError()
        with mocked, patch.object(dws.asyncio, "sleep", new_callable=AsyncMock):
            await DexWalletService().format_portfolio_for_api(portfolio)
        assert (portfolio.error is not None) == (status != 200)

    async def test_same_address_different_chain_uses_own_price(self):
        service = DexWalletService()
        await fetch(service, 1, [PRICED], [{PRICED: {"usd": 2.5}}])
        prices, _ = await fetch(service, 137, [PRICED], [{PRICED: {"usd": 7}}])
        assert prices[PRICED.lower()] == 7
