import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm.attributes import flag_modified

from app.market_stream.requirements import StreamRequirementLoader
from app.market_stream.invalidation import (
    STREAM_SUBSCRIPTION_INVALIDATION_CHANNEL,
    StreamSubscriptionInvalidationPublisher,
)
from app.models import Account, AccountMembership, Bot, BotProduct, Position, Trade, User
from app.services.candle_requirements import build_bot_candle_requirements
from app.utils.timeutil import utcnow


@pytest.mark.parametrize("invalid_bot_id", [0, -1, True, "1"])
def test_loader_rejects_invalid_subscription_only_bot_id(invalid_bot_id):
    with pytest.raises(ValueError, match="positive integers"):
        StreamRequirementLoader(subscription_only_bot_ids=(invalid_bot_id,))


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming_enabled", [True, False, None])
async def test_loader_retains_all_phase_history_but_routes_only_current_entry_phase(db_session, streaming_enabled):
    user = User(email="stream-phase-route@example.com", hashed_password="x", created_at=utcnow())
    db_session.add(user)
    await db_session.flush()
    account = Account(user_id=user.id, name="Coinbase", type="cex", exchange="coinbase", is_active=True)
    db_session.add(account)
    await db_session.flush()
    bot = Bot(
        user_id=user.id,
        account_id=account.id,
        name="Phase route",
        strategy_type="indicator_based",
        strategy_config={
            "streaming_enabled": streaming_enabled,
            "base_order_conditions": [{"indicator": "rsi", "timeframe": "FIVE_MINUTE"}],
            "take_profit_conditions": [{"indicator": "rsi", "timeframe": "ONE_MINUTE"}],
        },
        product_ids=["BTC-USD"],
        is_active=True,
    )
    db_session.add(bot)
    await db_session.flush()

    @asynccontextmanager
    async def session_factory():
        yield db_session

    loader = StreamRequirementLoader(
        session_factory=session_factory,
        category_filter=AsyncMock(),
        stable_pair_predicate=lambda _pair: False,
    )
    subscription = (await loader.load_subscription_index({"BTC-USD"})).subscription_for_bot(bot.id)

    assert subscription.requirements == (
        ("BTC-USD", "FIVE_MINUTE", 200),
        ("BTC-USD", "ONE_MINUTE", 200),
    )
    assert subscription.evaluation_requirements == (("BTC-USD", "FIVE_MINUTE", 200),)
    assert subscription.streaming_enabled is streaming_enabled
    assert subscription.new_entry_supported is True

    bot.strategy_config = {"base_order_conditions": [{"type": "ai_buy", "timeframe": "FIVE_MINUTE"}]}
    await db_session.flush()
    updated = (await loader.load_subscription_index({"BTC-USD"})).subscription_for_bot(bot.id)

    assert updated.new_entry_supported is False


@pytest.mark.asyncio
async def test_multi_pair_evaluation_omits_unused_batch_and_spread_timeframes(db_session):
    user = User(email="stream-batch-eval@example.com", hashed_password="x", created_at=utcnow())
    db_session.add(user)
    await db_session.flush()
    account = Account(user_id=user.id, name="Coinbase", type="cex", exchange="coinbase", is_active=True)
    db_session.add(account)
    await db_session.flush()
    bot = Bot(
        user_id=user.id,
        account_id=account.id,
        name="Batch eval",
        strategy_type="indicator_based",
        strategy_config={
            "base_order_conditions": {
                "groups": [{
                    "logic": "and",
                    "conditions": [
                        {"type": "rsi", "timeframe": "ONE_MINUTE", "period": 14},
                        {"type": "spread_pct", "timeframe": "FIFTEEN_MINUTE", "operator": "less_equal", "value": 0.2},
                    ],
                }],
            },
        },
        product_ids=["BTC-USD", "ETH-USD"],
        is_active=True,
    )
    db_session.add(bot)
    await db_session.flush()

    @asynccontextmanager
    async def session_factory():
        yield db_session

    loader = StreamRequirementLoader(
        session_factory=session_factory,
        category_filter=AsyncMock(),
        stable_pair_predicate=lambda _pair: False,
    )
    subscription = (await loader.load_subscription_index({"BTC-USD", "ETH-USD"})).subscription_for_bot(bot.id)

    evaluation_timeframes = {timeframe for _product, timeframe, _lookback in subscription.evaluation_requirements}
    assert "ONE_MINUTE" in evaluation_timeframes
    assert "FIFTEEN_MINUTE" not in evaluation_timeframes
    assert "ONE_HOUR" not in evaluation_timeframes
    assert "FOUR_HOUR" not in evaluation_timeframes


@pytest.mark.asyncio
async def test_post_commit_reload_preserves_exact_multi_account_and_manager_scopes(db_session):
    owner = User(email="stream-scope-owner@example.com", hashed_password="x", is_active=True, created_at=utcnow())
    outsider = User(
        email="stream-scope-outsider@example.com", hashed_password="x", is_active=True, created_at=utcnow(),
    )
    db_session.add_all([owner, outsider])
    await db_session.flush()
    accounts = [
        Account(user_id=owner.id, name="Owner A", type="cex", exchange="coinbase", is_active=True),
        Account(user_id=owner.id, name="Owner B", type="cex", exchange="coinbase", is_active=True),
        Account(user_id=outsider.id, name="Outsider", type="cex", exchange="coinbase", is_active=True),
    ]
    db_session.add_all(accounts)
    await db_session.flush()
    bots = [
        Bot(
            user_id=owner.id, account_id=accounts[0].id, name="Owner A",
            strategy_type="indicator_based", strategy_config={"allowed_categories": ["CORE"]},
            product_ids=["BTC-USD"], is_active=True,
        ),
        Bot(
            user_id=owner.id, account_id=accounts[1].id, name="Owner B",
            strategy_type="indicator_based", strategy_config={"allowed_categories": ["CORE"]},
            product_ids=["ETH-USD"], is_active=True,
        ),
        Bot(
            user_id=outsider.id, account_id=accounts[2].id, name="Outsider",
            strategy_type="indicator_based", strategy_config={"allowed_categories": ["CORE"]},
            product_ids=["SOL-USD"], is_active=True,
        ),
    ]
    db_session.add_all(bots)
    await db_session.commit()

    @asynccontextmanager
    async def session_factory():
        yield db_session

    loader = StreamRequirementLoader(
        session_factory=session_factory,
        category_filter=AsyncMock(side_effect=lambda _db, pairs, _allowed, user_id: pairs),
        requirement_builder=MagicMock(
            side_effect=lambda bot, pairs: {(pair, "ONE_MINUTE"): bot.id for pair in pairs},
        ),
        stable_pair_predicate=lambda _pair: False,
    )
    redis = AsyncMock()
    publisher = StreamSubscriptionInvalidationPublisher(redis)
    publisher.install()
    try:
        bots[0].product_ids = ["BTC-USD", "DOGE-USD"]
        await db_session.commit()
        await asyncio.sleep(0)

        redis.publish.assert_awaited_once_with(STREAM_SUBSCRIPTION_INVALIDATION_CHANNEL, "1")
        index = await loader.load_subscription_index(("BTC-USD", "DOGE-USD", "ETH-USD", "SOL-USD"))
    finally:
        publisher.close()

    assert {
        subscription.bot_id: (subscription.category_user_id, subscription.account_id)
        for subscription in index.subscriptions
    } == {
        bots[0].id: (owner.id, accounts[0].id),
        bots[1].id: (owner.id, accounts[1].id),
        bots[2].id: (outsider.id, accounts[2].id),
    }
    assert index.subscription_for_bot(bots[0].id).requirements == (
        ("BTC-USD", "ONE_MINUTE", bots[0].id),
        ("DOGE-USD", "ONE_MINUTE", bots[0].id),
    )


@pytest.mark.asyncio
async def test_loader_merges_active_coinbase_bots_across_accounts_and_users(db_session):
    users = [
        User(email="stream-one@example.com", hashed_password="x", is_active=True, created_at=utcnow()),
        User(email="stream-two@example.com", hashed_password="x", is_active=True, created_at=utcnow()),
    ]
    db_session.add_all(users)
    await db_session.flush()
    accounts = [
        Account(user_id=users[0].id, name="Coinbase A", type="cex", exchange="coinbase", is_active=True),
        Account(user_id=users[0].id, name="Coinbase B", type="cex", exchange="coinbase", is_active=True),
        Account(
            user_id=users[1].id, name="Paper", type="cex", exchange=None,
            is_active=True, is_paper_trading=True,
        ),
        Account(user_id=users[1].id, name="Bybit", type="cex", exchange="bybit", is_active=True),
        Account(user_id=users[1].id, name="Disabled", type="cex", exchange="coinbase", is_active=False),
    ]
    db_session.add_all(accounts)
    await db_session.flush()
    bots = [
        Bot(
            user_id=users[0].id, account_id=accounts[0].id, name="A", strategy_type="indicator_based",
            strategy_config={"allowed_categories": ["CORE"]}, product_ids=["BTC-USD", "DOGE-USD"],
            is_active=True,
        ),
        Bot(
            user_id=users[0].id, account_id=accounts[1].id, name="B", strategy_type="indicator_based",
            strategy_config={}, product_ids=["ETH-USD"], is_active=True,
        ),
        Bot(
            user_id=users[1].id, account_id=accounts[2].id, name="Paper", strategy_type="indicator_based",
            strategy_config={}, product_ids=["SOL-USD"], is_active=True,
        ),
        Bot(
            user_id=users[1].id, account_id=accounts[3].id, name="Wrong Exchange",
            strategy_type="indicator_based", strategy_config={}, product_ids=["XRP-USD"], is_active=True,
        ),
        Bot(
            user_id=users[1].id, account_id=accounts[4].id, name="Disabled Account",
            strategy_type="indicator_based", strategy_config={}, product_ids=["ADA-USD"], is_active=True,
        ),
        Bot(
            user_id=users[1].id, account_id=accounts[2].id, name="Stopped", strategy_type="indicator_based",
            strategy_config={}, product_ids=["LTC-USD"], is_active=False,
        ),
        Bot(
            user_id=None, account_id=accounts[2].id, name="Missing User Scope", strategy_type="indicator_based",
            strategy_config={}, product_ids=["ADA-USD"], is_active=True,
        ),
    ]
    db_session.add_all(bots)
    await db_session.flush()

    @asynccontextmanager
    async def session_factory():
        yield db_session

    category_filter = AsyncMock(side_effect=lambda _db, pairs, _allowed, user_id: pairs)
    requirement_builder = MagicMock(
        side_effect=lambda bot, pairs: {(pair, "ONE_MINUTE"): bot.id for pair in pairs},
    )
    loader = StreamRequirementLoader(
        session_factory=session_factory,
        category_filter=category_filter,
        requirement_builder=requirement_builder,
        stable_pair_predicate=lambda _pair: False,
    )

    index = await loader.load_subscription_index({"BTC-USD", "ETH-USD", "SOL-USD", "DOGE-USD", "ADA-USD"})
    requirements = index.requirements

    assert requirements == {
        ("BTC-USD", "ONE_MINUTE"): bots[0].id,
        ("DOGE-USD", "ONE_MINUTE"): bots[0].id,
        ("ETH-USD", "ONE_MINUTE"): bots[1].id,
        ("SOL-USD", "ONE_MINUTE"): bots[2].id,
    }
    assert category_filter.await_args.kwargs["user_id"] == users[0].id
    assert {call.args[0].account_id for call in requirement_builder.call_args_list} == {
        accounts[0].id,
        accounts[1].id,
        accounts[2].id,
    }
    assert {
        subscription.account_id
        for subscription in index.subscriptions_for_close("BTC-USD", "ONE_MINUTE")
    } == {accounts[0].id}
    assert {
        index.subscription_for_bot(bot.id).account_id for bot in bots[:3]
    } == {accounts[0].id, accounts[1].id, accounts[2].id}


@pytest.mark.asyncio
async def test_loader_excludes_stale_cross_quote_junction_products(db_session):
    user = User(
        email="stream-converted-usdc@example.com",
        hashed_password="x",
        is_active=True,
        created_at=utcnow(),
    )
    db_session.add(user)
    await db_session.flush()
    account = Account(
        user_id=user.id,
        name="Converted Coinbase",
        type="cex",
        exchange="coinbase",
        is_active=True,
    )
    db_session.add(account)
    await db_session.flush()
    bot = Bot(
        user_id=user.id,
        account_id=account.id,
        name="Converted USDC",
        strategy_type="indicator_based",
        strategy_config={"allowed_categories": ["CORE"]},
        product_id="BTC-USDC",
        product_ids=["BTC-USDC", "ETH-USDC"],
        is_active=True,
    )
    db_session.add(bot)
    await db_session.flush()
    db_session.add_all([
        BotProduct(bot_id=bot.id, product_id="BTC-USD"),
        BotProduct(bot_id=bot.id, product_id="BTC-USDC"),
        BotProduct(bot_id=bot.id, product_id="ETH-USDC"),
    ])
    await db_session.flush()
    db_session.expire(bot, ["products"])

    @asynccontextmanager
    async def session_factory():
        yield db_session

    requirement_builder = MagicMock(
        side_effect=lambda loaded_bot, pairs: {
            (pair, "ONE_MINUTE"): loaded_bot.id for pair in pairs
        },
    )
    loader = StreamRequirementLoader(
        session_factory=session_factory,
        category_filter=AsyncMock(side_effect=lambda _db, pairs, _allowed, user_id: pairs),
        requirement_builder=requirement_builder,
        stable_pair_predicate=lambda _pair: False,
    )

    index = await loader.load_subscription_index({"BTC-USD", "BTC-USDC", "ETH-USDC"})
    subscription = index.subscription_for_bot(bot.id)

    assert subscription.account_id == account.id
    assert subscription.requirements == (
        ("BTC-USDC", "ONE_MINUTE", bot.id),
        ("ETH-USDC", "ONE_MINUTE", bot.id),
    )
    requirement_builder.assert_called_once_with(bot, ["BTC-USDC", "ETH-USDC"])


@pytest.mark.asyncio
async def test_loader_includes_only_exact_stopped_subscription_canary_without_evaluation(db_session):
    owner = User(email="stopped-canary-owner@example.com", hashed_password="x", created_at=utcnow())
    outsider = User(email="stopped-canary-outsider@example.com", hashed_password="x", created_at=utcnow())
    db_session.add_all((owner, outsider))
    await db_session.flush()
    accounts = (
        Account(user_id=owner.id, name="Owner A", type="cex", exchange="coinbase", is_active=True),
        Account(user_id=owner.id, name="Owner B", type="cex", exchange="coinbase", is_active=True),
        Account(user_id=outsider.id, name="Outsider", type="cex", exchange="coinbase", is_active=True),
    )
    db_session.add_all(accounts)
    await db_session.flush()
    bots = (
        Bot(
            user_id=owner.id, account_id=accounts[0].id, name="Allowed stopped",
            strategy_type="indicator_based", strategy_config={"allowed_categories": ["CORE"]},
            product_ids=["BTC-USD", "DOGE-USD"], is_active=False,
        ),
        Bot(
            user_id=owner.id, account_id=accounts[1].id, name="Same-user stopped",
            strategy_type="indicator_based", strategy_config={}, product_ids=["ETH-USD"], is_active=False,
        ),
        Bot(
            user_id=outsider.id, account_id=accounts[2].id, name="Other-user stopped",
            strategy_type="indicator_based", strategy_config={}, product_ids=["SOL-USD"], is_active=False,
        ),
    )
    db_session.add_all(bots)
    await db_session.flush()

    @asynccontextmanager
    async def session_factory():
        yield db_session

    category_filter = AsyncMock(return_value=["BTC-USD"])
    loader = StreamRequirementLoader(
        session_factory=session_factory,
        subscription_only_bot_ids=(bots[0].id,),
        category_filter=category_filter,
        stable_pair_predicate=lambda _pair: False,
    )
    index = await loader.load_subscription_index(("BTC-USD", "DOGE-USD", "ETH-USD", "SOL-USD"))
    subscription = index.subscription_for_bot(bots[0].id)

    assert tuple(item.bot_id for item in index.subscriptions) == (bots[0].id,)
    assert subscription.account_id == accounts[0].id
    assert subscription.category_user_id == owner.id
    assert subscription.requirements == (("BTC-USD", "FIVE_MINUTE", 100),)
    assert subscription.evaluation_enabled is False
    assert subscription.evaluation_requirements == ()
    assert index.route_count == 0
    assert index.subscriptions_for_close("BTC-USD", "ONE_MINUTE") == ()
    category_filter.assert_awaited_once_with(
        db_session,
        ["BTC-USD", "DOGE-USD"],
        ["CORE"],
        user_id=owner.id,
    )


@pytest.mark.asyncio
async def test_ineligible_exact_account_open_position_prevents_subscription_only_mode(db_session):
    user = User(email="stopped-ineligible-position@example.com", hashed_password="x", created_at=utcnow())
    db_session.add(user)
    await db_session.flush()
    account = Account(user_id=user.id, name="Coinbase", type="cex", exchange="coinbase", is_active=True)
    db_session.add(account)
    await db_session.flush()
    bot = Bot(
        user_id=user.id,
        account_id=account.id,
        name="Stopped with delisted position",
        strategy_type="indicator_based",
        strategy_config={},
        product_ids=["BTC-USD"],
        is_active=False,
    )
    db_session.add(bot)
    await db_session.flush()
    db_session.add(Position(
        bot_id=bot.id,
        account_id=account.id,
        user_id=user.id,
        product_id="DELISTED-USD",
        status="open",
    ))
    await db_session.flush()

    @asynccontextmanager
    async def session_factory():
        yield db_session

    loader = StreamRequirementLoader(
        session_factory=session_factory,
        subscription_only_bot_ids=(bot.id,),
        stable_pair_predicate=lambda _pair: False,
    )

    index = await loader.load_subscription_index(("BTC-USD",))

    assert index.subscription_for_bot(bot.id) is None
    assert index.requirements == {}


@pytest.mark.asyncio
async def test_loader_excludes_bot_whose_account_belongs_to_another_user(db_session):
    bot_owner = User(email="stream-loader-bot@example.com", hashed_password="x", is_active=True, created_at=utcnow())
    account_owner = User(
        email="stream-loader-account@example.com", hashed_password="x", is_active=True, created_at=utcnow(),
    )
    db_session.add_all((bot_owner, account_owner))
    await db_session.flush()
    account = Account(
        user_id=account_owner.id, name="Foreign", type="cex", exchange="coinbase", is_active=True,
    )
    db_session.add(account)
    await db_session.flush()
    bot = Bot(
        user_id=bot_owner.id,
        account_id=account.id,
        name="Malformed",
        strategy_type="indicator_based",
        strategy_config={},
        product_ids=["BTC-USD"],
        is_active=True,
    )
    db_session.add(bot)
    await db_session.flush()

    @asynccontextmanager
    async def session_factory():
        yield db_session

    loader = StreamRequirementLoader(session_factory=session_factory, stable_pair_predicate=lambda _pair: False)

    assert (await loader.load_subscription_index({"BTC-USD"})).subscriptions == ()


@pytest.mark.asyncio
@pytest.mark.parametrize(("role", "expires_delta", "expected"), [
    ("manager", None, True),
    ("manager", -60, False),
    ("shadow", None, False),
])
async def test_loader_requires_active_manager_access_for_shared_account_bot(
    db_session, role, expires_delta, expected,
):
    owner = User(email=f"stream-shared-owner-{role}-{expires_delta}@example.com", hashed_password="x")
    manager = User(email=f"stream-shared-bot-{role}-{expires_delta}@example.com", hashed_password="x")
    db_session.add_all((owner, manager))
    await db_session.flush()
    account = Account(user_id=owner.id, name="Shared", type="cex", exchange="coinbase", is_active=True)
    db_session.add(account)
    await db_session.flush()
    expires_at = None
    if expires_delta is not None:
        expires_at = utcnow() + timedelta(seconds=expires_delta)
    db_session.add(AccountMembership(
        account_id=account.id,
        user_id=manager.id,
        role=role,
        invited_by_user_id=owner.id,
        expires_at=expires_at,
    ))
    bot = Bot(
        user_id=manager.id,
        account_id=account.id,
        name="Shared bot",
        strategy_type="indicator_based",
        strategy_config={},
        product_ids=["BTC-USD"],
        is_active=True,
    )
    db_session.add(bot)
    await db_session.flush()

    @asynccontextmanager
    async def session_factory():
        yield db_session

    loader = StreamRequirementLoader(session_factory=session_factory, stable_pair_predicate=lambda _pair: False)
    index = await loader.load_subscription_index({"BTC-USD"})

    assert (index.subscription_for_bot(bot.id) is not None) is expected


@pytest.mark.asyncio
async def test_loader_canonicalizes_legacy_conditional_dca_requirements(db_session):
    user = User(email="stream-legacy-conditional@example.com", hashed_password="x", created_at=utcnow())
    db_session.add(user)
    await db_session.flush()
    account = Account(user_id=user.id, name="Legacy", type="cex", exchange="coinbase", is_active=True)
    db_session.add(account)
    await db_session.flush()
    bot = Bot(
        user_id=user.id,
        account_id=account.id,
        name="Legacy conditional",
        strategy_type="conditional_dca",
        strategy_config={
            "base_order_conditions": [{"indicator": "rsi", "timeframe": "ONE_MINUTE"}],
        },
        product_ids=["BTC-USD"],
        is_active=True,
    )
    db_session.add(bot)
    await db_session.flush()

    @asynccontextmanager
    async def session_factory():
        yield db_session

    loader = StreamRequirementLoader(session_factory=session_factory, stable_pair_predicate=lambda _pair: False)

    subscription = (await loader.load_subscription_index({"BTC-USD"})).subscription_for_bot(bot.id)

    assert subscription.strategy_type == "conditional_dca"
    assert subscription.requirements == (("BTC-USD", "ONE_MINUTE", 200),)


@pytest.mark.asyncio
async def test_loader_applies_stable_and_category_filters_before_building(db_session):
    user = User(email="stream-filter@example.com", hashed_password="x", is_active=True, created_at=utcnow())
    db_session.add(user)
    await db_session.flush()
    account = Account(
        user_id=user.id, name="Coinbase", type="cex", exchange="coinbase", is_active=True,
    )
    db_session.add(account)
    await db_session.flush()
    bot = Bot(
        user_id=user.id, account_id=account.id, name="Filtered", strategy_type="indicator_based",
        strategy_config={"skip_stable_pairs": True, "allowed_categories": ["CORE"]},
        product_ids=["BTC-USD", "USDC-USD", "DOGE-USD"], is_active=True,
    )
    db_session.add(bot)
    await db_session.flush()

    @asynccontextmanager
    async def session_factory():
        yield db_session

    category_filter = AsyncMock(return_value=["BTC-USD"])
    requirement_builder = MagicMock(return_value={("BTC-USD", "ONE_MINUTE"): 200})
    loader = StreamRequirementLoader(
        session_factory=session_factory,
        category_filter=category_filter,
        requirement_builder=requirement_builder,
        stable_pair_predicate=lambda pair: pair == "USDC-USD",
    )

    requirements = await loader.load_requirements({"BTC-USD", "USDC-USD", "DOGE-USD"})

    assert requirements == {("BTC-USD", "ONE_MINUTE"): 200}
    assert category_filter.await_args.args[1] == ["BTC-USD", "DOGE-USD"]
    assert category_filter.await_args.kwargs["user_id"] == user.id
    requirement_builder.assert_called_once_with(bot, ["BTC-USD"])


@pytest.mark.asyncio
async def test_loader_restores_only_exact_account_open_position_pairs(db_session):
    owner = User(email="stream-owner@example.com", hashed_password="x", is_active=True, created_at=utcnow())
    outsider = User(email="stream-outsider@example.com", hashed_password="x", is_active=True, created_at=utcnow())
    db_session.add_all([owner, outsider])
    await db_session.flush()
    account = Account(
        user_id=owner.id, name="Managed Coinbase", type="cex", exchange="coinbase", is_active=True,
    )
    other_account = Account(
        user_id=outsider.id, name="Other Coinbase", type="cex", exchange="coinbase", is_active=True,
    )
    db_session.add_all([account, other_account])
    await db_session.flush()
    bot = Bot(
        user_id=owner.id, account_id=account.id, name="Owner", strategy_type="indicator_based",
        strategy_config={"skip_stable_pairs": True, "allowed_categories": ["CORE"]},
        product_ids=["BTC-USD", "DELIST-USD"], is_active=True,
    )
    db_session.add(bot)
    await db_session.flush()
    db_session.add_all([
        Position(
            bot_id=bot.id, account_id=account.id, user_id=owner.id,
            product_id="DELIST-USD", status="open",
        ),
        Position(
            bot_id=bot.id, account_id=other_account.id, user_id=outsider.id,
            product_id="LEAK-USD", status="open",
        ),
    ])
    await db_session.flush()

    @asynccontextmanager
    async def session_factory():
        yield db_session

    category_filter = AsyncMock(return_value=["BTC-USD"])
    requirement_builder = MagicMock(
        side_effect=lambda _bot, pairs: {(pair, "ONE_MINUTE"): 100 for pair in pairs},
    )
    loader = StreamRequirementLoader(
        session_factory=session_factory,
        category_filter=category_filter,
        requirement_builder=requirement_builder,
        stable_pair_predicate=lambda pair: pair == "DELIST-USD",
    )

    index = await loader.load_subscription_index({"BTC-USD", "DELIST-USD", "LEAK-USD"})
    requirements = index.requirements

    assert requirements == {
        ("BTC-USD", "ONE_MINUTE"): 100,
        ("DELIST-USD", "ONE_MINUTE"): 100,
    }
    assert category_filter.await_args.kwargs["user_id"] == owner.id
    assert requirement_builder.call_args_list == [
        call(bot, ["BTC-USD"]),
        call(bot, ["DELIST-USD"]),
    ]
    subscription = index.subscription_for_bot(bot.id)
    assert subscription.category_user_id == owner.id
    assert subscription.account_id == account.id
    assert subscription.open_position_product_ids == ("DELIST-USD",)
    assert all(requirement[0] != "LEAK-USD" for requirement in subscription.requirements)


@pytest.mark.asyncio
async def test_loader_uses_only_exact_account_frozen_position_requirements(db_session):
    owner = User(email="stream-frozen-owner@example.com", hashed_password="x", is_active=True, created_at=utcnow())
    outsider = User(
        email="stream-frozen-outsider@example.com", hashed_password="x", is_active=True, created_at=utcnow(),
    )
    db_session.add_all([owner, outsider])
    await db_session.flush()
    accounts = [
        Account(user_id=owner.id, name="Exact", type="cex", exchange="coinbase", is_active=True),
        Account(user_id=owner.id, name="Same user foreign", type="cex", exchange="coinbase", is_active=True),
        Account(user_id=outsider.id, name="Other user foreign", type="cex", exchange="coinbase", is_active=True),
    ]
    db_session.add_all(accounts)
    await db_session.flush()
    bot = Bot(
        user_id=owner.id,
        account_id=accounts[0].id,
        name="Frozen requirements",
        strategy_type="indicator_based",
        strategy_config={
            "base_order_conditions": [{"indicator": "rsi", "timeframe": "ONE_MINUTE"}],
        },
        product_ids=["BTC-USD"],
        is_active=True,
    )
    db_session.add(bot)
    await db_session.flush()
    exact_position = Position(
        bot_id=bot.id,
        account_id=accounts[0].id,
        user_id=owner.id,
        product_id="ETH-USD",
        status="open",
        strategy_config_snapshot={
            "take_profit_conditions": [{"indicator": "macd", "timeframe": "FOUR_HOUR"}],
        },
    )
    db_session.add_all([
        exact_position,
        Position(
            bot_id=bot.id,
            account_id=accounts[1].id,
            user_id=owner.id,
            product_id="DOGE-USD",
            status="open",
            strategy_config_snapshot={
                "take_profit_conditions": [{"indicator": "rsi", "timeframe": "ONE_DAY"}],
            },
        ),
        Position(
            bot_id=bot.id,
            account_id=accounts[2].id,
            user_id=outsider.id,
            product_id="SOL-USD",
            status="open",
            strategy_config_snapshot={
                "take_profit_conditions": [{"indicator": "rsi", "timeframe": "ONE_HOUR"}],
            },
        ),
    ])
    await db_session.flush()

    @asynccontextmanager
    async def session_factory():
        yield db_session

    def strict_entry_builder(entry_bot, pairs):
        return build_bot_candle_requirements(entry_bot, pairs)

    loader = StreamRequirementLoader(
        session_factory=session_factory,
        category_filter=AsyncMock(),
        requirement_builder=strict_entry_builder,
        frozen_requirement_builder=build_bot_candle_requirements,
        stable_pair_predicate=lambda _pair: False,
    )

    index = await loader.load_subscription_index({"BTC-USD", "ETH-USD", "DOGE-USD", "SOL-USD"})

    subscription = index.subscription_for_bot(bot.id)
    assert subscription.open_position_product_ids == ("ETH-USD",)
    assert subscription.requirements == (
        ("BTC-USD", "ONE_MINUTE", 200),
        ("ETH-USD", "FOUR_HOUR", 74),
    )

    redis = AsyncMock()
    publisher = StreamSubscriptionInvalidationPublisher(redis)
    publisher.install()
    try:
        exact_position.strategy_config_snapshot = {
            "take_profit_conditions": [{"indicator": "rsi", "timeframe": "ONE_DAY"}],
        }
        flag_modified(exact_position, "strategy_config_snapshot")
        await db_session.commit()
        await asyncio.sleep(0)

        redis.publish.assert_awaited_once_with(STREAM_SUBSCRIPTION_INVALIDATION_CHANNEL, "1")
        refreshed = await loader.load_subscription_index({"BTC-USD", "ETH-USD", "DOGE-USD", "SOL-USD"})
        assert refreshed.subscription_for_bot(bot.id).requirements == (
            ("BTC-USD", "ONE_MINUTE", 200),
            ("ETH-USD", "ONE_DAY", 100),
        )
    finally:
        publisher.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("active", [True, False])
async def test_active_open_pair_unions_current_entry_and_frozen_requirements(db_session, active):
    user = User(
        email=f"stream-open-union-{active}@example.com",
        hashed_password="x",
        is_active=True,
        created_at=utcnow(),
    )
    db_session.add(user)
    await db_session.flush()
    account = Account(user_id=user.id, name="Union", type="cex", exchange="coinbase", is_active=True)
    db_session.add(account)
    await db_session.flush()
    bot = Bot(
        user_id=user.id,
        account_id=account.id,
        name="Union requirements",
        strategy_type="indicator_based",
        strategy_config={
            "base_order_conditions": [{"indicator": "rsi", "timeframe": "ONE_MINUTE"}],
            "max_simultaneous_same_pair": 2,
            "max_safety_orders": 0,
        },
        product_ids=["BTC-USD"],
        is_active=active,
    )
    db_session.add(bot)
    await db_session.flush()
    db_session.add(Position(
        bot_id=bot.id,
        account_id=account.id,
        user_id=user.id,
        product_id="BTC-USD",
        status="open",
        strategy_config_snapshot={
            "take_profit_conditions": [{"indicator": "macd", "timeframe": "FOUR_HOUR"}],
        },
    ))
    await db_session.flush()

    @asynccontextmanager
    async def session_factory():
        yield db_session

    loader = StreamRequirementLoader(
        session_factory=session_factory,
        category_filter=AsyncMock(),
        stable_pair_predicate=lambda _pair: False,
    )

    subscription = (await loader.load_subscription_index({"BTC-USD"})).subscription_for_bot(bot.id)

    expected = [("BTC-USD", "FOUR_HOUR", 74)]
    if active:
        expected.append(("BTC-USD", "ONE_MINUTE", 200))
    assert subscription.requirements == tuple(expected)
    expected_evaluation = [("BTC-USD", "FOUR_HOUR", 74)]
    if active:
        expected_evaluation.append(("BTC-USD", "ONE_MINUTE", 200))
    assert subscription.evaluation_requirements == tuple(expected_evaluation)


@pytest.mark.asyncio
async def test_empty_frozen_snapshot_does_not_inherit_later_bot_config(db_session):
    user = User(email="stream-empty-frozen@example.com", hashed_password="x", is_active=True, created_at=utcnow())
    db_session.add(user)
    await db_session.flush()
    account = Account(user_id=user.id, name="Empty frozen", type="cex", exchange="coinbase", is_active=True)
    db_session.add(account)
    await db_session.flush()
    bot = Bot(
        user_id=user.id,
        account_id=account.id,
        name="Empty frozen",
        strategy_type="indicator_based",
        strategy_config={
            "base_order_conditions": [{"indicator": "rsi", "timeframe": "ONE_MINUTE"}],
        },
        product_ids=["BTC-USD"],
        is_active=False,
    )
    db_session.add(bot)
    await db_session.flush()
    db_session.add(Position(
        bot_id=bot.id,
        account_id=account.id,
        user_id=user.id,
        product_id="BTC-USD",
        status="open",
        strategy_config_snapshot={},
    ))
    await db_session.flush()

    @asynccontextmanager
    async def session_factory():
        yield db_session

    loader = StreamRequirementLoader(
        session_factory=session_factory,
        category_filter=AsyncMock(),
        stable_pair_predicate=lambda _pair: False,
    )

    subscription = (await loader.load_subscription_index({"BTC-USD"})).subscription_for_bot(bot.id)

    assert subscription.requirements == (("BTC-USD", "FIVE_MINUTE", 100),)


@pytest.mark.asyncio
async def test_loader_keeps_stopped_bot_only_for_exact_account_open_positions(db_session):
    user = User(email="stream-stopped@example.com", hashed_password="x", is_active=True, created_at=utcnow())
    db_session.add(user)
    await db_session.flush()
    accounts = [
        Account(user_id=user.id, name="Live", type="cex", exchange="coinbase", is_active=True),
        Account(user_id=user.id, name="Other", type="cex", exchange="coinbase", is_active=True),
    ]
    db_session.add_all(accounts)
    await db_session.flush()
    bot = Bot(
        user_id=user.id,
        account_id=accounts[0].id,
        name="Stopped with position",
        strategy_type="indicator_based",
        strategy_config={},
        product_ids=["BTC-USD", "ETH-USD"],
        is_active=False,
    )
    db_session.add(bot)
    await db_session.flush()
    db_session.add_all([
        Position(
            bot_id=bot.id, account_id=accounts[0].id, user_id=user.id,
            product_id="ETH-USD", status="open",
        ),
        Position(
            bot_id=bot.id, account_id=accounts[1].id, user_id=user.id,
            product_id="BTC-USD", status="open",
        ),
    ])
    await db_session.flush()

    @asynccontextmanager
    async def session_factory():
        yield db_session

    requirement_builder = MagicMock(
        side_effect=lambda _bot, pairs: {(pair, "ONE_MINUTE"): 100 for pair in pairs},
    )
    loader = StreamRequirementLoader(
        session_factory=session_factory,
        category_filter=AsyncMock(),
        requirement_builder=requirement_builder,
        stable_pair_predicate=lambda _pair: False,
        subscription_only_bot_ids=(bot.id,),
    )

    index = await loader.load_subscription_index({"BTC-USD", "ETH-USD"})

    subscription = index.subscription_for_bot(bot.id)
    assert subscription.account_id == accounts[0].id
    assert subscription.evaluation_enabled is True
    assert subscription.evaluation_requirements == (("ETH-USD", "ONE_MINUTE", 100),)
    assert subscription.open_position_product_ids == ("ETH-USD",)
    assert subscription.requirements == (("ETH-USD", "ONE_MINUTE", 100),)
    requirement_builder.assert_called_once_with(bot, ["ETH-USD"])


@pytest.mark.asyncio
async def test_loader_excludes_stopped_bot_with_only_foreign_account_positions(db_session):
    owner = User(email="stream-stopped-owner@example.com", hashed_password="x", is_active=True, created_at=utcnow())
    outsider = User(
        email="stream-stopped-outsider@example.com", hashed_password="x", is_active=True, created_at=utcnow(),
    )
    db_session.add_all([owner, outsider])
    await db_session.flush()
    accounts = [
        Account(user_id=owner.id, name="Bot account", type="cex", exchange="coinbase", is_active=True),
        Account(user_id=owner.id, name="Same-user account", type="cex", exchange="coinbase", is_active=True),
        Account(user_id=outsider.id, name="Outsider account", type="cex", exchange="coinbase", is_active=True),
    ]
    db_session.add_all(accounts)
    await db_session.flush()
    bot = Bot(
        user_id=owner.id,
        account_id=accounts[0].id,
        name="Stopped without exact position",
        strategy_type="indicator_based",
        strategy_config={},
        product_ids=["BTC-USD", "ETH-USD"],
        is_active=False,
    )
    db_session.add(bot)
    await db_session.flush()
    db_session.add_all([
        Position(
            bot_id=bot.id, account_id=accounts[1].id, user_id=owner.id,
            product_id="BTC-USD", status="open",
        ),
        Position(
            bot_id=bot.id, account_id=accounts[2].id, user_id=outsider.id,
            product_id="ETH-USD", status="open",
        ),
    ])
    await db_session.flush()

    @asynccontextmanager
    async def session_factory():
        yield db_session

    requirement_builder = MagicMock()
    loader = StreamRequirementLoader(
        session_factory=session_factory,
        category_filter=AsyncMock(),
        requirement_builder=requirement_builder,
        stable_pair_predicate=lambda _pair: False,
    )

    index = await loader.load_subscription_index({"BTC-USD", "ETH-USD"})

    assert index.subscriptions == ()
    requirement_builder.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('market,exchange', [('perps', 'cex'), ('spot', 'dex')])
async def test_loader_does_not_enroll_opted_in_unsupported_execution_market(db_session, market, exchange):
    user = User(email='stream-market-boundary@example.com', hashed_password='x', created_at=utcnow())
    db_session.add(user)
    await db_session.flush()
    account = Account(user_id=user.id, name='Coinbase', type='cex', exchange='coinbase', is_active=True)
    db_session.add(account)
    await db_session.flush()
    bot = Bot(
        user_id=user.id, account_id=account.id, name='Unsupported market', strategy_type='indicator_based',
        strategy_config={'streaming_enabled': True}, product_ids=['BTC-USD'], is_active=True,
        market_type=market, exchange_type=exchange,
    )
    db_session.add(bot)
    await db_session.flush()

    @asynccontextmanager
    async def session_factory():
        yield db_session

    loader = StreamRequirementLoader(session_factory=session_factory)
    assert (await loader.load_subscription_index({'BTC-USD'})).subscriptions == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("direction", ["long", "short"])
@pytest.mark.parametrize(("max_safety_orders", "expect_base_phase"), [(2, True), (3, False)])
async def test_open_position_trade_aggregation_preserves_phase_requirements(
    db_session, direction, max_safety_orders, expect_base_phase,
):
    user = User(email="stream-no-trade-overfetch@example.com", hashed_password="x", created_at=utcnow())
    db_session.add(user)
    await db_session.flush()
    account = Account(user_id=user.id, name="Coinbase", type="cex", exchange="coinbase", is_active=True)
    db_session.add(account)
    await db_session.flush()
    bot = Bot(
        user_id=user.id,
        account_id=account.id,
        name="Open position trade projection",
        strategy_type="indicator_based",
        strategy_config={
            "base_order_conditions": [{"indicator": "rsi", "timeframe": "ONE_MINUTE"}],
            "take_profit_conditions": [{"indicator": "macd", "timeframe": "FIVE_MINUTE"}],
            "max_simultaneous_same_pair": 2,
            "max_safety_orders": max_safety_orders,
        },
        product_ids=["BTC-USD"],
        is_active=True,
    )
    db_session.add(bot)
    await db_session.flush()
    position = Position(
        bot_id=bot.id,
        account_id=account.id,
        user_id=user.id,
        product_id="BTC-USD",
        status="open",
        direction=direction,
    )
    db_session.add(position)
    await db_session.flush()
    entry_side = "sell" if direction == "short" else "buy"
    exit_side = "buy" if direction == "short" else "sell"
    base_trade = Trade(
        position_id=position.id,
        side=entry_side,
        quote_amount=100.0,
        base_amount=0.1,
        price=1000.0,
        trade_type="initial",
        dca_levels=1,
        fee_quote=1.0,
        trigger_reason="initial order",
    )
    cascade_trade = Trade(
        position_id=position.id,
        side=entry_side,
        quote_amount=200.0,
        base_amount=0.2,
        price=900.0,
        trade_type="dca",
        dca_levels=2,
    )
    closing_trade = Trade(
        position_id=position.id,
        side=exit_side,
        quote_amount=100.0,
        base_amount=0.1,
        price=1100.0,
        trade_type="sell" if direction == "long" else "buy",
        dca_levels=50,
    )
    db_session.add_all([base_trade, cascade_trade, closing_trade])
    await db_session.flush()
    for trade in (base_trade, cascade_trade, closing_trade):
        db_session.expire(trade)

    @asynccontextmanager
    async def session_factory():
        yield db_session

    loader = StreamRequirementLoader(
        session_factory=session_factory,
        category_filter=AsyncMock(),
        requirement_builder=lambda _bot, pairs: {
            (pair, timeframe): 100
            for pair in pairs
            for timeframe in ("ONE_MINUTE", "FIVE_MINUTE")
        },
        stable_pair_predicate=lambda _pair: False,
    )
    index = await loader.load_subscription_index({"BTC-USD"})

    subscription = index.subscription_for_bot(bot.id)
    assert subscription.account_id == account.id
    assert subscription.open_position_product_ids == ("BTC-USD",)
    expected_evaluation_requirements = [("BTC-USD", "FIVE_MINUTE", 100)]
    if expect_base_phase:
        expected_evaluation_requirements.append(("BTC-USD", "ONE_MINUTE", 100))
    assert subscription.evaluation_requirements == tuple(expected_evaluation_requirements)
    assert "trades" in sa_inspect(position).unloaded


@pytest.mark.asyncio
async def test_open_position_trade_aggregation_isolated_by_account_and_user(db_session):
    owner = User(email="stream-trade-scope-owner@example.com", hashed_password="x", created_at=utcnow())
    outsider = User(email="stream-trade-scope-outsider@example.com", hashed_password="x", created_at=utcnow())
    db_session.add_all([owner, outsider])
    await db_session.flush()
    accounts = [
        Account(user_id=owner.id, name="Owner A", type="cex", exchange="coinbase", is_active=True),
        Account(user_id=owner.id, name="Owner B", type="cex", exchange="coinbase", is_active=True),
        Account(user_id=outsider.id, name="Outsider", type="cex", exchange="coinbase", is_active=True),
    ]
    db_session.add_all(accounts)
    await db_session.flush()
    bots = [
        Bot(
            user_id=user.id,
            account_id=account.id,
            name=name,
            strategy_type="indicator_based",
            strategy_config={
                "base_order_conditions": [{"indicator": "rsi", "timeframe": "ONE_MINUTE"}],
                "take_profit_conditions": [{"indicator": "macd", "timeframe": "FIVE_MINUTE"}],
                "max_simultaneous_same_pair": 2,
                "max_safety_orders": 2,
            },
            product_ids=["BTC-USD"],
            is_active=True,
        )
        for user, account, name in (
            (owner, accounts[0], "Primary"),
            (owner, accounts[1], "Same user other account"),
            (outsider, accounts[2], "Different user"),
        )
    ]
    db_session.add_all(bots)
    await db_session.flush()
    positions = [
        Position(
            bot_id=bot.id,
            account_id=bot.account_id,
            user_id=bot.user_id,
            product_id="BTC-USD",
            status="open",
            direction="long",
        )
        for bot in bots
    ]
    db_session.add_all(positions)
    await db_session.flush()
    for position, deployed_levels in zip(positions, (1, 3, 3)):
        db_session.add(Trade(
            position_id=position.id,
            side="buy",
            quote_amount=100.0,
            base_amount=0.1,
            price=1000.0,
            trade_type="initial",
            dca_levels=deployed_levels,
        ))
    await db_session.flush()

    @asynccontextmanager
    async def session_factory():
        yield db_session

    loader = StreamRequirementLoader(
        session_factory=session_factory,
        category_filter=AsyncMock(),
        stable_pair_predicate=lambda _pair: False,
    )
    index = await loader.load_subscription_index({"BTC-USD"})

    for bot, account in zip(bots, accounts):
        subscription = index.subscription_for_bot(bot.id)
        assert subscription.account_id == account.id
        expected = (("BTC-USD", "FIVE_MINUTE", 200),)
        if bot.id != bots[0].id:
            expected = (("BTC-USD", "FIVE_MINUTE", 200), ("BTC-USD", "ONE_MINUTE", 200))
        assert subscription.evaluation_requirements == expected
