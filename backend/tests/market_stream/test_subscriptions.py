import pytest

from app.market_stream.subscriptions import BotStreamSubscription, StreamSubscriptionIndex


def _subscription(
    bot_id: int,
    account_id: int,
    *,
    product_id: str = "BTC-USD",
    timeframes: tuple[tuple[str, int], ...] = (("ONE_MINUTE", 200), ("FIVE_MINUTE", 100)),
) -> BotStreamSubscription:
    return BotStreamSubscription(
        bot_id=bot_id,
        category_user_id=bot_id + 100,
        account_id=account_id,
        strategy_type="indicator_based",
        requirements=tuple((product_id, timeframe, lookback) for timeframe, lookback in timeframes),
        open_position_product_ids=(),
    )


def test_index_routes_fastest_close_to_full_account_scoped_subscriptions():
    first = _subscription(1, 10)
    second = _subscription(2, 20, timeframes=(("THREE_MINUTE", 150),))
    index = StreamSubscriptionIndex((first, second))

    assert index.requirements == {
        ("BTC-USD", "ONE_MINUTE"): 200,
        ("BTC-USD", "FIVE_MINUTE"): 100,
        ("BTC-USD", "THREE_MINUTE"): 150,
    }
    assert index.subscriptions_for_close("BTC-USD", "ONE_MINUTE") == (first,)
    assert index.subscriptions_for_close("BTC-USD", "THREE_MINUTE") == (second,)
    assert index.subscriptions_for_close("BTC-USD", "FIVE_MINUTE") == ()
    assert index.subscription_for_bot(1).account_id == 10
    assert index.subscription_for_bot(2).account_id == 20


def test_index_rejects_duplicate_bot_or_missing_account_scope():
    subscription = _subscription(1, 10)

    with pytest.raises(ValueError, match="duplicate bot"):
        StreamSubscriptionIndex((subscription, subscription))
    with pytest.raises(ValueError, match="account"):
        _subscription(1, 0)


def test_same_close_fans_out_accounts_while_public_lookback_max_merges():
    first = _subscription(1, 10, timeframes=(("ONE_MINUTE", 100),))
    second = _subscription(2, 20, timeframes=(("ONE_MINUTE", 200),))
    index = StreamSubscriptionIndex((first, second))

    assert index.requirements == {("BTC-USD", "ONE_MINUTE"): 200}
    assert index.subscriptions_for_close("BTC-USD", "ONE_MINUTE") == (first, second)
    assert [subscription.account_id for subscription in index.subscriptions] == [10, 20]
    assert [subscription.category_user_id for subscription in index.subscriptions] == [101, 102]


def test_subscription_rejects_requirement_for_unknown_timeframe():
    with pytest.raises(ValueError, match="requirement"):
        _subscription(1, 10, timeframes=(("NOT_REAL", 10),))
