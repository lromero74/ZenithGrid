"""Budget allocation for simultaneous deals on the same pair — mode-aware.

Two budgeting modes exist, and a new same-pair deal must be sized differently
in each:

- **SPLIT** (``split_budget_across_pairs``): ``per_position_budget`` is this
  deal's OWN share (``reserved_balance / max_deals``); sibling deals each fund
  their own share, so their deployment must NOT be subtracted. Subtracting it
  was the prod bug: the first deal's deployment (including its grace-SO
  over-allocation) reduced the second deal's share and drove it negative
  (prod bot 50: -14.938 USD), blocking the deal.
- **FULL** (shared pool): ``per_position_budget`` is the pool the whole pair
  draws from; sibling deals spend from that same pool, so their deployment MUST
  be subtracted — otherwise N simultaneous same-pair deals each take the full
  pool and deploy N× the budget on a real account. Available is clamped at 0
  (never negative) and the pool-exhaustion cause is reported.

Existing-deal sizing (a position is given) keeps subtracting only THAT deal's
deployment in both modes, and a second account (same user, or another user)
never bleeds in (rule 12).
"""

import logging

import pytest
from unittest.mock import AsyncMock, MagicMock

from app.models import Account, Bot, BotProduct, Position, User
from app.trading_engine.signal_processor import _calculate_budget
from app.trading_engine.trade_context import TradeContext
from app.utils.timeutil import utcnow


PRODUCT = "BTC-USD"          # USD-quoted pair (prod bots 50/60 are USD paper/live)
ACCOUNT_AGGREGATE = 1000.0   # exchange.calculate_market_budget → 10% bot budget = 100
BOT_BUDGET = 100.0           # = SPLIT per-deal share (1 deal) = FULL pair pool


async def _seed_bot(
    db_session, *, email, name="SamePairBot", pairs=(PRODUCT,), budget_percentage=10.0,
    split_budget_across_pairs=False, max_concurrent_deals=1,
):
    """Create a real user/account/bot (so the SQL position sum is exercised)."""
    user = User(email=email, hashed_password="x", is_active=True, created_at=utcnow())
    db_session.add(user)
    await db_session.flush()
    account = Account(
        user_id=user.id, name=f"Exch-{name}", type="cex", exchange="coinbase", is_active=True,
    )
    db_session.add(account)
    await db_session.flush()
    bot = Bot(
        user_id=user.id, account_id=account.id, name=name,
        strategy_type="indicator_based",
        strategy_config={
            "max_concurrent_deals": max_concurrent_deals,
            "max_simultaneous_same_pair": 2,
        },
        product_ids=list(pairs),
        split_budget_across_pairs=split_budget_across_pairs,
        budget_percentage=budget_percentage,
        is_active=True,
    )
    db_session.add(bot)
    await db_session.flush()
    # get_quote_currency() reads the BotProduct junction; load it so a lazy load
    # never fires inside the async call.
    db_session.add_all([BotProduct(bot_id=bot.id, product_id=pair) for pair in pairs])
    await db_session.flush()
    await db_session.refresh(bot, ["products"])
    return user, account, bot


async def _open_position(
    db_session, account, bot, *, quote_spent, product=PRODUCT,
    max_quote_allowed=None, direction="long",
):
    position = Position(
        bot_id=bot.id, account_id=account.id, user_id=account.user_id,
        product_id=product, status="open", direction=direction,
        total_quote_spent=quote_spent, max_quote_allowed=max_quote_allowed,
    )
    db_session.add(position)
    await db_session.flush()
    return position


def _exchange(aggregate=ACCOUNT_AGGREGATE):
    exchange = MagicMock()
    exchange.calculate_market_budget = AsyncMock(return_value=aggregate)
    return exchange


def _ctx(db_session, bot, exchange, product=PRODUCT):
    return TradeContext(
        db=db_session, exchange=exchange, trading_client=MagicMock(),
        bot=bot, product_id=product, current_price=100.0, strategy=MagicMock(),
    )


# ===========================================================================
# SPLIT mode: a new deal owns its share; siblings are not subtracted
# ===========================================================================


@pytest.mark.asyncio
async def test_split_mode_new_deal_keeps_its_share_with_open_sibling(db_session):
    _user, account, bot = await _seed_bot(
        db_session, email="split-a@example.com", split_budget_across_pairs=True,
    )
    await _open_position(db_session, account, bot, quote_spent=30.0)   # sibling deal
    ctx = _ctx(db_session, bot, _exchange())

    quote_balance, aggregate_value = await _calculate_budget(
        ctx, None, "USD", None, effective_max_deals=1,
    )

    assert aggregate_value == pytest.approx(ACCOUNT_AGGREGATE)
    assert quote_balance == pytest.approx(BOT_BUDGET)     # its own share, not 100 - 30
    assert ctx.budget_note is None                        # no false pool-exhausted note


@pytest.mark.asyncio
async def test_split_mode_sibling_over_allocation_does_not_go_negative(db_session):
    """Prod bot 50: a sibling in grace-SO over-allocation (deployed > the bot
    budget) made the next deal's share negative and blocked it."""
    _user, account, bot = await _seed_bot(
        db_session, email="split-b@example.com", split_budget_across_pairs=True,
    )
    await _open_position(db_session, account, bot, quote_spent=114.938)

    quote_balance, _aggregate = await _calculate_budget(
        _ctx(db_session, bot, _exchange()), None, "USD", None, effective_max_deals=1,
    )

    assert quote_balance > 0
    assert quote_balance == pytest.approx(BOT_BUDGET)     # not -14.938


@pytest.mark.asyncio
async def test_split_mode_deal_shares_sum_within_the_bot_aggregate_budget(db_session):
    """Each share is reserved/max_deals, so the shares sum to at most the
    aggregate-derived bot budget."""
    _user, account, bot = await _seed_bot(
        db_session, email="split-c@example.com", split_budget_across_pairs=True,
        max_concurrent_deals=4,
    )
    await _open_position(db_session, account, bot, quote_spent=10.0)

    quote_balance, _aggregate = await _calculate_budget(
        _ctx(db_session, bot, _exchange()), None, "USD", None, effective_max_deals=4,
    )

    assert quote_balance == pytest.approx(BOT_BUDGET / 4)   # not 25 - 10 = 15
    assert quote_balance * 4 <= BOT_BUDGET + 1e-9


# ===========================================================================
# FULL mode: per_position_budget is the shared pair pool — siblings consume it
# ===========================================================================


@pytest.mark.asyncio
async def test_full_mode_new_deal_sees_only_the_pool_left_by_siblings(db_session):
    """Shared pool: the sibling already spent part of it, so the new deal gets
    the remainder (the old subtraction was right for this mode)."""
    _user, account, bot = await _seed_bot(
        db_session, email="full-a@example.com", split_budget_across_pairs=False,
    )
    await _open_position(db_session, account, bot, quote_spent=30.0)

    quote_balance, _aggregate = await _calculate_budget(
        _ctx(db_session, bot, _exchange()), None, "USD", None, effective_max_deals=1,
    )

    assert quote_balance == pytest.approx(BOT_BUDGET - 30.0)


@pytest.mark.asyncio
async def test_full_mode_two_same_pair_deals_never_exceed_the_pool(db_session):
    """Fund safety: two simultaneous same-pair deals must never deploy more
    than the pair pool between them."""
    _user, account, bot = await _seed_bot(
        db_session, email="full-b@example.com", split_budget_across_pairs=False,
    )
    sibling_deployed = 40.0
    await _open_position(db_session, account, bot, quote_spent=sibling_deployed)

    quote_balance, _aggregate = await _calculate_budget(
        _ctx(db_session, bot, _exchange()), None, "USD", None, effective_max_deals=1,
    )

    assert quote_balance + sibling_deployed == pytest.approx(BOT_BUDGET)   # ≤ pool, not 140


@pytest.mark.asyncio
async def test_full_mode_exhausted_pool_clamps_to_zero_and_names_the_cause(db_session, caplog):
    """A sibling whose grace safety orders over-allocated past the pool leaves
    nothing for the new deal: available is 0 (never negative) and the blocker
    says sibling deals used the pool."""
    _user, account, bot = await _seed_bot(
        db_session, email="full-c@example.com", split_budget_across_pairs=False,
    )
    await _open_position(db_session, account, bot, quote_spent=114.938)
    ctx = _ctx(db_session, bot, _exchange())

    with caplog.at_level(logging.WARNING):
        quote_balance, _aggregate = await _calculate_budget(
            ctx, None, "USD", None, effective_max_deals=1,
        )

    assert quote_balance == 0.0                           # not -14.938
    assert ctx.budget_note is not None
    assert "sibling" in ctx.budget_note
    assert "grace" in ctx.budget_note
    blocker = [r.message for r in caplog.records if "BUDGET BLOCKER" in r.message]
    assert blocker, "expected a BUDGET BLOCKER warning"
    assert any("sibling" in message and "grace" in message for message in blocker)


@pytest.mark.asyncio
async def test_full_mode_pool_is_capped_by_the_market_aggregate(db_session):
    """The pool cannot exceed what the account aggregate allows."""
    _user, _account, bot = await _seed_bot(
        db_session, email="full-d@example.com", split_budget_across_pairs=False,
    )

    quote_balance, _aggregate = await _calculate_budget(
        _ctx(db_session, bot, _exchange(aggregate=250.0)), None, "USD", None,
        effective_max_deals=1,
    )

    assert quote_balance == pytest.approx(250.0 * 0.10)


# ===========================================================================
# Existing-deal sizing is unchanged in both modes
# ===========================================================================


@pytest.mark.asyncio
async def test_existing_deal_sizing_ignores_sibling_deployment(db_session):
    """For a position, the remainder is its own cap minus its own deployment —
    a sibling deal on the pair must not change it (either mode)."""
    _user, account, bot = await _seed_bot(db_session, email="existing-a@example.com")
    position = await _open_position(
        db_session, account, bot, quote_spent=60.0, max_quote_allowed=100.0,
    )
    await _open_position(db_session, account, bot, quote_spent=50.0, max_quote_allowed=100.0)

    quote_balance, _aggregate = await _calculate_budget(
        _ctx(db_session, bot, _exchange()), position, "USD", None, effective_max_deals=1,
    )

    assert quote_balance == pytest.approx(40.0)   # 100 - 60, not 100 - 110


@pytest.mark.asyncio
async def test_existing_deal_without_cap_over_deployed_floors_at_zero(db_session):
    """F7 (FINAL-SYNTHESIS section 3): the existing-deal branch with no
    per-deal cap (max_quote_allowed unset) must floor at 0 when deployment
    exceeds the pair budget — never a negative available budget."""
    _user, account, bot = await _seed_bot(db_session, email="existing-f7@example.com")
    position = await _open_position(
        db_session, account, bot, quote_spent=114.938, max_quote_allowed=None,
    )

    quote_balance, _aggregate = await _calculate_budget(
        _ctx(db_session, bot, _exchange()), position, "USD", None, effective_max_deals=1,
    )

    assert quote_balance == 0.0   # not -14.938


@pytest.mark.asyncio
async def test_existing_short_deal_uses_its_sold_quote(db_session):
    """Short deals deploy quote into short_total_sold_quote; the remainder must
    use that (direction-aware), not the always-zero long field."""
    _user, account, bot = await _seed_bot(db_session, email="existing-b@example.com")
    position = Position(
        bot_id=bot.id, account_id=account.id, user_id=account.user_id,
        product_id=PRODUCT, status="open", direction="short",
        total_quote_spent=0.0, short_total_sold_quote=60.0, max_quote_allowed=100.0,
    )
    db_session.add(position)
    await db_session.flush()

    quote_balance, _aggregate = await _calculate_budget(
        _ctx(db_session, bot, _exchange()), position, "USD", None, effective_max_deals=1,
    )

    assert quote_balance == pytest.approx(40.0)


# ===========================================================================
# C2: reserved balance <= 0 fails closed — never the total portfolio balance
# ===========================================================================


@pytest.mark.asyncio
async def test_zero_reserved_balance_blocks_deal_instead_of_total_balance(db_session, caplog):
    """C2: a legacy bot with no reserved balance configured (0) must get no
    budget — not the account's entire quote balance via get_quote_balance."""
    _user, _account, bot = await _seed_bot(
        db_session, email="c2-zero@example.com", budget_percentage=0.0,
    )
    ctx = _ctx(db_session, bot, _exchange())
    ctx.trading_client.get_quote_balance = AsyncMock(return_value=9999.0)

    with caplog.at_level(logging.WARNING):
        quote_balance, _aggregate = await _calculate_budget(
            ctx, None, "USD", None, effective_max_deals=1,
        )

    assert quote_balance == 0.0
    ctx.trading_client.get_quote_balance.assert_not_called()
    assert ctx.budget_note is not None and "no reserved balance" in ctx.budget_note
    assert any("BUDGET BLOCKER" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_zero_aggregate_percentage_budget_blocks_deal(db_session):
    """C2: a percentage bot whose aggregate (hence reserved) reads 0 must
    also fail closed rather than fall back to the total portfolio balance."""
    _user, _account, bot = await _seed_bot(
        db_session, email="c2-pct@example.com", budget_percentage=10.0,
    )
    ctx = _ctx(db_session, bot, _exchange(aggregate=0.0))
    ctx.trading_client.get_quote_balance = AsyncMock(return_value=9999.0)

    quote_balance, _aggregate = await _calculate_budget(
        ctx, None, "USD", None, effective_max_deals=1,
    )

    assert quote_balance == 0.0
    ctx.trading_client.get_quote_balance.assert_not_called()


# ===========================================================================
# Rule 12: no cross-account bleed
# ===========================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize("split_budget_across_pairs", [True, False])
async def test_second_account_positions_do_not_reduce_this_deal(db_session, split_budget_across_pairs):
    """Guard (rule 12): a same-pair position in a second account — same user's
    other account, and another user's account — must not affect this deal in
    either mode."""
    user, _account, bot = await _seed_bot(
        db_session, email="scope-a@example.com", name="SamePairPrimary",
        split_budget_across_pairs=split_budget_across_pairs,
    )

    # Same user, different account → its own bot with a huge same-pair position.
    other_account = Account(
        user_id=user.id, name="Same user other", type="cex", exchange="coinbase", is_active=True,
    )
    db_session.add(other_account)
    await db_session.flush()
    other_bot = Bot(
        user_id=user.id, account_id=other_account.id, name="SamePairSecond",
        strategy_type="indicator_based", strategy_config={"max_concurrent_deals": 1},
        product_ids=[PRODUCT], budget_percentage=10.0, is_active=True,
    )
    db_session.add(other_bot)
    await db_session.flush()
    db_session.add(BotProduct(bot_id=other_bot.id, product_id=PRODUCT))
    await db_session.flush()
    await _open_position(db_session, other_account, other_bot, quote_spent=500.0)

    # Different user entirely, same pair.
    _foreign_user, foreign_account, foreign_bot = await _seed_bot(
        db_session, email="scope-b@example.com", name="SamePairForeign",
    )
    await _open_position(db_session, foreign_account, foreign_bot, quote_spent=500.0)

    quote_balance, _aggregate = await _calculate_budget(
        _ctx(db_session, bot, _exchange()), None, "USD", None, effective_max_deals=1,
    )

    assert quote_balance == pytest.approx(BOT_BUDGET)
