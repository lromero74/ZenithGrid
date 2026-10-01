"""Tests for the restricted-pair guard (limit-only / cancel-only / disabled books).

A book Coinbase has wound down rejects market orders with a 400 while the
signal keeps firing every cycle. Without the guard each cycle writes another
failed deal row (prod: 10 XSGD-USDC rows in 20 minutes on 2026-10-01).
"""

from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from app.models import Account
from app.trading_engine import restricted_pairs as rp
from app.utils.timeutil import utcnow


@pytest.fixture(autouse=True)
def reset_park():
    # Account-exchange cache is reset globally (root conftest autouse).
    rp._PARKED_UNTIL.clear()
    rp._PARK_REASON.clear()
    yield
    rp._PARKED_UNTIL.clear()
    rp._PARK_REASON.clear()


def _catalog(*flags_by_product):
    """Build a list_products() return from (product_id, {flag: value})."""
    out = []
    for product_id, flags in flags_by_product:
        row = {"product_id": product_id, "status": "online"}
        row.update(flags)
        out.append(row)
    return out


class TestCheckPairTradable:
    @pytest.mark.asyncio
    async def test_limit_only_book_is_restricted(self):
        with patch(
            "app.trading_engine.restricted_pairs.list_products",
            AsyncMock(return_value=_catalog(("XSGD-USDC", {"limit_only": True}))),
        ):
            reason = await rp.check_pair_tradable("XSGD-USDC")
        assert reason is not None
        assert "limit_only" in reason

    @pytest.mark.asyncio
    async def test_cancel_only_and_disabled_are_restricted(self):
        with patch(
            "app.trading_engine.restricted_pairs.list_products",
            AsyncMock(return_value=_catalog(("A-USDC", {"cancel_only": True}))),
        ):
            assert await rp.check_pair_tradable("A-USDC") is not None
        with patch(
            "app.trading_engine.restricted_pairs.list_products",
            AsyncMock(return_value=_catalog(("B-USDC", {"trading_disabled": True}))),
        ):
            assert await rp.check_pair_tradable("B-USDC") is not None

    @pytest.mark.asyncio
    async def test_healthy_book_passes(self):
        with patch(
            "app.trading_engine.restricted_pairs.list_products",
            AsyncMock(return_value=_catalog(("ETH-USDC", {}))),
        ):
            assert await rp.check_pair_tradable("ETH-USDC") is None

    @pytest.mark.asyncio
    async def test_unknown_pair_and_catalog_outage_fail_open(self):
        with patch(
            "app.trading_engine.restricted_pairs.list_products",
            AsyncMock(return_value=_catalog(("ETH-USDC", {}))),
        ):
            assert await rp.check_pair_tradable("NOPE-USDC") is None
        with patch(
            "app.trading_engine.restricted_pairs.list_products",
            AsyncMock(side_effect=RuntimeError("down")),
        ):
            assert await rp.check_pair_tradable("ETH-USDC") is None


class TestPark:
    @pytest.mark.asyncio
    async def test_rejection_parks_and_second_attempt_skips(self):
        rp.park_pair("XSGD-USDC", "limit_only rejection")
        with patch(
            "app.trading_engine.restricted_pairs.list_products",
            AsyncMock(return_value=_catalog(("XSGD-USDC", {}))),
        ):
            # Even a clean catalog must not unpark: cooldown is hours.
            reason = await rp.check_pair_tradable("XSGD-USDC")
        assert reason is not None
        assert "parked" in reason

    def test_park_expires(self):
        rp._PARKED_UNTIL[("coinbase", "XSGD-USDC")] = utcnow() - timedelta(seconds=1)
        # Expired entries are treated as absent (re-checked next cycle).
        assert rp.park_remaining("XSGD-USDC") is None

    def test_repeat_rejection_extends_park(self):
        rp.park_pair("XSGD-USDC", "limit_only rejection")
        first = rp._PARKED_UNTIL[("coinbase", "XSGD-USDC")]
        rp.park_pair("XSGD-USDC", "limit_only rejection")
        assert rp._PARKED_UNTIL[("coinbase", "XSGD-USDC")] >= first

    def test_park_is_venue_scoped(self):
        # A Coinbase limit-only book must not block the same product on
        # another exchange's account (cross-account rule).
        rp.park_pair("XSGD-USDC", "limit_only rejection", exchange="coinbase")
        assert rp.park_remaining("XSGD-USDC", exchange="coinbase") is not None
        assert rp.park_remaining("XSGD-USDC", exchange="kraken") is None

    @pytest.mark.asyncio
    async def test_parked_pair_skips_regardless_of_venue_case(self):
        rp.park_pair("xsgd-usdc", "limit_only rejection", exchange="Coinbase")
        with patch(
            "app.trading_engine.restricted_pairs.list_products",
            AsyncMock(return_value=_catalog(("XSGD-USDC", {}))),
        ):
            reason = await rp.check_pair_tradable("XSGD-USDC", exchange="coinbase")
        assert reason is not None
        assert "parked" in reason


class TestErrorText:
    def test_limit_only_detection_uses_body(self):
        try:
            import httpx
        except ImportError:
            pytest.skip("httpx not installed")
        req = httpx.Request("POST", "https://api.coinbase.com/api/v3/brokerage/orders")
        resp = httpx.Response(
            400,
            text='{"error":"INVALID_ARGUMENT","message":"Orderbook is in limit only mode"}',
            request=req,
        )
        exc = httpx.HTTPStatusError("400 Bad Request", request=req, response=resp)
        assert rp.is_limit_only_rejection(exc) is True
        text = rp.exchange_error_text(exc)
        assert "limit only mode" in text

    def test_plain_exception_has_no_body(self):
        exc = RuntimeError("boom")
        assert rp.is_limit_only_rejection(exc) is False
        assert rp.exchange_error_text(exc) == "boom"


class TestSharedFlagList:
    """One source of truth: the guard shares the delist-risk flag list."""

    def test_covers_delist_risk_flags(self):
        from app.services.delist_risk.metrics import RESTRICTED_BOOK_FLAGS

        for flag in RESTRICTED_BOOK_FLAGS:
            assert flag in rp.RESTRICTED_FLAGS

    @pytest.mark.asyncio
    async def test_post_only_book_is_restricted(self):
        with patch(
            "app.trading_engine.restricted_pairs.list_products",
            AsyncMock(return_value=_catalog(("A-USDC", {"post_only": True}))),
        ):
            reason = await rp.check_pair_tradable("A-USDC")
        assert reason is not None
        assert "post_only" in reason

    @pytest.mark.asyncio
    async def test_offline_book_is_restricted(self):
        with patch(
            "app.trading_engine.restricted_pairs.list_products",
            AsyncMock(return_value=_catalog(("B-USDC", {"status": "offline"}))),
        ):
            reason = await rp.check_pair_tradable("B-USDC")
        assert reason is not None
        assert "offline" in reason


class TestVenueScoping:
    @pytest.mark.asyncio
    async def test_other_venue_fails_open(self):
        # No catalog exists for other venues: never block trading there.
        with patch(
            "app.trading_engine.restricted_pairs.list_products",
            AsyncMock(return_value=_catalog(("XSGD-USDC", {"limit_only": True}))),
        ):
            assert await rp.check_pair_tradable("XSGD-USDC", exchange="kraken") is None

    @pytest.mark.asyncio
    async def test_venue_for_bot_reads_account_row(self, db_session):
        # Venue comes from the account ROW (async query by account_id),
        # never from the bot.account relationship (lazy-load raises in
        # async code and must not silently fall back to coinbase).
        from types import SimpleNamespace

        db_session.add(Account(name="bybit-live", type="cex", exchange="Bybit"))
        await db_session.flush()
        account_id = (
            await db_session.execute(select(Account.id).where(Account.name == "bybit-live"))
        ).scalars().one()
        bot = SimpleNamespace(id=1, account_id=account_id)
        assert await rp.venue_for_bot(db_session, bot) == "bybit"

    @pytest.mark.asyncio
    async def test_venue_for_bot_without_account_falls_back_to_coinbase(self, db_session):
        from types import SimpleNamespace

        assert await rp.venue_for_bot(db_session, SimpleNamespace(account_id=None)) == "coinbase"
        assert await rp.venue_for_bot(db_session, SimpleNamespace(account_id=999999)) == "coinbase"

    @pytest.mark.asyncio
    async def test_venue_for_bot_ignores_unloaded_relationship(self, db_session):
        # A bot whose .account relationship raises (async lazy-load) must
        # still resolve from the account ROW — never silently coinbase.
        db_session.add(Account(name="bybit-2", type="cex", exchange="bybit"))
        await db_session.flush()
        account_id = (
            await db_session.execute(select(Account.id).where(Account.name == "bybit-2"))
        ).scalars().one()

        class ExplodingBot:
            account_id = None

            @property
            def account(self):
                raise RuntimeError("MissingGreenlet: lazy load in async code")

        bot = ExplodingBot()
        bot.account_id = account_id
        assert await rp.venue_for_bot(db_session, bot) == "bybit"

    @pytest.mark.asyncio
    async def test_mock_db_leaves_no_unawaited_coroutine(self):
        # AsyncMock sessions hand back coroutines for the result chain; the
        # lookup must await them. Otherwise GC emits "coroutine was never
        # awaited", which fails an UNRELATED test under -W error.
        import gc
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        bot = SimpleNamespace(id=9, account_id=10)
        venue = await rp.venue_for_bot(AsyncMock(), bot)
        assert isinstance(venue, str)
        gc.collect()

    @pytest.mark.asyncio
    async def test_paper_on_coinbase_is_guarded(self, db_session):
        # Paper accounts trade Coinbase prices with simulated fills, so the
        # guard applies to them too — paper mirrors live.
        from types import SimpleNamespace

        db_session.add(Account(name="paper-cb", type="cex", exchange="coinbase"))
        await db_session.flush()
        account_id = (
            await db_session.execute(select(Account.id).where(Account.name == "paper-cb"))
        ).scalars().one()
        bot = SimpleNamespace(id=2, account_id=account_id, is_paper=True)
        assert await rp.venue_for_bot(db_session, bot) == "coinbase"
