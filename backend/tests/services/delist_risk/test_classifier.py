"""Tests for the delist-risk classifier — pure helpers + the orchestrator's
precedence, flagging, restore, and cost-gating behavior."""
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from app.models import BlacklistedCoin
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
