"""Tests for the dynamic soft ceiling (trailing-30-day peak + headroom).

Steps 1+2: per-bot dynamic_soft_ceiling toggle decays the effective deal
cap toward trailing peak concurrency plus headroom.
"""

import math
from datetime import datetime, timedelta, timezone

import pytest

from app.trading_engine.dynamic_ceiling import compute_dynamic_cap, peak_concurrency
from app.utils.timeutil import utcnow


def _headroom(peak):
    return max(2, math.ceil(peak * 0.5))


class TestComputeDynamicCap:
    @pytest.mark.parametrize("peak,user_max,expected", [
        (0, 10, 2),
        (1, 10, 3),
        (2, 10, 4),
        (3, 10, 5),
        (4, 10, 6),
        (5, 10, 8),
        (10, 10, 10),
        (10, 5, 5),
        (10, 30, 15),
        (0, 1, 1),
        (5, 1, 1),
        (100, 1, 1),
    ])
    def test_headroom_table(self, peak, user_max, expected):
        assert compute_dynamic_cap(peak, user_max) == expected

    def test_user_max_one_always_one(self):
        assert compute_dynamic_cap(0, 1) == 1
        assert compute_dynamic_cap(50, 1) == 1

    def test_clamps_to_user_max(self):
        assert compute_dynamic_cap(10, 5) == 5
        assert compute_dynamic_cap(1, 2) == 2


async def _make_user(db_session, email):
    from app.models import User
    user = User(email=email, hashed_password="x", is_active=True, is_superuser=True, created_at=utcnow())
    db_session.add(user)
    await db_session.flush()
    return user


async def _make_account(db_session, user, name="A"):
    from app.models import Account
    account = Account(user_id=user.id, name=name, type="cex", exchange="coinbase", is_active=True)
    db_session.add(account)
    await db_session.flush()
    return account


async def _make_bot(db_session, user, account, name="B", running_days=10):
    from app.models import Bot
    bot = Bot(
        user_id=user.id, account_id=account.id, name=name, strategy_type="macd_dca",
        strategy_config={"max_concurrent_deals": 10, "dynamic_soft_ceiling": True},
        product_id="ETH-USDC", product_ids=["ETH-USDC"], is_active=True,
        budget_percentage=10.0, total_running_seconds=running_days * 86400.0, last_started_at=None,
    )
    db_session.add(bot)
    await db_session.flush()
    return bot


async def _add_position(db_session, user, account, bot, opened_ago_days, duration_days=None, status="closed"):
    from app.models import Position
    now = utcnow()
    opened = now - timedelta(days=opened_ago_days)
    closed = (opened + timedelta(days=duration_days)) if duration_days is not None else None
    if status == "open":
        closed = None
    pos = Position(
        bot_id=bot.id, user_id=user.id, account_id=account.id, product_id="ETH-USDC",
        status=status, opened_at=opened, closed_at=closed,
        initial_quote_balance=1.0, max_quote_allowed=0.25,
    )
    db_session.add(pos)
    await db_session.flush()
    return pos


@pytest.mark.asyncio
async def test_peak_counts_overlap_not_total(db_session):
    user = await _make_user(db_session, "dyn-peak@example.com")
    account = await _make_account(db_session, user)
    bot = await _make_bot(db_session, user, account)
    await db_session.commit()
    now = utcnow()
    # Two overlapping 5-day deals 10 days ago -> peak 2; one lone deal 20 days ago.
    await _add_position(db_session, user, account, bot, 10, 5)
    await _add_position(db_session, user, account, bot, 9, 5)
    await _add_position(db_session, user, account, bot, 20, 1)
    await db_session.commit()
    assert await peak_concurrency(db_session, bot.id, account.id, 30, now=now) == 2


@pytest.mark.asyncio
async def test_peak_ignores_gaps(db_session):
    user = await _make_user(db_session, "dyn-gaps@example.com")
    account = await _make_account(db_session, user)
    bot = await _make_bot(db_session, user, account)
    await db_session.commit()
    now = utcnow()
    await _add_position(db_session, user, account, bot, 25, 1)
    await _add_position(db_session, user, account, bot, 5, 1)
    await db_session.commit()
    assert await peak_concurrency(db_session, bot.id, account.id, 30, now=now) == 1


@pytest.mark.asyncio
async def test_peak_excludes_failed(db_session):
    user = await _make_user(db_session, "dyn-failed@example.com")
    account = await _make_account(db_session, user)
    bot = await _make_bot(db_session, user, account)
    await db_session.commit()
    now = utcnow()
    await _add_position(db_session, user, account, bot, 10, 5, status="failed")
    await _add_position(db_session, user, account, bot, 10, 5, status="closed")
    await db_session.commit()
    assert await peak_concurrency(db_session, bot.id, account.id, 30, now=now) == 1


@pytest.mark.asyncio
async def test_peak_scoped_to_bot_and_account(db_session):
    from app.models import Position
    user = await _make_user(db_session, "dyn-scope@example.com")
    account = await _make_account(db_session, user, name="A1")
    other_account = await _make_account(db_session, user, name="A2")
    bot = await _make_bot(db_session, user, account, name="Main")
    other_bot = await _make_bot(db_session, user, account, name="Other")
    await db_session.commit()
    now = utcnow()
    await _add_position(db_session, user, account, bot, 10, 5)
    await _add_position(db_session, user, account, other_bot, 10, 5)
    # Same bot id, wrong account must not count.
    stray = Position(
        bot_id=bot.id, user_id=user.id, account_id=other_account.id, product_id="ETH-USDC",
        status="closed", opened_at=now - timedelta(days=10),
        closed_at=now - timedelta(days=5),
        initial_quote_balance=1.0, max_quote_allowed=0.25,
    )
    db_session.add(stray)
    await db_session.commit()
    assert await peak_concurrency(db_session, bot.id, account.id, 30, now=now) == 1


@pytest.mark.asyncio
async def test_peak_handles_tz_aware_datetimes(db_session):
    from app.models import Position
    user = await _make_user(db_session, "dyn-tz@example.com")
    account = await _make_account(db_session, user)
    bot = await _make_bot(db_session, user, account)
    await db_session.commit()
    now_aware = datetime.now(timezone.utc)
    opened = now_aware - timedelta(days=10)
    closed = now_aware - timedelta(days=5)
    pos = Position(
        bot_id=bot.id, user_id=user.id, account_id=account.id, product_id="ETH-USDC",
        status="closed", opened_at=opened, closed_at=closed,
        initial_quote_balance=1.0, max_quote_allowed=0.25,
    )
    db_session.add(pos)
    await db_session.commit()
    assert await peak_concurrency(db_session, bot.id, account.id, 30, now=now_aware) == 1


@pytest.mark.asyncio
async def test_guard_noop_without_min_history(db_session):
    from app.trading_engine.dynamic_ceiling import maybe_recompute_dynamic_cap
    user = await _make_user(db_session, "dyn-guard@example.com")
    account = await _make_account(db_session, user)
    bot = await _make_bot(db_session, user, account, running_days=2)
    await db_session.commit()
    now = utcnow()
    await _add_position(db_session, user, account, bot, 10, 5)
    await db_session.commit()
    assert await maybe_recompute_dynamic_cap(db_session, bot, 10, now=now, open_count=0) is None
    await db_session.refresh(bot)
    assert bot.soft_ceiling_dynamic_max is None


@pytest.mark.asyncio
async def test_guard_counts_paused_time_excluded(db_session):
    from app.trading_engine.dynamic_ceiling import has_sufficient_history
    user = await _make_user(db_session, "dyn-paused@example.com")
    account = await _make_account(db_session, user)
    bot = await _make_bot(db_session, user, account, running_days=0)
    bot.total_running_seconds = 3 * 86400.0
    bot.is_active = False
    bot.last_started_at = None
    await db_session.flush()
    assert has_sufficient_history(bot) is False
    bot.total_running_seconds = 8 * 86400.0
    await db_session.flush()
    assert has_sufficient_history(bot) is True


@pytest.mark.asyncio
async def test_store_unclamped_read_clamped(db_session):
    from app.trading_engine.dynamic_ceiling import maybe_recompute_dynamic_cap
    user = await _make_user(db_session, "dyn-unclamped@example.com")
    account = await _make_account(db_session, user)
    bot = await _make_bot(db_session, user, account, running_days=10)
    await db_session.commit()
    now = utcnow()
    for i in range(10):
        await _add_position(db_session, user, account, bot, 10, 5)
    await db_session.commit()
    # Peak 10 -> raw 15; user_max 5 clamps the read but stores 15.
    capped = await maybe_recompute_dynamic_cap(db_session, bot, 5, now=now, open_count=0)
    assert capped == 5
    await db_session.refresh(bot)
    assert bot.soft_ceiling_dynamic_max == 15


@pytest.mark.asyncio
async def test_skip_when_below_live_open_count(db_session):
    from app.trading_engine.dynamic_ceiling import maybe_recompute_dynamic_cap
    user = await _make_user(db_session, "dyn-live@example.com")
    account = await _make_account(db_session, user)
    bot = await _make_bot(db_session, user, account, running_days=10)
    bot.soft_ceiling_dynamic_max = 10
    bot.dynamic_ceiling_recomputed_at = utcnow() - timedelta(hours=48)
    await db_session.flush()
    await db_session.commit()
    now = utcnow()
    # Fresh low peak would suggest 3, but 6 deals are live -> keep 10.
    await _add_position(db_session, user, account, bot, 29, 1)
    await db_session.commit()
    capped = await maybe_recompute_dynamic_cap(db_session, bot, 10, now=now, open_count=6)
    assert capped == 10
    await db_session.refresh(bot)
    assert bot.soft_ceiling_dynamic_max == 10


@pytest.mark.asyncio
async def test_downward_step_halves_gap(db_session):
    from app.trading_engine.dynamic_ceiling import maybe_recompute_dynamic_cap
    user = await _make_user(db_session, "dyn-half@example.com")
    account = await _make_account(db_session, user)
    bot = await _make_bot(db_session, user, account, running_days=10)
    bot.soft_ceiling_dynamic_max = 10
    bot.dynamic_ceiling_recomputed_at = utcnow() - timedelta(hours=48)
    await db_session.flush()
    await db_session.commit()
    now = utcnow()
    # Peak 1 -> raw 3; gap 7 -> ceil/2 = 4 -> stored 6.
    await _add_position(db_session, user, account, bot, 10, 2)
    await db_session.commit()
    capped = await maybe_recompute_dynamic_cap(db_session, bot, 10, now=now, open_count=0)
    assert capped == 6
    await db_session.refresh(bot)
    assert bot.soft_ceiling_dynamic_max == 6


@pytest.mark.asyncio
async def test_downward_cooldown_survives_restart(db_session):
    import importlib
    import app.trading_engine.dynamic_ceiling as dc
    user = await _make_user(db_session, "dyn-cool@example.com")
    account = await _make_account(db_session, user)
    bot = await _make_bot(db_session, user, account, running_days=10)
    pre = utcnow()
    bot.soft_ceiling_dynamic_max = 10
    bot.dynamic_ceiling_recomputed_at = pre
    await db_session.flush()
    await db_session.commit()
    # Simulate process restart: drop any in-memory throttle state.
    for attr in [a for a in vars(dc) if "throttle" in a.lower() or "last" in a.lower()]:
        try:
            vars(dc)[attr].clear()
        except Exception:
            pass
    importlib.reload(dc)
    await db_session.refresh(bot)
    now = utcnow()
    await _add_position(db_session, user, account, bot, 10, 1)
    await db_session.commit()
    capped = await dc.maybe_recompute_dynamic_cap(db_session, bot, 10, now=now, open_count=0)
    assert capped == 10
    await db_session.refresh(bot)
    assert bot.soft_ceiling_dynamic_max == 10
    assert bot.dynamic_ceiling_recomputed_at == pre


@pytest.mark.asyncio
async def test_grid_bots_skip_dynamic(db_session):
    from app.trading_engine.dynamic_ceiling import is_dynamic_ceiling_enabled, maybe_recompute_dynamic_cap
    user = await _make_user(db_session, "dyn-grid@example.com")
    account = await _make_account(db_session, user)
    bot = await _make_bot(db_session, user, account, running_days=10)
    bot.strategy_type = "grid"
    await db_session.flush()
    assert is_dynamic_ceiling_enabled(bot) is False
    assert await maybe_recompute_dynamic_cap(db_session, bot, 10, open_count=0) is None


def test_dynamic_flag_defaults_off():
    from types import SimpleNamespace
    from app.trading_engine.dynamic_ceiling import is_dynamic_ceiling_enabled
    bot = SimpleNamespace(strategy_type="macd_dca", strategy_config={}, dynamic_soft_ceiling=None)
    assert is_dynamic_ceiling_enabled(bot) is False


class TestGetDynamicWindowDays:
    """Frontend contract: strategy_config window key, 7-90 clamp, default 30."""

    def test_default_thirty_when_unset(self):
        from types import SimpleNamespace
        from app.trading_engine.dynamic_ceiling import get_dynamic_window_days
        bot = SimpleNamespace(strategy_config={})
        assert get_dynamic_window_days(bot) == 30

    def test_default_thirty_when_no_config(self):
        from types import SimpleNamespace
        from app.trading_engine.dynamic_ceiling import get_dynamic_window_days
        assert get_dynamic_window_days(SimpleNamespace(strategy_config=None)) == 30

    def test_clamps_to_7_90(self):
        from types import SimpleNamespace
        from app.trading_engine.dynamic_ceiling import get_dynamic_window_days
        assert get_dynamic_window_days(
            SimpleNamespace(strategy_config={"dynamic_soft_ceiling_window_days": 2})) == 7
        assert get_dynamic_window_days(
            SimpleNamespace(strategy_config={"dynamic_soft_ceiling_window_days": 200})) == 90

    def test_passes_through_valid_window(self):
        from types import SimpleNamespace
        from app.trading_engine.dynamic_ceiling import get_dynamic_window_days
        assert get_dynamic_window_days(
            SimpleNamespace(strategy_config={"dynamic_soft_ceiling_window_days": 14})) == 14

    def test_invalid_value_falls_back_to_default(self):
        from types import SimpleNamespace
        from app.trading_engine.dynamic_ceiling import get_dynamic_window_days
        assert get_dynamic_window_days(
            SimpleNamespace(strategy_config={"dynamic_soft_ceiling_window_days": "soon"})) == 30


def test_window_param_registered_for_generic_strategies():
    from app.strategies.indicator_params import INDICATOR_PARAMS
    by_name = {p["name"]: p for p in INDICATOR_PARAMS}
    assert by_name["dynamic_soft_ceiling"]["default"] is False
    window = by_name["dynamic_soft_ceiling_window_days"]
    assert window["default"] == 30
    assert window["min_value"] == 7
    assert window["max_value"] == 90
