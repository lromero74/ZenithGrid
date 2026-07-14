import asyncio
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import update

from app.market_stream.invalidation import (
    STREAM_SUBSCRIPTION_INVALIDATION_CHANNEL,
    StreamSubscriptionInvalidationPublisher,
)
from app.models import Account, BlacklistedCoin, Bot, BotProduct, Position, Settings, User
from app.utils.timeutil import utcnow


@pytest.mark.asyncio
async def test_relevant_committed_changes_publish_one_payload_without_tenant_data(db_session):
    redis = AsyncMock()
    publisher = StreamSubscriptionInvalidationPublisher(redis)
    publisher.install()
    try:
        user = User(email="stream-invalidation@example.com", hashed_password="x", is_active=True, created_at=utcnow())
        db_session.add(user)
        await db_session.flush()
        account = Account(
            user_id=user.id, name="Coinbase", type="cex", exchange="coinbase", is_active=True,
        )
        db_session.add(account)
        await db_session.flush()
        bot = Bot(
            user_id=user.id, account_id=account.id, name="Invalidate", strategy_type="indicator_based",
            strategy_config={}, product_ids=["BTC-USD"], is_active=True,
        )
        db_session.add(bot)

        await db_session.commit()
        await asyncio.sleep(0)

        redis.publish.assert_awaited_once_with(STREAM_SUBSCRIPTION_INVALIDATION_CHANNEL, "1")
    finally:
        publisher.close()


@pytest.mark.asyncio
async def test_rollback_and_irrelevant_updates_do_not_publish(db_session):
    redis = AsyncMock()
    publisher = StreamSubscriptionInvalidationPublisher(redis)
    publisher.install()
    try:
        setting = Settings(key="unrelated_setting", value="before", value_type="string")
        db_session.add(setting)
        await db_session.commit()
        setting.value = "after"
        await db_session.commit()
        user = User(email="stream-rollback@example.com", hashed_password="x", is_active=True, created_at=utcnow())
        db_session.add(user)
        await db_session.flush()
        account = Account(user_id=user.id, name="Rollback", type="cex", exchange="coinbase", is_active=True)
        db_session.add(account)
        await db_session.flush()
        account.is_active = False
        await db_session.rollback()
        await asyncio.sleep(0)

        redis.publish.assert_not_awaited()
    finally:
        publisher.close()


@pytest.mark.asyncio
async def test_position_category_and_allowed_category_changes_publish(db_session):
    redis = AsyncMock()
    publisher = StreamSubscriptionInvalidationPublisher(redis)
    publisher.install()
    try:
        user = User(email="stream-membership@example.com", hashed_password="x", is_active=True, created_at=utcnow())
        db_session.add(user)
        await db_session.flush()
        account = Account(user_id=user.id, name="Membership", type="cex", exchange="coinbase", is_active=True)
        db_session.add(account)
        await db_session.flush()
        bot = Bot(
            user_id=user.id, account_id=account.id, name="Membership", strategy_type="indicator_based",
            strategy_config={}, product_ids=["BTC-USD"], is_active=False,
        )
        db_session.add(bot)
        await db_session.flush()
        db_session.add_all([
            Position(
                bot_id=bot.id, account_id=account.id, user_id=user.id,
                product_id="BTC-USD", status="open",
            ),
            BlacklistedCoin(user_id=user.id, symbol="BTC", reason="[DELIST_RISK] test"),
            Settings(key="allowed_coin_categories", value='["APPROVED"]', value_type="json"),
        ])

        await db_session.commit()
        await asyncio.sleep(0)

        redis.publish.assert_awaited_once_with(STREAM_SUBSCRIPTION_INVALIDATION_CHANNEL, "1")
    finally:
        publisher.close()


@pytest.mark.asyncio
async def test_redis_publish_failure_is_contained_after_commit(db_session, caplog):
    redis = AsyncMock()
    redis.publish.side_effect = ConnectionError("Redis unavailable")
    publisher = StreamSubscriptionInvalidationPublisher(redis)
    publisher.install()
    try:
        db_session.add(Settings(
            key="allowed_coin_categories", value='["APPROVED"]', value_type="json",
        ))

        await db_session.commit()
        await asyncio.sleep(0)

        assert "periodic fallback remains active" in caplog.text
    finally:
        publisher.close()


@pytest.mark.asyncio
async def test_junction_only_pair_change_publishes_after_commit(db_session):
    redis = AsyncMock()
    publisher = StreamSubscriptionInvalidationPublisher(redis)
    publisher.install()
    try:
        user = User(email="stream-junction@example.com", hashed_password="x", is_active=True, created_at=utcnow())
        db_session.add(user)
        await db_session.flush()
        account = Account(user_id=user.id, name="Junction", type="cex", exchange="coinbase", is_active=True)
        db_session.add(account)
        await db_session.flush()
        bot = Bot(
            user_id=user.id, account_id=account.id, name="Junction", strategy_type="indicator_based",
            strategy_config={}, product_ids=[], is_active=True,
        )
        db_session.add(bot)
        await db_session.commit()
        await asyncio.sleep(0)
        redis.reset_mock()

        product = BotProduct(bot_id=bot.id, product_id="BTC-USD")
        db_session.add(product)
        await db_session.commit()
        await asyncio.sleep(0)

        redis.publish.assert_awaited_once_with(STREAM_SUBSCRIPTION_INVALIDATION_CHANNEL, "1")
    finally:
        publisher.close()


@pytest.mark.asyncio
async def test_bulk_bot_update_publishes_only_after_commit(db_session):
    redis = AsyncMock()
    publisher = StreamSubscriptionInvalidationPublisher(redis)
    publisher.install()
    try:
        user = User(email="stream-bulk@example.com", hashed_password="x", is_active=True, created_at=utcnow())
        db_session.add(user)
        await db_session.flush()
        account = Account(user_id=user.id, name="Bulk", type="cex", exchange="coinbase", is_active=True)
        db_session.add(account)
        await db_session.flush()
        bot = Bot(
            user_id=user.id, account_id=account.id, name="Bulk", strategy_type="indicator_based",
            strategy_config={}, product_ids=["BTC-USD"], is_active=True,
        )
        db_session.add(bot)
        await db_session.commit()
        bot_id = bot.id
        await asyncio.sleep(0)
        redis.reset_mock()

        await db_session.execute(update(Bot).where(Bot.id == bot_id).values(is_active=False))
        await db_session.rollback()
        await asyncio.sleep(0)
        redis.publish.assert_not_awaited()

        await db_session.execute(update(Bot).where(Bot.id == bot_id).values(is_active=False))
        await db_session.commit()
        await asyncio.sleep(0)

        redis.publish.assert_awaited_once_with(STREAM_SUBSCRIPTION_INVALIDATION_CHANNEL, "1")
    finally:
        publisher.close()


@pytest.mark.asyncio
async def test_nested_commit_waits_for_outer_commit(db_session):
    redis = AsyncMock()
    publisher = StreamSubscriptionInvalidationPublisher(redis)
    publisher.install()
    try:
        user = User(email="stream-nested@example.com", hashed_password="x", is_active=True, created_at=utcnow())
        db_session.add(user)
        await db_session.flush()
        account = Account(user_id=user.id, name="Nested", type="cex", exchange="coinbase", is_active=True)
        db_session.add(account)
        await db_session.commit()
        await asyncio.sleep(0)
        redis.reset_mock()

        account.is_active = False
        await db_session.flush()
        nested = await db_session.begin_nested()
        await nested.commit()
        await asyncio.sleep(0)
        redis.publish.assert_not_awaited()

        await db_session.commit()
        await asyncio.sleep(0)
        redis.publish.assert_awaited_once_with(STREAM_SUBSCRIPTION_INVALIDATION_CHANNEL, "1")
    finally:
        publisher.close()


@pytest.mark.asyncio
async def test_nested_rollback_does_not_erase_outer_invalidation(db_session):
    redis = AsyncMock()
    publisher = StreamSubscriptionInvalidationPublisher(redis)
    publisher.install()
    try:
        user = User(email="stream-savepoint@example.com", hashed_password="x", is_active=True, created_at=utcnow())
        db_session.add(user)
        await db_session.flush()
        account = Account(user_id=user.id, name="Savepoint", type="cex", exchange="coinbase", is_active=True)
        db_session.add(account)
        await db_session.commit()
        await asyncio.sleep(0)
        redis.reset_mock()

        account.is_active = False
        await db_session.flush()
        nested = await db_session.begin_nested()
        db_session.add(Settings(key="allowed_coin_categories", value='["APPROVED"]', value_type="json"))
        await db_session.flush()
        await nested.rollback()

        await db_session.commit()
        await asyncio.sleep(0)
        redis.publish.assert_awaited_once_with(STREAM_SUBSCRIPTION_INVALIDATION_CHANNEL, "1")
    finally:
        publisher.close()
