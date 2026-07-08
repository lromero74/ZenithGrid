"""Tests for the delist-risk additions to coin_review_service: the AI
fundamentals pass (gated, parsed) and the DELIST_RISK precedence guard."""
import json
from unittest.mock import AsyncMock, patch

import pytest

from app.services import coin_review_service as svc


@pytest.mark.asyncio
async def test_empty_candidates_makes_no_ai_call():
    """Cost guard: no metric candidates → no AI call, empty result."""
    resolver = AsyncMock()
    with patch.object(svc, "_resolve_ai_call_func", resolver):
        out = await svc.ai_review_delist_candidates({})
    assert out == {}
    resolver.assert_not_awaited()


@pytest.mark.asyncio
async def test_ai_pass_parses_risk_yes_no():
    """Parses the AI verdict into a bool risk + reason for each candidate."""
    call_func = AsyncMock(return_value=json.dumps({
        "OMNI": {"risk": "yes", "reason": "thin volume, slowing dev"},
        "ETH": {"risk": "no", "reason": "healthy, temporary dip"},
    }))
    with patch.object(svc, "_resolve_ai_call_func", AsyncMock(return_value=("claude", call_func))):
        out = await svc.ai_review_delist_candidates({"OMNI": ["low 24h volume"], "ETH": ["low 24h volume"]})
    assert out["OMNI"]["risk"] is True
    assert out["ETH"]["risk"] is False
    assert "thin volume" in out["OMNI"]["reason"]
    call_func.assert_awaited_once()


@pytest.mark.asyncio
async def test_general_review_does_not_clobber_delist_risk(db_session):
    """Precedence: a coin the classifier tagged [DELIST_RISK] is left untouched
    by the general fundamentals review (would otherwise be re-set to APPROVED)."""
    from app.models import BlacklistedCoin
    db_session.add(BlacklistedCoin(symbol="OMNI", user_id=None,
                                   reason="[DELIST_RISK] thin volume (was APPROVED)"))
    await db_session.flush()

    def _sm():
        class _Ctx:
            async def __aenter__(self_):
                return db_session

            async def __aexit__(self_, *a):
                return False
        return _Ctx()

    # General review wants to set OMNI back to APPROVED — must be ignored.
    stats = await svc.update_coin_statuses(
        {"OMNI": {"category": "APPROVED", "reason": "interoperability L2"}},
        session_maker=_sm,
    )
    from sqlalchemy import select
    row = (await db_session.execute(
        select(BlacklistedCoin).where(BlacklistedCoin.symbol == "OMNI")
    )).scalars().first()
    assert row.reason.startswith("[DELIST_RISK]")  # untouched
    assert stats["updated"] == 0
