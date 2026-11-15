"""Tests for the delist-risk classifier — pure helpers + the orchestrator's
precedence, flagging, restore, and cost-gating behavior."""
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from app.models import BlacklistedCoin, Settings
from app.services.delist_risk import classifier as cl
from app.services.delist_risk.metrics import CoinMetrics


# ---- pure helpers -----------------------------------------------------------

def test_category_of():
    assert cl.category_of("[APPROVED] good") == "APPROVED"
    assert cl.category_of("[DELIST_RISK] thin (was APPROVED)") == "DELIST_RISK"
    assert cl.category_of("no prefix") is None
    assert cl.category_of(None) is None


def test_parse_prior_category():
    assert cl.parse_prior_category("[DELIST_RISK] x (was APPROVED)") == "APPROVED"
    assert cl.parse_prior_category("[DELIST_RISK] x (was NONE)") == "NONE"
    assert cl.parse_prior_category("[APPROVED] x") is None


def test_build_delist_reason_preserves_prior():
    r = cl.build_delist_reason(["24h volume $1k < $50k"], "abandoned repo", "APPROVED")
    assert r.startswith("[DELIST_RISK]")
    assert "(was APPROVED)" in r
    assert "abandoned repo" in r


# ---- orchestrator -----------------------------------------------------------

def _sm(db_session):
    def factory():
        class _Ctx:
            async def __aenter__(self):
                return db_session

            async def __aexit__(self, *a):
                return False
        return _Ctx()
    return factory


def _low():   # metric-flaggable
    return CoinMetrics(product_id="X-USD", volume_24h_usd=1_000, has_data=True)


def _high():  # healthy
    return CoinMetrics(product_id="X-USD", volume_24h_usd=1_000_000_000, has_data=True)


@pytest.fixture(autouse=True)
def _stub_book_context():
    """Keep orchestrator tests hermetic: the catalog fetch is stubbed to {}
    (no book signal) unless a test overrides it with its own patch."""
    with patch.object(cl, "fetch_book_context", AsyncMock(return_value={})), \
            patch.object(cl, "fetch_supply_table", AsyncMock(return_value={})):
        yield


@pytest.mark.asyncio
async def test_flags_confirmed_candidate_and_records_prior(db_session):
    db_session.add(BlacklistedCoin(symbol="OMNI", user_id=None, reason="[APPROVED] interoperability L2"))
    await db_session.flush()
    with patch.object(cl, "get_tracked_coins", AsyncMock(return_value=["OMNI"])), \
         patch.object(cl, "compute_coin_metrics", AsyncMock(return_value=_low())), \
         patch.object(cl, "ai_review_delist_candidates",
                      AsyncMock(return_value={"OMNI": {"risk": True, "reason": "slowing dev"}})):
        stats = await cl.run_delist_risk_classifier_once(session_maker=_sm(db_session))
    assert stats["flagged"] == 1
    row = (await db_session.execute(select(BlacklistedCoin).where(BlacklistedCoin.symbol == "OMNI"))).scalars().first()
    assert row.reason.startswith("[DELIST_RISK]")
    assert "(was APPROVED)" in row.reason


@pytest.mark.asyncio
async def test_never_overrides_human_blacklist(db_session):
    db_session.add(BlacklistedCoin(symbol="SCAM", user_id=None, reason="[BLACKLISTED] rugpull"))
    await db_session.flush()
    with patch.object(cl, "get_tracked_coins", AsyncMock(return_value=["SCAM"])), \
         patch.object(cl, "compute_coin_metrics", AsyncMock(return_value=_low())), \
         patch.object(cl, "ai_review_delist_candidates",
                      AsyncMock(return_value={"SCAM": {"risk": True, "reason": "x"}})) as ai:
        await cl.run_delist_risk_classifier_once(session_maker=_sm(db_session))
    row = (await db_session.execute(select(BlacklistedCoin).where(BlacklistedCoin.symbol == "SCAM"))).scalars().first()
    assert row.reason == "[BLACKLISTED] rugpull"  # untouched
    ai.assert_not_awaited()  # blacklisted coin never even reaches the AI pass


@pytest.mark.asyncio
async def test_restores_recovered_coin(db_session):
    db_session.add(BlacklistedCoin(symbol="OMNI", user_id=None,
                                   reason="[DELIST_RISK] thin volume (was APPROVED)"))
    await db_session.flush()
    with patch.object(cl, "get_tracked_coins", AsyncMock(return_value=["OMNI"])), \
         patch.object(cl, "compute_coin_metrics", AsyncMock(return_value=_high())), \
         patch.object(cl, "ai_review_delist_candidates", AsyncMock(return_value={})):
        stats = await cl.run_delist_risk_classifier_once(session_maker=_sm(db_session))
    assert stats["restored"] == 1
    row = (await db_session.execute(select(BlacklistedCoin).where(BlacklistedCoin.symbol == "OMNI"))).scalars().first()
    assert row.reason == "[APPROVED] (restored from delist-risk watch)"


@pytest.mark.asyncio
async def test_no_candidates_skips_ai_call(db_session):
    db_session.add(BlacklistedCoin(symbol="ETH", user_id=None, reason="[APPROVED] #2 crypto"))
    await db_session.flush()
    with patch.object(cl, "get_tracked_coins", AsyncMock(return_value=["ETH"])), \
         patch.object(cl, "compute_coin_metrics", AsyncMock(return_value=_high())), \
         patch.object(cl, "ai_review_delist_candidates", AsyncMock()) as ai:
        stats = await cl.run_delist_risk_classifier_once(session_maker=_sm(db_session))
    assert stats["candidates"] == 0
    ai.assert_not_awaited()


@pytest.mark.asyncio
async def test_skips_null_reason_blacklist(db_session):
    """REGRESSION: a coin blacklisted via the UI with no reason text stores
    reason=NULL. The classifier must skip it (never reach metrics or AI)."""
    db_session.add(BlacklistedCoin(symbol="DEADCOIN", user_id=None, reason=None))
    await db_session.flush()
    with patch.object(cl, "get_tracked_coins", AsyncMock(return_value=["DEADCOIN"])), \
         patch.object(cl, "compute_coin_metrics", AsyncMock(return_value=_low())), \
         patch.object(cl, "ai_review_delist_candidates", AsyncMock()) as ai:
        await cl.run_delist_risk_classifier_once(session_maker=_sm(db_session))
    row = (await db_session.execute(
        select(BlacklistedCoin).where(BlacklistedCoin.symbol == "DEADCOIN")
    )).scalars().first()
    assert row.reason is None  # untouched
    ai.assert_not_awaited()  # never reached AI


@pytest.mark.asyncio
async def test_completed_run_durably_suppresses_restart_rerun_within_daily_window(db_session):
    completed_at = datetime(2026, 7, 27, 12, 0, tzinfo=timezone.utc)
    db_session.add(BlacklistedCoin(symbol="ETH", user_id=None, reason="[APPROVED] #2 crypto"))
    await db_session.flush()
    metrics = AsyncMock(return_value=_high())
    with patch.object(cl, "get_tracked_coins", AsyncMock(return_value=["ETH"])), \
         patch.object(cl, "compute_coin_metrics", metrics), \
         patch.object(cl, "ai_review_delist_candidates", AsyncMock()) as ai:
        first = await cl.run_delist_risk_classifier_once(
            session_maker=_sm(db_session),
            clock=lambda: completed_at,
        )
        second = await cl.run_delist_risk_classifier_once(
            session_maker=_sm(db_session),
            clock=lambda: completed_at + timedelta(hours=1),
        )

    setting = (await db_session.execute(
        select(Settings).where(Settings.key == cl.DELIST_RISK_LAST_COMPLETED_KEY)
    )).scalars().one()
    assert setting.value == completed_at.isoformat()
    assert first == {"flagged": 0, "restored": 0, "candidates": 0, "delisted": 0}
    assert second == {"flagged": 0, "restored": 0, "candidates": 0, "delisted": 0}
    metrics.assert_awaited_once()
    ai.assert_not_awaited()


@pytest.mark.asyncio
async def test_scheduled_run_bootstraps_missing_marker_without_reclassifying(db_session):
    started_at = datetime(2026, 7, 27, 12, 0, tzinfo=timezone.utc)
    metrics = AsyncMock(return_value=_high())
    tracked = AsyncMock(return_value=["ETH"])

    with patch.object(cl, "get_tracked_coins", tracked), \
         patch.object(cl, "compute_coin_metrics", metrics), \
         patch.object(cl, "ai_review_delist_candidates", AsyncMock()) as ai:
        stats = await cl.run_delist_risk_classifier_once(
            session_maker=_sm(db_session),
            clock=lambda: started_at,
            initialize_missing_cadence=True,
        )

    setting = (await db_session.execute(
        select(Settings).where(Settings.key == cl.DELIST_RISK_LAST_COMPLETED_KEY)
    )).scalars().one()
    assert setting.value == started_at.isoformat()
    assert stats == {"flagged": 0, "restored": 0, "candidates": 0, "delisted": 0}
    tracked.assert_not_awaited()
    metrics.assert_not_awaited()
    ai.assert_not_awaited()


@pytest.mark.asyncio
async def test_due_run_advances_durable_completion_timestamp(db_session):
    due_at = datetime(2026, 7, 27, 12, 0, tzinfo=timezone.utc)
    prior_at = due_at - timedelta(hours=24)
    db_session.add_all([
        Settings(
            key=cl.DELIST_RISK_LAST_COMPLETED_KEY,
            value=prior_at.isoformat(),
            value_type="datetime",
        ),
        BlacklistedCoin(symbol="ETH", user_id=None, reason="[APPROVED] #2 crypto"),
    ])
    await db_session.flush()
    with patch.object(cl, "get_tracked_coins", AsyncMock(return_value=["ETH"])), \
         patch.object(cl, "compute_coin_metrics", AsyncMock(return_value=_high())) as metrics, \
         patch.object(cl, "ai_review_delist_candidates", AsyncMock()):
        await cl.run_delist_risk_classifier_once(
            session_maker=_sm(db_session),
            clock=lambda: due_at,
        )

    setting = (await db_session.execute(
        select(Settings).where(Settings.key == cl.DELIST_RISK_LAST_COMPLETED_KEY)
    )).scalars().one()
    assert setting.value == due_at.isoformat()
    metrics.assert_awaited_once()


@pytest.mark.asyncio
async def test_hourly_due_check_runs_promptly_after_pre_threshold_skip(db_session):
    completed_at = datetime(2026, 7, 26, 12, 0, tzinfo=timezone.utc)
    db_session.add_all([
        Settings(
            key=cl.DELIST_RISK_LAST_COMPLETED_KEY,
            value=completed_at.isoformat(),
            value_type="datetime",
        ),
        BlacklistedCoin(symbol="ETH", user_id=None, reason="[APPROVED] #2 crypto"),
    ])
    await db_session.flush()
    metrics = AsyncMock(return_value=_high())

    with patch.object(cl, "get_tracked_coins", AsyncMock(return_value=["ETH"])), \
         patch.object(cl, "compute_coin_metrics", metrics), \
         patch.object(cl, "ai_review_delist_candidates", AsyncMock()):
        skipped = await cl.run_delist_risk_classifier_once(
            session_maker=_sm(db_session),
            clock=lambda: completed_at + timedelta(hours=22, minutes=30),
        )
        completed = await cl.run_delist_risk_classifier_once(
            session_maker=_sm(db_session),
            clock=lambda: completed_at + timedelta(hours=23, minutes=30),
        )

    setting = (await db_session.execute(
        select(Settings).where(Settings.key == cl.DELIST_RISK_LAST_COMPLETED_KEY)
    )).scalars().one()
    assert setting.value == (completed_at + timedelta(hours=23, minutes=30)).isoformat()
    assert skipped == {"flagged": 0, "restored": 0, "candidates": 0, "delisted": 0}
    assert completed == {"flagged": 0, "restored": 0, "candidates": 0, "delisted": 0}
    metrics.assert_awaited_once()


@pytest.mark.asyncio
async def test_failed_ai_pass_does_not_advance_durable_completion_timestamp(db_session):
    attempted_at = datetime(2026, 7, 27, 12, 0, tzinfo=timezone.utc)
    prior_at = attempted_at - timedelta(hours=24)
    db_session.add_all([
        Settings(
            key=cl.DELIST_RISK_LAST_COMPLETED_KEY,
            value=prior_at.isoformat(),
            value_type="datetime",
        ),
        BlacklistedCoin(symbol="OMNI", user_id=None, reason="[APPROVED] interoperability L2"),
    ])
    await db_session.flush()
    with patch.object(cl, "get_tracked_coins", AsyncMock(return_value=["OMNI"])), \
         patch.object(cl, "compute_coin_metrics", AsyncMock(return_value=_low())), \
         patch.object(
             cl,
             "ai_review_delist_candidates",
             AsyncMock(side_effect=ConnectionError("AI unavailable")),
         ):
        await cl.run_delist_risk_classifier_once(
            session_maker=_sm(db_session),
            clock=lambda: attempted_at,
        )

    setting = (await db_session.execute(
        select(Settings).where(Settings.key == cl.DELIST_RISK_LAST_COMPLETED_KEY)
    )).scalars().one()
    assert setting.value == prior_at.isoformat()


@pytest.mark.asyncio
async def test_book_context_passed_through_to_metrics(db_session):
    """The once-per-run catalog context reaches compute_coin_metrics per coin."""
    from app.services.delist_risk.metrics import BookContext
    db_session.add(BlacklistedCoin(symbol="ETH", user_id=None, reason="[APPROVED] #2 crypto"))
    await db_session.flush()
    ctx = {"ETH": BookContext(symbol="ETH", book_status="online", other_online_books=2)}
    metrics = AsyncMock(return_value=_high())
    with patch.object(cl, "get_tracked_coins", AsyncMock(return_value=["ETH"])), \
         patch.object(cl, "fetch_book_context", AsyncMock(return_value=ctx)), \
         patch.object(cl, "compute_coin_metrics", metrics), \
         patch.object(cl, "ai_review_delist_candidates", AsyncMock()):
        await cl.run_delist_risk_classifier_once(session_maker=_sm(db_session))
    metrics.assert_awaited_once_with("ETH-USD", book_ctx=ctx["ETH"], supply=None)


@pytest.mark.asyncio
async def test_absent_from_catalog_coin_gets_flagged(db_session):
    """A coin gone from the catalog is flagged even with no volume data —
    catalog absence IS data (fail-closed the other way would hide delists)."""
    from app.coinbase_api import public_endpoints
    from app.services.delist_risk.metrics import (
        BookContext, compute_coin_metrics, is_metric_candidate,
    )
    with patch.object(public_endpoints, "get_product_stats",
                      AsyncMock(side_effect=RuntimeError("404"))), \
         patch.object(public_endpoints, "get_current_price",
                      AsyncMock(side_effect=RuntimeError("404"))):
        m = await compute_coin_metrics(
            "GONE-USD", book_ctx=BookContext(symbol="GONE", absent_from_catalog=True), supply=None)
    assert m.has_data is True
    flagged, reasons = is_metric_candidate(m)
    assert flagged is True
    # And the orchestrator confirms + flags it end to end.
    db_session.add(BlacklistedCoin(symbol="GONE", user_id=None, reason="[APPROVED] was fine"))
    await db_session.flush()
    with patch.object(cl, "get_tracked_coins", AsyncMock(return_value=["GONE"])), \
         patch.object(cl, "compute_coin_metrics", AsyncMock(return_value=m)), \
         patch.object(cl, "ai_review_delist_candidates",
                      AsyncMock(return_value={"GONE": {"risk": True, "reason": "gone"}})):
        stats = await cl.run_delist_risk_classifier_once(session_maker=_sm(db_session))
    assert stats["flagged"] == 1


# ---- exchange scope + AI-confirmed delisting ----------------------------------

@pytest.mark.asyncio
async def test_flagged_row_is_stamped_with_exchange_scope(db_session):
    """Rows the classifier flags carry exchange='coinbase'."""
    db_session.add(BlacklistedCoin(symbol="OMNI", user_id=None, reason="[APPROVED] L2"))
    await db_session.flush()
    with patch.object(cl, "get_tracked_coins", AsyncMock(return_value=["OMNI"])), \
         patch.object(cl, "compute_coin_metrics", AsyncMock(return_value=_low())), \
         patch.object(cl, "ai_review_delist_candidates",
                      AsyncMock(return_value={"OMNI": {"risk": True, "reason": "x"}})):
        await cl.run_delist_risk_classifier_once(session_maker=_sm(db_session))
    row = (await db_session.execute(select(BlacklistedCoin).where(BlacklistedCoin.symbol == "OMNI"))).scalars().first()
    assert row.reason.startswith("[DELIST_RISK]")
    assert row.exchange == "coinbase"


@pytest.mark.asyncio
async def test_binance_run_is_noop_until_wired(db_session):
    """A non-coinbase run must not read, write, or bill AI (metrics are Coinbase-wired)."""
    db_session.add(BlacklistedCoin(symbol="OMNI", user_id=None, reason="[APPROVED] L2"))
    await db_session.flush()
    with patch.object(cl, "get_tracked_coins", AsyncMock()) as tracked, \
         patch.object(cl, "compute_coin_metrics", AsyncMock()) as metrics, \
         patch.object(cl, "ai_review_delist_candidates", AsyncMock()) as ai:
        stats = await cl.run_delist_risk_classifier_once(session_maker=_sm(db_session), exchange="binance")
    assert stats == {"flagged": 0, "restored": 0, "candidates": 0, "delisted": 0}
    tracked.assert_not_awaited()
    metrics.assert_not_awaited()
    ai.assert_not_awaited()
    row = (await db_session.execute(select(BlacklistedCoin).where(BlacklistedCoin.symbol == "OMNI"))).scalars().first()
    assert row.reason == "[APPROVED] L2"
    assert row.exchange is None


@pytest.mark.asyncio
async def test_ai_confirmed_delisted_becomes_scoped_blacklist(db_session):
    """AI-confirmed actually-delisted coins are blacklisted (exchange-scoped)."""
    db_session.add(BlacklistedCoin(symbol="GONE", user_id=None, reason="[APPROVED] once fine"))
    await db_session.flush()
    with patch.object(cl, "get_tracked_coins", AsyncMock(return_value=["GONE"])), \
         patch.object(cl, "compute_coin_metrics", AsyncMock(return_value=_low())), \
         patch.object(cl, "ai_review_delist_candidates", AsyncMock(return_value={
             "GONE": {"risk": True, "delisted": True, "reason": "delisting completed Jan 5"}})):
        stats = await cl.run_delist_risk_classifier_once(session_maker=_sm(db_session))
    assert stats["delisted"] == 1
    row = (await db_session.execute(select(BlacklistedCoin).where(BlacklistedCoin.symbol == "GONE"))).scalars().first()
    assert row.exchange == "coinbase"
    assert "Coinbase" in row.reason
    assert "(was APPROVED)" in row.reason
    assert not row.reason.startswith("[")


@pytest.mark.asyncio
async def test_ai_delisted_never_touches_human_blacklist(db_session):
    """A human NULL-reason ban stays final even when AI says delisted."""
    db_session.add(BlacklistedCoin(symbol="SCAM", user_id=None, reason=None))
    await db_session.flush()
    with patch.object(cl, "get_tracked_coins", AsyncMock(return_value=["SCAM"])), \
         patch.object(cl, "compute_coin_metrics", AsyncMock(return_value=_low())), \
         patch.object(cl, "ai_review_delist_candidates", AsyncMock(return_value={
             "SCAM": {"risk": True, "delisted": True, "reason": "x"}})) as ai:
        await cl.run_delist_risk_classifier_once(session_maker=_sm(db_session))
    row = (await db_session.execute(select(BlacklistedCoin).where(BlacklistedCoin.symbol == "SCAM"))).scalars().first()
    assert row.reason is None
    ai.assert_not_awaited()


@pytest.mark.asyncio
async def test_delisted_blacklist_row_is_never_auto_restored(db_session):
    """AI-blacklisted rows are final: healthy metrics must not restore or re-flag them."""
    db_session.add(BlacklistedCoin(symbol="GONE", user_id=None, exchange="coinbase",
                                   reason="Delisted from Coinbase per AI review: gone (was APPROVED)"))
    await db_session.flush()
    with patch.object(cl, "get_tracked_coins", AsyncMock(return_value=["GONE"])), \
         patch.object(cl, "compute_coin_metrics", AsyncMock(return_value=_high())), \
         patch.object(cl, "ai_review_delist_candidates", AsyncMock(return_value={})):
        stats = await cl.run_delist_risk_classifier_once(session_maker=_sm(db_session))
    assert stats["restored"] == 0
    assert stats["flagged"] == 0
    row = (await db_session.execute(select(BlacklistedCoin).where(BlacklistedCoin.symbol == "GONE"))).scalars().first()
    assert row.reason.startswith("Delisted from Coinbase")


@pytest.mark.asyncio
async def test_failed_ai_attempt_throttles_retries_for_the_daily_window(db_session):
    """No AI credits: the AI pass fails every time. A failed attempt must still
    hold off the next run for the daily window, or every hourly tick re-scans
    ~450 coins against Coinbase's public API (shared with live trading) only to
    fail at the AI step again. Completion stays unadvanced."""
    attempted_at = datetime(2026, 9, 25, 7, 0, tzinfo=timezone.utc)
    prior_at = attempted_at - timedelta(days=21)
    db_session.add_all([
        Settings(key=cl.DELIST_RISK_LAST_COMPLETED_KEY, value=prior_at.isoformat(), value_type="datetime"),
        BlacklistedCoin(symbol="OMNI", user_id=None, reason="[APPROVED] interoperability L2"),
    ])
    await db_session.flush()
    metrics = AsyncMock(return_value=_low())
    with patch.object(cl, "get_tracked_coins", AsyncMock(return_value=["OMNI"])), \
         patch.object(cl, "compute_coin_metrics", metrics), \
         patch.object(cl, "ai_review_delist_candidates",
                      AsyncMock(side_effect=RuntimeError("credit balance is too low"))):
        await cl.run_delist_risk_classifier_once(session_maker=_sm(db_session), clock=lambda: attempted_at)
        assert metrics.await_count == 1
        await cl.run_delist_risk_classifier_once(
            session_maker=_sm(db_session), clock=lambda: attempted_at + timedelta(hours=1),
        )
        assert metrics.await_count == 1, "second hourly tick re-scanned despite a fresh failed attempt"
        await cl.run_delist_risk_classifier_once(
            session_maker=_sm(db_session), clock=lambda: attempted_at + timedelta(hours=23, minutes=5),
        )
        assert metrics.await_count == 2, "a new attempt is allowed once the daily window passes"

    completed = (await db_session.execute(
        select(Settings).where(Settings.key == cl.DELIST_RISK_LAST_COMPLETED_KEY)
    )).scalars().one()
    assert completed.value == prior_at.isoformat()


def test_parse_prior_category_reads_last_suffix_at_end():
    from app.services.delist_risk.prior_category import replace_trailing_prior
    r = "liquidity (was MEME) risk (was BORDERLINE)"
    assert cl.parse_prior_category(r) == "BORDERLINE"
    # recovery path agrees with refresh: the refreshed prior is the one parsed
    assert cl.parse_prior_category(replace_trailing_prior(r, "APPROVED")) == "APPROVED"


def test_parse_prior_category_ignores_was_not_at_end():
    assert cl.parse_prior_category("[DELIST_RISK] x (was APPROVED) trailing") is None
