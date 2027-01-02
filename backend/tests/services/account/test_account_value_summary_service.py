"""
Tests for backend/app/services/account/account_value_summary_service.py

Covers:
- cached summary fast path
- snapshot fallback for paper accounts
- live summary refresh path
- bounded concurrency for paper-asset price lookups
"""

import json

import pytest
from unittest.mock import AsyncMock, MagicMock, patch


class TestGetAccountValueSummary:
    """Tests for get_account_value_summary()."""

    @pytest.mark.asyncio
    async def test_returns_cached_paper_summary_without_refresh(self):
        """Happy path: cached paper summary returns immediately."""
        from app.services.account.account_value_summary_service import get_account_value_summary

        db = AsyncMock()
        user = MagicMock()
        user.id = 5

        account = MagicMock()
        account.id = 7
        account.is_paper_trading = True
        account.type = "cex"
        account.name = "Demo USD Paper"

        result_obj = MagicMock()
        result_obj.scalar_one_or_none.return_value = account
        db.execute.return_value = result_obj

        cached = {
            "account_id": 7,
            "total_usd_value": 1234.56,
            "total_btc_value": 0.01234,
            "btc_usd_price": 100000.0,
            "as_of": "2026-04-21T12:00:00",
            "is_stale": False,
            "is_refreshing": False,
        }

        with patch(
            "app.services.account.account_value_summary_service.api_cache.get",
            new=AsyncMock(return_value=cached),
        ), patch(
            "app.services.account.account_value_summary_service._build_live_paper_account_value_summary",
            new=AsyncMock(),
        ) as mock_build_live:
            result = await get_account_value_summary(db, user, account_id=7)

        assert result == cached
        mock_build_live.assert_not_called()

    @pytest.mark.asyncio
    async def test_returns_snapshot_fallback_for_paper_account(self):
        """Edge case: paper account with no summary cache falls back to latest snapshot."""
        from app.services.account.account_value_summary_service import get_account_value_summary

        db = AsyncMock()
        user = MagicMock()
        user.id = 5

        account = MagicMock()
        account.id = 7
        account.is_paper_trading = True
        account.type = "cex"
        account.name = "Demo USD Paper"

        snapshot = MagicMock()
        snapshot.total_value_usd = 1073.69
        snapshot.total_value_btc = 0.0112
        snapshot.btc_usd_price = 95842.12
        snapshot.snapshot_date.isoformat.return_value = "2026-04-21T00:00:00"

        account_result = MagicMock()
        account_result.scalar_one_or_none.return_value = account
        snapshot_result = MagicMock()
        snapshot_result.scalar_one_or_none.return_value = snapshot

        db.execute.side_effect = [account_result, snapshot_result]

        with patch(
            "app.services.account.account_value_summary_service.api_cache.get",
            new=AsyncMock(return_value=None),
        ), patch(
            "app.services.account.account_value_summary_service._schedule_paper_summary_refresh",
            return_value=True,
        ), patch(
            "app.services.account.account_value_summary_service._build_live_paper_account_value_summary",
            new=AsyncMock(),
        ) as mock_build_live:
            result = await get_account_value_summary(db, user, account_id=7)

        assert result["account_id"] == 7
        assert result["total_usd_value"] == pytest.approx(1073.69)
        assert result["is_stale"] is True
        assert result["is_refreshing"] is True
        mock_build_live.assert_not_called()

    @pytest.mark.asyncio
    async def test_force_fresh_builds_and_caches_live_paper_summary(self):
        """Happy path: force_fresh bypasses snapshot fallback and rebuilds live summary."""
        from app.services.account.account_value_summary_service import get_account_value_summary

        db = AsyncMock()
        user = MagicMock()
        user.id = 5

        account = MagicMock()
        account.id = 7
        account.is_paper_trading = True
        account.type = "cex"
        account.name = "Demo USD Paper"

        account_result = MagicMock()
        account_result.scalar_one_or_none.return_value = account
        db.execute.return_value = account_result

        live_summary = {
            "account_id": 7,
            "total_usd_value": 1500.0,
            "total_btc_value": 0.015,
            "btc_usd_price": 100000.0,
            "as_of": "2026-04-21T12:05:00",
            "is_stale": False,
            "is_refreshing": False,
        }

        with patch(
            "app.services.account.account_value_summary_service.api_cache.get",
            new=AsyncMock(return_value=None),
        ), patch(
            "app.services.account.account_value_summary_service.api_cache.set",
            new=AsyncMock(),
        ) as mock_cache_set, patch(
            "app.services.account.account_value_summary_service._build_live_paper_account_value_summary",
            new=AsyncMock(return_value=live_summary),
        ) as mock_build_live:
            result = await get_account_value_summary(db, user, account_id=7, force_fresh=True)

        assert result == live_summary
        mock_build_live.assert_called_once_with(account)
        mock_cache_set.assert_called_once()

    @pytest.mark.asyncio
    async def test_live_coinbase_account_uses_lightweight_portfolio_totals(self):
        """Happy path: live Coinbase summaries skip heavyweight portfolio details."""
        from app.services.account.account_value_summary_service import get_account_value_summary

        db = AsyncMock()
        user = MagicMock()
        user.id = 5

        account = MagicMock()
        account.id = 11
        account.is_paper_trading = False
        account.type = "cex"
        account.exchange = "coinbase"
        account.name = "Live Coinbase"

        account_result = MagicMock()
        account_result.scalar_one_or_none.return_value = account
        db.execute.return_value = account_result

        light_portfolio = {
            "total_usd_value": 4321.0,
            "total_btc_value": 0.04321,
            "btc_usd_price": 100000.0,
        }

        with patch(
            "app.services.account.account_value_summary_service.api_cache.get",
            new=AsyncMock(return_value=None),
        ), patch(
            "app.services.account.account_value_summary_service.api_cache.set",
            new=AsyncMock(),
        ), patch(
            "app.services.account.account_value_summary_service.get_cex_portfolio",
            new=AsyncMock(return_value=light_portfolio),
        ) as mock_get_cex_portfolio, patch(
            "app.services.account.account_value_summary_service.get_coinbase_for_account",
            new=AsyncMock(return_value=AsyncMock()),
        ), patch(
            "app.services.account.account_value_summary_service.get_portfolio_for_account",
            new=AsyncMock(side_effect=AssertionError("should not call full portfolio path")),
        ):
            result = await get_account_value_summary(db, user, account_id=11)

        assert result["total_usd_value"] == pytest.approx(4321.0)
        assert result["is_stale"] is False
        mock_get_cex_portfolio.assert_awaited_once()


class TestBuildLivePaperAccountValueSummary:
    """Tests for _build_live_paper_account_value_summary().

    Pricing is delegated to paper_valuation_service.build_paper_holdings_and_totals,
    which batches all altcoin pricing into at most two bulk_prices_for_products()
    calls — never one network call per currency.
    """

    @pytest.mark.asyncio
    async def test_prices_many_coins_in_one_bulk_call(self):
        """Happy path: N coins are priced with ONE bulk fetch, not N calls."""
        from app.services.account.account_value_summary_service import _build_live_paper_account_value_summary

        balances = {f"COIN{i}": 1.0 for i in range(12)}
        account = MagicMock()
        account.id = 42
        account.paper_balances = json.dumps(balances)

        with patch(
            "app.services.paper_valuation_service.get_public_btc_usd_price",
            new=AsyncMock(return_value=100000.0),
        ), patch(
            "app.services.paper_valuation_service.bulk_prices_for_products",
            new=AsyncMock(return_value={f"COIN{i}-USD": 10.0 for i in range(12)}),
        ) as mock_bulk:
            result = await _build_live_paper_account_value_summary(account)

        assert result["account_id"] == 42
        assert result["is_stale"] is False
        mock_bulk.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_unsupported_symbol_uses_negative_cached_zero(self):
        """Failure case: unsupported symbols resolve to zero instead of raising."""
        from app.services.account.account_value_summary_service import _build_live_paper_account_value_summary

        account = MagicMock()
        account.id = 99
        account.paper_balances = json.dumps({"RONIN": 10.0, "USD": 50.0})

        with patch(
            "app.services.paper_valuation_service.get_public_btc_usd_price",
            new=AsyncMock(return_value=100000.0),
        ), patch(
            "app.services.paper_valuation_service.bulk_prices_for_products",
            new=AsyncMock(return_value={}),
        ), patch(
            # Decision-29 fallback feed (imported into this namespace):
            # finds nothing, so the unsupported symbol still resolves to $0.
            "app.services.paper_valuation_service.get_current_price",
            new=AsyncMock(return_value=None),
        ):
            result = await _build_live_paper_account_value_summary(account)

        assert result["total_usd_value"] == pytest.approx(50.0)
        assert result["total_btc_value"] == pytest.approx(0.0005)


class TestBackgroundRefresh:
    """Tests for stale-summary background refresh scheduling."""

    @pytest.mark.asyncio
    async def test_schedule_refresh_creates_background_task_once(self):
        """Happy path: repeated scheduling for the same account only enqueues one task."""
        from app.services.account.account_value_summary_service import (
            _schedule_paper_summary_refresh, _refresh_in_flight,
        )

        account = MagicMock()
        account.id = 7
        account.name = "Demo USD Paper"
        account.paper_balances = "{}"

        fake_task = MagicMock()
        fake_loop = MagicMock()
        fake_loop.create_task.side_effect = lambda coro: (coro.close(), fake_task)[1]

        _refresh_in_flight.clear()
        try:
            with patch(
                "app.services.account.account_value_summary_service.asyncio.get_running_loop",
                return_value=fake_loop,
            ):
                first = _schedule_paper_summary_refresh(account)
                second = _schedule_paper_summary_refresh(account)

            assert first is True
            assert second is True
            fake_loop.create_task.assert_called_once()
        finally:
            _refresh_in_flight.clear()

    @pytest.mark.asyncio
    async def test_background_refresh_updates_cache_and_clears_inflight(self):
        """Happy path: background refresh caches fresh summary and clears in-flight marker."""
        from app.services.account.account_value_summary_service import _refresh_in_flight, _refresh_paper_summary_cache

        _refresh_in_flight.clear()
        _refresh_in_flight.add(7)
        try:
            with patch(
                "app.services.account.account_value_summary_service._build_live_paper_account_value_summary",
                new=AsyncMock(return_value={
                    "account_id": 7,
                    "account_name": "Demo USD Paper",
                    "total_usd_value": 1111.11,
                    "total_btc_value": 0.01111111,
                    "btc_usd_price": 100000.0,
                    "as_of": "2026-04-21T12:00:00",
                    "is_stale": False,
                    "is_refreshing": False,
                }),
            ), patch(
                "app.services.account.account_value_summary_service.api_cache.set",
                new=AsyncMock(),
            ) as mock_cache_set:
                await _refresh_paper_summary_cache(7, "Demo USD Paper", "{}")

            mock_cache_set.assert_called_once()
            assert 7 not in _refresh_in_flight
        finally:
            _refresh_in_flight.clear()



class TestInvalidateAccountValueSummaryCache:
    """Tests for invalidate_account_value_summary_cache()."""

    @pytest.mark.asyncio
    async def test_deletes_the_accounts_summary_key(self):
        from app.services.account.account_value_summary_service import invalidate_account_value_summary_cache

        with patch(
            "app.services.account.account_value_summary_service.api_cache.delete",
            new=AsyncMock(),
        ) as mock_delete:
            await invalidate_account_value_summary_cache(7)

        mock_delete.assert_called_once_with("account_value_summary_7")
