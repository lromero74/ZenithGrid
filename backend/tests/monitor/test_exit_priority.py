"""Guard: open-position exits are evaluated first and cannot be starved by a slow new-pair scan."""
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.monitor import bot_runner
from app.monitor.bot_runner import _process_pairs_sequentially


def _bot():
    bot = MagicMock()
    bot.id = 1
    bot.strategy_config = {"max_concurrent_deals": 5}
    return bot


def _position(product_id):
    p = MagicMock()
    p.product_id = product_id
    return p


def _runner():
    r = MagicMock()
    r._pair_concurrency = 1  # serial: ordering is observable
    return r


def _patches(fake_pair):
    sm = MagicMock()
    sm.return_value.__aenter__ = AsyncMock(return_value=MagicMock())
    sm.return_value.__aexit__ = AsyncMock(return_value=False)
    return (
        patch("app.monitor.bot_runner._process_bot_pair", side_effect=fake_pair),
        patch("app.monitor.bot_runner.compute_pair_processing_delay", return_value=0),
        patch("app.monitor.bot_runner.async_session_maker", sm),
    )


@pytest.mark.asyncio
async def test_open_position_pairs_evaluated_before_new_pairs():
    order = []

    async def fake_pair(_m, _db, _bot, product_id, **_kw):
        order.append(product_id)
        return {"pair": product_id}

    # new pairs listed FIRST on purpose
    pairs = ["NEW1-USD", "NEW2-USD", "HELD-USD"]
    p1, p2, p3 = _patches(fake_pair)
    with p1, p2, p3:
        result = await _process_pairs_sequentially(
            _runner(), _bot(), pairs, [_position("HELD-USD")], skip_ai_analysis=False)
    assert order[0] == "HELD-USD"
    assert set(result) == set(pairs)


@pytest.mark.asyncio
async def test_slow_new_pair_scan_does_not_delay_or_skip_exits():
    done = []
    hang = asyncio.Event()

    async def fake_pair(_m, _db, _bot, product_id, **_kw):
        if product_id.startswith("NEW"):
            await hang.wait()  # never completes
        done.append(product_id)
        return {"pair": product_id}

    pairs = ["NEW1-USD", "HELD-USD", "NEW2-USD"]
    p1, p2, p3 = _patches(fake_pair)
    with p1, p2, p3, patch.object(bot_runner, "NEW_PAIR_SCAN_TIMEOUT_SECONDS", 0.2):
        result = await asyncio.wait_for(
            _process_pairs_sequentially(
                _runner(), _bot(), pairs, [_position("HELD-USD")], skip_ai_analysis=False),
            timeout=5,
        )
    assert done == ["HELD-USD"]
    assert "HELD-USD" in result and "NEW1-USD" not in result


@pytest.mark.asyncio
async def test_exit_phase_has_its_own_budget_and_scan_still_runs():
    hang = asyncio.Event()
    done = []

    async def fake_pair(_m, _db, _bot, product_id, **_kw):
        if product_id == "HELD-USD":
            await hang.wait()
        done.append(product_id)
        return {"pair": product_id}

    p1, p2, p3 = _patches(fake_pair)
    with p1, p2, p3, patch.object(bot_runner, "EXIT_PHASE_TIMEOUT_SECONDS", 0.2):
        await asyncio.wait_for(
            _process_pairs_sequentially(
                _runner(), _bot(), ["HELD-USD", "NEW1-USD"], [_position("HELD-USD")], skip_ai_analysis=False),
            timeout=5,
        )
    assert done == ["NEW1-USD"]
