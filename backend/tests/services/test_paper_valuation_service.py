"""
Tests for backend/app/services/paper_valuation_service.py

Covers:
- shared paper-account valuation totals, priced via batched bulk fetches
- fallback and dust-skipping behavior
"""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


class TestBuildPaperHoldingsAndTotals:
    """Tests for build_paper_holdings_and_totals().

    Regression: this used to price each altcoin with its own bounded-
    concurrency (semaphore=5) but still per-currency network call —
    confirmed live on fedora.local at 123s for a demo account with 267
    balances. Now priced via at most two batched bulk_prices_for_products()
    calls total, regardless of how many currencies are held.
    """

    @pytest.mark.asyncio
    async def test_builds_holdings_and_totals_for_mixed_balances(self):
        """Happy path: shared helper returns holdings and totals for mixed assets,
        pricing every altcoin in ONE bulk call."""
        from app.services.paper_valuation_service import build_paper_holdings_and_totals

        account = MagicMock()
        account.paper_balances = json.dumps({
            "BTC": 0.1,
            "ETH": 2.0,
            "USDC": 500.0,
        })

        with patch(
            "app.services.paper_valuation_service.get_public_btc_usd_price",
            new=AsyncMock(return_value=100000.0),
        ), patch(
            "app.services.paper_valuation_service.bulk_prices_for_products",
            new=AsyncMock(return_value={"ETH-USD": 3000.0}),
        ) as mock_bulk:
            result = await build_paper_holdings_and_totals(account)

        assert result["holdings_count"] == 3
        assert result["total_usd_value"] == pytest.approx(16500.0)
        assert result["total_btc_value"] == pytest.approx(0.165)
        mock_bulk.assert_awaited_once_with(["ETH-USD"])

    @pytest.mark.asyncio
    async def test_falls_back_to_btc_pair_when_usd_bulk_misses(self):
        """Happy path: a coin missing from the USD bulk fetch is priced via a
        second, also-batched BTC bulk fetch."""
        from app.services.paper_valuation_service import build_paper_holdings_and_totals

        account = MagicMock()
        account.paper_balances = json.dumps({"USD": 100.0, "OBSCURE": 10.0})

        with patch(
            "app.services.paper_valuation_service.get_public_btc_usd_price",
            new=AsyncMock(return_value=80000.0),
        ), patch(
            "app.services.paper_valuation_service.bulk_prices_for_products",
            new=AsyncMock(side_effect=[{}, {"OBSCURE-BTC": 0.001}]),
        ) as mock_bulk:
            result = await build_paper_holdings_and_totals(account)

        # 100 USD + 10 * 0.001 BTC * 80000 USD/BTC = 100 + 800 = 900
        assert result["total_usd_value"] == pytest.approx(900.0)
        assert mock_bulk.call_count == 2
        assert mock_bulk.call_args_list[0].args[0] == ["OBSCURE-USD"]
        assert mock_bulk.call_args_list[1].args[0] == ["OBSCURE-BTC"]

    @pytest.mark.asyncio
    async def test_coin_missing_from_both_bulk_fetches_valued_at_zero(self):
        """Failure case: a coin unpriceable via either bulk hop AND the
        exchange-feed fallback (e.g. delisted) contributes zero rather than
        crashing or blocking on a per-coin retry."""
        from app.services.paper_valuation_service import build_paper_holdings_and_totals

        account = MagicMock()
        account.paper_balances = json.dumps({"USD": 50.0, "RONIN": 10.0})

        with patch(
            "app.services.paper_valuation_service.get_public_btc_usd_price",
            new=AsyncMock(return_value=80000.0),
        ), patch(
            "app.services.paper_valuation_service.bulk_prices_for_products",
            new=AsyncMock(return_value={}),
        ), patch(
            "app.services.paper_valuation_service.get_current_price",
            new=AsyncMock(side_effect=ValueError("no price")),
        ):
            first = await build_paper_holdings_and_totals(account)
            second = await build_paper_holdings_and_totals(account)

        assert first["total_usd_value"] == pytest.approx(50.0)
        assert second["total_usd_value"] == pytest.approx(50.0)

    @pytest.mark.asyncio
    async def test_skips_dust_balances(self):
        """Edge case: balances below the dust threshold are excluded from
        holdings entirely and never enter the bulk price request."""
        from app.services.paper_valuation_service import build_paper_holdings_and_totals

        account = MagicMock()
        account.paper_balances = json.dumps({"USD": 100.0, "SHIB": 1e-8})

        with patch(
            "app.services.paper_valuation_service.get_public_btc_usd_price",
            new=AsyncMock(return_value=80000.0),
        ), patch(
            "app.services.paper_valuation_service.bulk_prices_for_products",
            new=AsyncMock(return_value={}),
        ) as mock_bulk:
            result = await build_paper_holdings_and_totals(account)

        assert result["holdings_count"] == 1
        assert result["total_usd_value"] == pytest.approx(100.0)
        mock_bulk.assert_not_called()


class TestExchangeFallbackPricing:
    """Decision 29: a holding missing from BOTH bulk price fetches is priced
    from the per-product exchange feed (get_current_price) instead of being
    silently valued at $0, and the price source is labeled per holding."""

    @pytest.mark.asyncio
    async def test_bulk_missing_symbol_priced_from_exchange_and_labeled(self):
        """(a) Bulk-missing symbol with a balance is valued at the mocked
        exchange price, labeled source "exchange", and listed as
        fallback-priced."""
        from app.services.paper_valuation_service import build_paper_holdings_and_totals

        account = MagicMock()
        account.paper_balances = json.dumps({"USD": 100.0, "XYZCOIN": 10.0})

        with patch(
            "app.services.paper_valuation_service.get_public_btc_usd_price",
            new=AsyncMock(return_value=80000.0),
        ), patch(
            "app.services.paper_valuation_service.bulk_prices_for_products",
            new=AsyncMock(return_value={}),
        ), patch(
            "app.services.paper_valuation_service.get_current_price",
            new=AsyncMock(return_value=2.5),
        ) as mock_exchange:
            result = await build_paper_holdings_and_totals(account)

        # 100 USD + 10 XYZCOIN * $2.50 = 125
        assert result["total_usd_value"] == pytest.approx(125.0)
        holding = next(h for h in result["holdings"] if h["asset"] == "XYZCOIN")
        assert holding["current_price_usd"] == pytest.approx(2.5)
        assert holding["usd_value"] == pytest.approx(25.0)
        assert holding["price_source"] == "exchange"
        assert result["fallback_priced_symbols"] == ["XYZCOIN"]
        mock_exchange.assert_awaited_once_with("XYZCOIN-USD")

    @pytest.mark.asyncio
    async def test_exchange_fetch_failure_stays_zero_with_source_none(self):
        """(b) When the exchange fetch also fails, the holding stays at $0
        with source "none" and is NOT listed as fallback-priced."""
        from app.services.paper_valuation_service import build_paper_holdings_and_totals

        account = MagicMock()
        account.paper_balances = json.dumps({"USD": 50.0, "RONIN": 10.0})

        with patch(
            "app.services.paper_valuation_service.get_public_btc_usd_price",
            new=AsyncMock(return_value=80000.0),
        ), patch(
            "app.services.paper_valuation_service.bulk_prices_for_products",
            new=AsyncMock(return_value={}),
        ), patch(
            "app.services.paper_valuation_service.get_current_price",
            new=AsyncMock(side_effect=ValueError("no price")),
        ):
            result = await build_paper_holdings_and_totals(account)

        assert result["total_usd_value"] == pytest.approx(50.0)
        holding = next(h for h in result["holdings"] if h["asset"] == "RONIN")
        assert holding["current_price_usd"] == pytest.approx(0.0)
        assert holding["price_source"] == "none"
        assert result["fallback_priced_symbols"] == []

    @pytest.mark.asyncio
    async def test_bulk_present_symbol_makes_no_exchange_call(self):
        """(c) A symbol priced by the bulk list never triggers an exchange
        call and is labeled source "bulk"."""
        from app.services.paper_valuation_service import build_paper_holdings_and_totals

        account = MagicMock()
        account.paper_balances = json.dumps({"ETH": 2.0})

        with patch(
            "app.services.paper_valuation_service.get_public_btc_usd_price",
            new=AsyncMock(return_value=100000.0),
        ), patch(
            "app.services.paper_valuation_service.bulk_prices_for_products",
            new=AsyncMock(return_value={"ETH-USD": 3000.0}),
        ), patch(
            "app.services.paper_valuation_service.get_current_price",
            new=AsyncMock(return_value=9999.0),
        ) as mock_exchange:
            result = await build_paper_holdings_and_totals(account)

        assert result["total_usd_value"] == pytest.approx(6000.0)
        holding = result["holdings"][0]
        assert holding["price_source"] == "bulk"
        assert result["fallback_priced_symbols"] == []
        mock_exchange.assert_not_called()

    @pytest.mark.asyncio
    async def test_zero_balance_missing_symbol_makes_no_exchange_call(self):
        """(d) A zero-balance symbol missing from the bulk list is skipped
        entirely — no exchange call, no holding row."""
        from app.services.paper_valuation_service import build_paper_holdings_and_totals

        account = MagicMock()
        account.paper_balances = json.dumps({"USD": 100.0, "ZEROCOIN": 0.0})

        with patch(
            "app.services.paper_valuation_service.get_public_btc_usd_price",
            new=AsyncMock(return_value=80000.0),
        ), patch(
            "app.services.paper_valuation_service.bulk_prices_for_products",
            new=AsyncMock(return_value={}),
        ), patch(
            "app.services.paper_valuation_service.get_current_price",
            new=AsyncMock(return_value=2.5),
        ) as mock_exchange:
            result = await build_paper_holdings_and_totals(account)

        assert result["total_usd_value"] == pytest.approx(100.0)
        assert all(h["asset"] != "ZEROCOIN" for h in result["holdings"])
        mock_exchange.assert_not_called()


class TestBuildPaperHoldingsAndTotalsExisting:
    @pytest.mark.asyncio
    async def test_no_altcoins_never_calls_bulk_fetch(self):
        """Edge case: an account holding only BTC/fiat never triggers a bulk
        price request at all."""
        from app.services.paper_valuation_service import build_paper_holdings_and_totals

        account = MagicMock()
        account.paper_balances = json.dumps({"BTC": 1.0, "USD": 100.0})

        with patch(
            "app.services.paper_valuation_service.get_public_btc_usd_price",
            new=AsyncMock(return_value=80000.0),
        ), patch(
            "app.services.paper_valuation_service.bulk_prices_for_products",
            new=AsyncMock(),
        ) as mock_bulk:
            result = await build_paper_holdings_and_totals(account)

        assert result["total_usd_value"] == pytest.approx(80100.0)
        mock_bulk.assert_not_called()
