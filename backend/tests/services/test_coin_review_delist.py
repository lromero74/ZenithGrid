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


def test_delist_prompt_covers_compliance_migration_and_freshness():
    """The AI pass must ask about the non-liquidity delist axes: regulatory /
    compliance pressure, token migrations / swaps / redenominations (the old
    ticker dies on purpose), pair-level wind-down, and a freshness rule that
    the provided metrics outrank training memory."""
    prompt = svc.DELIST_REVIEW_PROMPT
    lowered = prompt.lower()
    assert "regulat" in lowered or "compliance" in lowered
    assert "migrat" in lowered or "swap" in lowered
    assert "training" in lowered or "knowledge cutoff" in lowered
    assert "{as_of_date}" in prompt


@pytest.mark.asyncio
async def test_ai_pass_injects_current_date_into_prompt():
    """The prompt carries today's date so the model reasons about recency."""
    from app.utils.timeutil import utcnow
    call_func = AsyncMock(return_value=json.dumps({"OMNI": {"risk": "no", "reason": "fine"}}))
    with patch.object(svc, "_resolve_ai_call_func", AsyncMock(return_value=("claude", call_func))):
        await svc.ai_review_delist_candidates({"OMNI": ["low 24h volume"]})
    sent_prompt = call_func.await_args.args[0]
    # Production stamps UTC (utcnow); a local date.today() disagrees near the
    # UTC-midnight boundary for timezones west of Greenwich.
    assert utcnow().date().isoformat() in sent_prompt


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


def test_delist_prompt_asks_about_confirmed_delisting():
    """The AI pass must ask whether the coin is ALREADY delisted (catalog
    absence, completed delistings, delist news) — not just at-risk."""
    lowered = svc.DELIST_REVIEW_PROMPT.lower()
    assert "delist" in lowered
    assert "delisted" in lowered
    assert '"delisted"' in svc.DELIST_REVIEW_PROMPT


@pytest.mark.asyncio
async def test_ai_pass_parses_delisted_flag_with_safe_default():
    """delisted yes/no parses to bool; absent field defaults to False so old
    cached responses never blacklist."""
    call_func = AsyncMock(return_value=json.dumps({
        "GONE": {"risk": "yes", "delisted": "yes", "reason": "delisting completed"},
        "OMNI": {"risk": "yes", "reason": "thin volume"},
    }))
    with patch.object(svc, "_resolve_ai_call_func", AsyncMock(return_value=("claude", call_func))):
        out = await svc.ai_review_delist_candidates({"GONE": ["gone from catalog"], "OMNI": ["low volume"]})
    assert out["GONE"]["delisted"] is True
    assert out["OMNI"]["delisted"] is False


# --- Fresh review refreshes the stored prior of DELIST_RISK rows -------------

def _sm_for(db_session):
    def _sm():
        class _Ctx:
            async def __aenter__(self_):
                return db_session

            async def __aexit__(self_, *a):
                return False
        return _Ctx()
    return _sm


async def _review(db_session, rows, analysis):
    """Seed rows [(symbol, reason, user_id)], run the review, return (stats, {symbol: row})."""
    from sqlalchemy import select
    from app.models import BlacklistedCoin
    for sym, reason, uid in rows:
        db_session.add(BlacklistedCoin(symbol=sym, user_id=uid, reason=reason))
    await db_session.flush()
    stats = await svc.update_coin_statuses(analysis, session_maker=_sm_for(db_session))
    got = (await db_session.execute(select(BlacklistedCoin))).scalars().all()
    return stats, {(r.symbol, r.user_id): r for r in got}


_DR = "[DELIST_RISK] thin volume; low depth — slowing dev (was {})"


@pytest.mark.asyncio
async def test_delist_risk_prior_refreshed_prefix_and_metrics_preserved(db_session):
    old = _DR.format("APPROVED")
    stats, rows = await _review(db_session, [("OMNI", old, None)],
                                {"OMNI": {"category": "QUESTIONABLE", "reason": "x"}})
    new = rows[("OMNI", None)].reason
    assert new == old[: -len("APPROVED)")] + "QUESTIONABLE)"
    assert new.startswith("[DELIST_RISK] thin volume; low depth — slowing dev (was ")
    assert stats["prior_refreshed"] == 1
    assert stats["updated"] == 0


@pytest.mark.asyncio
async def test_delist_risk_prior_equal_is_unchanged(db_session):
    old = _DR.format("MEME")
    stats, rows = await _review(db_session, [("OMNI", old, None)],
                                {"OMNI": {"category": "MEME", "reason": "x"}})
    assert rows[("OMNI", None)].reason == old
    assert stats["unchanged"] == 1
    assert stats["prior_refreshed"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("old", [
    "[DELIST_RISK] thin volume",                      # no suffix
    "[DELIST_RISK] thin volume (was NONE)",           # NONE prior
    "[DELIST_RISK] thin (was APPROVED) trailing",     # suffix not at the end
    "[BLACKLISTED] scam (was APPROVED)",              # human blacklist
    None,                                             # NULL reason
])
async def test_untouched_rows(db_session, old):
    stats, rows = await _review(db_session, [("OMNI", old, None)],
                                {"OMNI": {"category": "MEME", "reason": "x"}})
    assert rows[("OMNI", None)].reason == old
    assert stats["prior_refreshed"] == 0
    assert stats["updated"] == 0


@pytest.mark.asyncio
async def test_blacklisted_fresh_category_not_written_to_prior(db_session):
    old = _DR.format("APPROVED")
    stats, rows = await _review(db_session, [("OMNI", old, None)],
                                {"OMNI": {"category": "BLACKLISTED", "reason": "scam"}})
    assert rows[("OMNI", None)].reason == old
    assert stats["prior_refreshed"] == 0


@pytest.mark.asyncio
async def test_user_owned_delist_risk_row_untouched(db_session):
    old = _DR.format("APPROVED")
    stats, rows = await _review(db_session, [("OMNI", old, 7)],
                                {"OMNI": {"category": "MEME", "reason": "x"}})
    assert rows[("OMNI", 7)].reason == old
    assert stats["prior_refreshed"] == 0


@pytest.mark.asyncio
async def test_prior_refresh_respects_500_char_cap(db_session):
    # Body fills the cap exactly with a short prior; a longer category would overflow.
    body = "[DELIST_RISK] " + "m" * (500 - len("[DELIST_RISK] ") - len(" (was MEME)"))
    old = f"{body} (was MEME)"
    assert len(old) == 500
    stats, rows = await _review(db_session, [("OMNI", old, None)],
                                {"OMNI": {"category": "QUESTIONABLE", "reason": "x"}})
    assert len(rows[("OMNI", None)].reason) <= 500
    assert rows[("OMNI", None)].reason == old
    assert stats["prior_refreshed"] == 0


@pytest.mark.asyncio
async def test_recovery_uses_refreshed_prior(db_session):
    from app.services.delist_risk.classifier import build_delist_reason, parse_prior_category
    old = build_delist_reason(["low volume", "thin book"], "slowing", "APPROVED")
    stats, rows = await _review(db_session, [("OMNI", old, None)],
                                {"OMNI": {"category": "BORDERLINE", "reason": "x"}})
    assert parse_prior_category(rows[("OMNI", None)].reason) == "BORDERLINE"
    assert stats["prior_refreshed"] == 1
