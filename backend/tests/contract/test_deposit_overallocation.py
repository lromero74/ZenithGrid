"""Deposit-overallocation contract: fresh deposits must not fund new base orders.

MECHANISM (verified against current code): the soft ceiling is f(live
aggregate) — ``Bot.get_reserved_balance`` returns ``budget% x aggregate`` and
``calculate_soft_ceiling`` floors ``budget / per-deal`` into ``max_deals`` —
so a fresh deposit jumps the ceiling before the rebalancer moves funds. The
overweight/rebalance fence exists ONLY in scanner pair-narrowing
(``app.monitor.scannable_pairs``); the sequential entry funnel
(``_run_new_position_preflight``) has NO gate check, so any pair the scanner
still hands over (or any direct funnel entry) opens a new base order on the
deposit-inflated ceiling.

RED-FIRST: every test below asserts the DESIRED fenced behavior and FAILS on
current code (that failure is the proof of the hole). The fix — fence new
base orders in the funnel while rebalance-pending, ceiling inputs from TARGET
allocation, recompute-then-commit/hysteresis, per-account scope, UI surface,
timeout + loud log — must flip them green WITHOUT blocking exits or DCA on
existing positions.

No new helper names are used (only existing ``rebalancer_gates``,
``calculate_soft_ceiling`` and ``_run_new_position_preflight`` symbols, all
confirmed via ``scripts/symbol_registry.py --check``); no invented exchange
behavior (real ``Bot``/``Position`` rows on the contract-test in-memory
SQLite DB; only the exchange minimums lookup and the dynamic-ceiling decay
pass-through are stubbed, both external to the mechanism under test).
"""

import logging
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.models import Bot, Position
from app.services.rebalance import rebalancer_gates
from app.services.rebalance.rebalancer_gates import (
    clear_gated,
    is_rebalancer_gated,
    mark_gated,
)
from app.trading_engine.signal_processor import buy_decision
from app.trading_engine.signal_processor._shared import calculate_soft_ceiling
from app.trading_engine.signal_processor.buy_decision import (
    _decide_buy,
    _run_new_position_preflight,
)
from app.trading_engine.signal_processor import _shared as shared
from app.trading_engine.signal_processor.buy_ceiling_reservation import (
    _bot_ceiling_reservations,
    _ceiling_reservation_ctx,
)
from app.trading_engine.trade_context import TradeContext

# ---- Shared fixture knobs -------------------------------------------------
# min_quote=10 USD x multiplier 4.0 (base + 3x100% SOs) -> $40 per full deal.
# budget 10%: $1000 aggregate -> $100 -> ceiling 2; $2000 -> $200 -> ceiling 5.
STRATEGY_CONFIG = {
    "max_concurrent_deals": 5,
    "max_safety_orders": 3,
    "safety_order_percentage": 100.0,
    "deal_cooldown_seconds": 0,
    "enable_soft_ceiling": True,
}
STUB_MIN_QUOTE = 10.0
AGG_BEFORE = 1000.0
AGG_AFTER_DEPOSIT = 2000.0


@pytest.fixture(autouse=True)
def _isolate_gate_state():
    """Gate sets, ceiling-slot reservations and the reservation contextvar are
    process-global: reset them around every test so bot ids reused by the
    per-test in-memory DB cannot leak fence state across tests."""
    rebalancer_gates._gated_bots.clear()
    rebalancer_gates._overweight_bots.clear()
    _bot_ceiling_reservations.clear()
    token = _ceiling_reservation_ctx.set(None)
    yield
    rebalancer_gates._gated_bots.clear()
    rebalancer_gates._overweight_bots.clear()
    _bot_ceiling_reservations.clear()
    _ceiling_reservation_ctx.reset(token)


@pytest.fixture
def _stable_ceiling(monkeypatch):
    """Hold the ceiling inputs the mechanism test does not vary: exchange
    minimums ($10 quote) and dynamic-decay as pure pass-through."""
    monkeypatch.setattr(
        shared, "largest_quote_minimum", AsyncMock(return_value=STUB_MIN_QUOTE),
    )

    async def _no_decay(db, bot, effective_max, user_max):
        return effective_max

    monkeypatch.setattr(shared, "apply_dynamic_ceiling", _no_decay)


async def _make_bot(db_session, *, account_id=11, user_id=1, name="deposit-hole-bot"):
    bot = Bot(
        user_id=user_id,
        account_id=account_id,
        name=name,
        strategy_type="macd_dca",
        strategy_config=dict(STRATEGY_CONFIG),
        product_ids=["ETH-USD"],
        budget_percentage=10.0,
        is_active=True,
    )
    db_session.add(bot)
    await db_session.commit()
    await db_session.refresh(bot)
    return bot


def _make_ctx(db_session, bot, *, strategy=None):
    # Deposit-fence double stands in for a paper exchange (safeguard off);
    # these tests vary the deposit fence, not the volume gate.
    exchange = MagicMock()
    exchange.is_paper_trading = MagicMock(return_value=True)
    return TradeContext(
        db=db_session,
        exchange=exchange,
        trading_client=MagicMock(),
        bot=bot,
        product_id="ETH-USD",
        current_price=3000.0,
        strategy=strategy or SimpleNamespace(config=dict(STRATEGY_CONFIG)),
    )


async def test_deposit_jumps_ceiling_but_gated_funnel_must_block_new_base(
    db_session, _stable_ceiling,
):
    """(a) $1000 -> $2000 deposit jumps the ceiling 2 -> 5 AND the funnel must
    refuse the new base order while the bot is rebalance-pending (gated)."""
    bot = await _make_bot(db_session)
    ctx = _make_ctx(db_session, bot)

    ceiling_before = await calculate_soft_ceiling(ctx, AGG_BEFORE)
    ceiling_after = await calculate_soft_ceiling(ctx, AGG_AFTER_DEPOSIT)
    assert ceiling_after > ceiling_before  # the live-aggregate mechanism

    mark_gated(bot.id)
    assert is_rebalancer_gated(bot.id)

    blocked, reason, _ = await _run_new_position_preflight(
        ctx, AGG_AFTER_DEPOSIT, None,
    )
    assert blocked is True
    assert "rebalanc" in reason.lower()


async def test_ceiling_holds_on_idle_cash_while_rebalance_pending(
    db_session, _stable_ceiling,
):
    """(b) With a rebalancer target configured, idle deposit cash must not
    raise the ceiling: recompute-then-commit/hysteresis keeps the ceiling at
    its pre-deposit (post-rebalance-supportable) level while gated."""
    bot = await _make_bot(db_session)
    bot.bot_rebalancer_enabled = True
    bot.bot_rebalancer_target_pct = 20.0
    await db_session.commit()
    ctx = _make_ctx(db_session, bot)

    ceiling_before = await calculate_soft_ceiling(ctx, AGG_BEFORE)
    mark_gated(bot.id)
    ceiling_gated = await calculate_soft_ceiling(ctx, AGG_AFTER_DEPOSIT)
    assert ceiling_gated == ceiling_before


async def test_fence_is_scoped_per_account_id(db_session, _stable_ceiling):
    """(c) Gating account 11 blocks its bot's new base orders; a second
    account of the same user and another user's account are unaffected."""
    bot_a = await _make_bot(db_session, account_id=11, user_id=1, name="bot-a")
    bot_b = await _make_bot(db_session, account_id=22, user_id=1, name="bot-b")
    bot_c = await _make_bot(db_session, account_id=33, user_id=2, name="bot-c")

    mark_gated(bot_a.id)

    blocked_a, reason_a, _ = await _run_new_position_preflight(
        _make_ctx(db_session, bot_a), AGG_AFTER_DEPOSIT, None,
    )
    assert blocked_a is True
    assert "rebalanc" in reason_a.lower()

    for other in (bot_b, bot_c):
        blocked, _, _ = await _run_new_position_preflight(
            _make_ctx(db_session, other), AGG_AFTER_DEPOSIT, None,
        )
        assert blocked is False
        clear_gated(other.id)


async def test_fence_blocks_new_base_but_spares_dca_and_exits(
    db_session, _stable_ceiling, monkeypatch,
):
    """(d) Under the fence: a NEW base order is refused, while DCA on an
    existing position is still admitted and the exit path is untouched (the
    sell side never enters the new-position preflight)."""
    bot = await _make_bot(db_session)
    ctx = _make_ctx(db_session, bot)
    mark_gated(bot.id)

    blocked, reason, _ = await _run_new_position_preflight(
        ctx, AGG_AFTER_DEPOSIT, None,
    )
    assert blocked is True
    assert "rebalanc" in reason.lower()

    position = Position(
        bot_id=bot.id,
        account_id=bot.account_id,
        user_id=bot.user_id,
        product_id="ETH-USD",
        status="open",
        direction="long",
        strategy_config_snapshot=dict(STRATEGY_CONFIG),
    )
    db_session.add(position)
    await db_session.commit()

    monkeypatch.setattr(
        buy_decision,
        "get_product_minimums",
        AsyncMock(return_value={
            "quote_min_size": "10.0",
            "base_min_size": "0.001",
            "base_increment": "0.0001",
            "quote_increment": "0.01",
        }),
    )
    dca_strategy = SimpleNamespace(
        config=dict(STRATEGY_CONFIG),
        should_buy=AsyncMock(return_value=(True, 25.0, "dca safety order")),
    )
    dca_ctx = _make_ctx(db_session, bot, strategy=dca_strategy)
    should_buy, amount, _ = await _decide_buy(
        dca_ctx, {}, position, 100.0, AGG_AFTER_DEPOSIT,
    )
    assert should_buy is True
    assert amount == 25.0

    import inspect

    from app.trading_engine import sell_executor

    sell_source = inspect.getsource(sell_executor)
    assert "is_rebalancer_gated" not in sell_source
    assert "_run_new_position_preflight" not in sell_source


async def test_fence_timeout_releases_with_loud_log(
    db_session, _stable_ceiling, monkeypatch, caplog,
):
    """(e) A stale fence must not hold new base orders forever: past the
    timeout the gate releases (funnel admits) and a loud (WARNING+) log names
    the rebalance-timeout release.

    Clock assumption: the fix measures fence age with ``time.monotonic`` or a
    wall-clock ``utcnow`` timestamp — both are advanced 25h here, past any
    reasonable minutes-to-hours timeout."""
    bot = await _make_bot(db_session)
    ctx = _make_ctx(db_session, bot)
    mark_gated(bot.id)

    blocked, _, _ = await _run_new_position_preflight(
        ctx, AGG_AFTER_DEPOSIT, None,
    )
    assert blocked is True

    real_monotonic = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: real_monotonic + 25 * 3600)

    from app.utils import timeutil

    real_now = timeutil.utcnow()
    monkeypatch.setattr(time, "time", lambda: real_now.timestamp() + 25 * 3600)
    monkeypatch.setattr(
        timeutil, "utcnow", lambda: real_now + __import__("datetime").timedelta(hours=25),
    )

    with caplog.at_level(logging.INFO):
        blocked_after, _, _ = await _run_new_position_preflight(
            ctx, AGG_AFTER_DEPOSIT, None,
        )
    assert blocked_after is False
    loud = [
        record for record in caplog.records
        if record.levelno >= logging.WARNING
        and "rebalanc" in record.getMessage().lower()
        and any(word in record.getMessage().lower() for word in ("timeout", "expir", "releas", "stale"))
    ]
    assert loud, "expected a loud log for the rebalance-fence timeout release"
