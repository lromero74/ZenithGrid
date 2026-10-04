"""Collapse-risk persistence + the trader's new-deal gate."""
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services.delist_risk import classifier as cl
from app.services.delist_risk import collapse_store as cs
from app.services.delist_risk.collapse_signals import COLLAPSE_BLOCK_SCORE, CollapseSignals
from app.services.delist_risk.metrics import CoinMetrics
from app.trading_engine.signal_processor import buy_decision as bd
from app.trading_engine.signal_processor import collapse_gate as cg
from app.trading_engine.trade_context import TradeContext

NOW = datetime(2026, 10, 3, 12, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _fresh_cache():
    cs.reset_collapse_cache()
    yield
    cs.reset_collapse_cache()


def _coin(score):
    return {"score": score, "signals": ["ath_drawdown", "downtrend"], "reasons": ["r1", "r2"]}


async def _save(db, coins, at=NOW):
    await cs.save_collapse_risk(db, coins, at)
    await db.flush()


def test_block_cutoff_is_five():
    assert COLLAPSE_BLOCK_SCORE == 5


@pytest.mark.asyncio
async def test_blocks_at_five_and_above(db_session):
    await _save(db_session, {"ROBO": _coin(5), "GWEI": _coin(6)})
    for sym in ("ROBO", "GWEI"):
        assert (await cs.get_new_deal_block(db_session, sym, NOW)) is not None
    assert "ath_drawdown" in (await cs.get_new_deal_block(db_session, "robo", NOW)).describe()


@pytest.mark.asyncio
async def test_allows_at_four_and_unknown_coin(db_session):
    await _save(db_session, {"WATCH": _coin(4), "LOW": _coin(3)})
    assert await cs.get_new_deal_block(db_session, "WATCH", NOW) is None
    assert await cs.get_new_deal_block(db_session, "LOW", NOW) is None
    assert await cs.get_new_deal_block(db_session, "BTC", NOW) is None


@pytest.mark.asyncio
async def test_stale_data_fails_open(db_session):
    await _save(db_session, {"ROBO": _coin(6)}, at=NOW - timedelta(hours=49))
    assert await cs.get_new_deal_block(db_session, "ROBO", NOW) is None
    cs.reset_collapse_cache()
    await _save(db_session, {"ROBO": _coin(6)}, at=NOW - timedelta(hours=47))
    assert await cs.get_new_deal_block(db_session, "ROBO", NOW) is not None


@pytest.mark.asyncio
async def test_missing_or_malformed_payload_fails_open(db_session):
    assert await cs.get_new_deal_block(db_session, "ROBO", NOW) is None
    from app.models import Settings
    db_session.add(Settings(key=cs.COLLAPSE_RISK_KEY, value="{not json", value_type="json"))
    await db_session.flush()
    cs.reset_collapse_cache()
    assert await cs.get_new_deal_block(db_session, "ROBO", NOW) is None


@pytest.mark.asyncio
async def test_save_overwrites_previous_day(db_session):
    await _save(db_session, {"ROBO": _coin(5)})
    await _save(db_session, {"OTHER": _coin(5)})
    assert await cs.get_new_deal_block(db_session, "ROBO", NOW) is None
    assert await cs.get_new_deal_block(db_session, "OTHER", NOW) is not None


@pytest.mark.asyncio
async def test_classifier_persists_flagged_scores(db_session):
    from app.models import BlacklistedCoin
    db_session.add(BlacklistedCoin(symbol="ROBO", user_id=None, reason="[APPROVED] x"))
    await db_session.flush()
    m = CoinMetrics(product_id="ROBO-USD", volume_24h_usd=1e9, has_data=True)
    m.collapse = CollapseSignals(signals=["ath_drawdown", "downtrend", "young_listing", "low_circulating"],
                                 reasons=["a", "b", "c", "d"], score=5, flagged=True)
    sm = MagicMock()
    sm.return_value.__aenter__ = AsyncMock(return_value=db_session)
    sm.return_value.__aexit__ = AsyncMock(return_value=False)
    with patch.object(cl, "get_tracked_coins", AsyncMock(return_value=["ROBO"])), \
         patch.object(cl, "fetch_book_context", AsyncMock(return_value={})), \
         patch.object(cl, "fetch_supply_table", AsyncMock(return_value={})), \
         patch.object(cl, "compute_coin_metrics", AsyncMock(return_value=m)):
        await cl.run_delist_risk_classifier_once(session_maker=sm, clock=lambda: NOW)
    cs.reset_collapse_cache()
    blk = await cs.get_new_deal_block(db_session, "ROBO", NOW)
    assert blk is not None and blk.score == 5


def _ctx(product="ROBO-USD", active=True):
    bot = MagicMock(is_active=active, soft_ceiling_effective_max=None)
    strategy = MagicMock()
    strategy.should_buy = AsyncMock(return_value=(False, 0, "no signal"))
    return TradeContext(db=MagicMock(), exchange=MagicMock(), trading_client=MagicMock(), bot=bot,
                        product_id=product, current_price=1.0, strategy=strategy)


def _gate_patches(risk):
    return (
        patch.object(bd, "_run_new_position_preflight", AsyncMock(return_value=(False, "", 0))),
        patch.object(bd, "_evaluate_blacklist_category", AsyncMock(return_value=(True, "APPROVED", ""))),
        # get_new_deal_block moved to collapse_gate when that module was split
        # out of buy_decision; patch it where the gate now resolves it.
        patch.object(cg, "get_new_deal_block", AsyncMock(return_value=risk)),
    )


@pytest.mark.asyncio
async def test_new_deal_gate_blocks_with_visible_reason():
    risk = cs.CollapseRisk(5, ["ath_drawdown", "downtrend"], [], NOW)
    ctx = _ctx()
    p1, p2, p3 = _gate_patches(risk)
    with p1, p2, p3:
        ok, amount, reason = await bd._decide_buy(ctx, {"price": 1.0}, None, 100.0, None)
    assert ok is False and amount == 0
    assert "collapse risk 5" in reason and "ath_drawdown" in reason and reason.startswith("skipped")
    ctx.strategy.should_buy.assert_not_awaited()


@pytest.mark.asyncio
async def test_new_deal_gate_passes_when_not_blocked():
    ctx = _ctx()
    p1, p2, p3 = _gate_patches(None)
    with p1, p2, p3:
        await bd._decide_buy(ctx, {"price": 1.0}, None, 100.0, None)
    ctx.strategy.should_buy.assert_awaited()


@pytest.mark.asyncio
async def test_existing_deal_dca_never_consults_collapse_gate():
    ctx = _ctx()
    gate = AsyncMock(return_value=cs.CollapseRisk(9, ["x"], [], NOW))
    with patch.object(cg, "get_new_deal_block", gate), \
         patch.object(bd, "_decide_buy_dca", AsyncMock(return_value=(True, 5.0, "dca"))) as dca, \
         patch.object(bd, "get_product_minimums", AsyncMock(return_value={})):
        res = await bd._decide_buy(ctx, {"price": 1.0}, MagicMock(), 100.0, None)
    assert res == (True, 5.0, "dca")
    dca.assert_awaited()
    gate.assert_not_awaited()


@pytest.mark.asyncio
async def test_new_deal_gate_error_fails_open_and_buy_proceeds():
    ctx = _ctx()
    p1, p2, _ = _gate_patches(None)
    with p1, p2, patch.object(cg, "get_new_deal_block", AsyncMock(side_effect=RuntimeError("redis down"))):
        await bd._decide_buy(ctx, {"price": 1.0}, None, 100.0, None)
    ctx.strategy.should_buy.assert_awaited()


@pytest.mark.asyncio
async def test_new_deal_gate_error_warns_once_per_interval():
    cg._reset_collapse_warn()
    ctx = _ctx()
    p1, p2, _ = _gate_patches(None)
    with p1, p2, patch.object(cg, "get_new_deal_block", AsyncMock(side_effect=RuntimeError("x"))), \
         patch.object(cg.logger, "warning") as warn:
        for _ in range(3):
            await bd._decide_buy(ctx, {"price": 1.0}, None, 100.0, None)
    assert warn.call_count == 1


def test_sell_path_does_not_consult_collapse_gate():
    from app.trading_engine.signal_processor import sell_decision
    assert not hasattr(sell_decision, "get_new_deal_block")


@pytest.mark.asyncio
@pytest.mark.parametrize("coins", [[1, 2], "oops", None, 5])
async def test_non_dict_coins_payload_fails_open(db_session, coins):
    cs._cache = (__import__("time").monotonic(), {"computed_at": NOW.isoformat(), "coins": coins})
    assert await cs.get_collapse_risks(db_session, NOW) == {}
    assert await cs.get_new_deal_block(db_session, "ROBO", NOW) is None
