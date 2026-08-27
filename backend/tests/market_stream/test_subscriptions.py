from unittest.mock import patch

import pytest

import app.market_stream.subscriptions as subscriptions
from app.market_stream.subscriptions import (
    BotStreamSubscription,
    StreamSubscriptionIndex,
    subscription_fingerprint,
)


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


def test_index_routes_on_phase_applicable_requirements_while_retaining_all_history():
    subscription = BotStreamSubscription(
        bot_id=1,
        category_user_id=101,
        account_id=10,
        strategy_type="indicator_based",
        requirements=(("BTC-USD", "ONE_MINUTE", 200), ("BTC-USD", "FIVE_MINUTE", 200)),
        open_position_product_ids=(),
        evaluation_requirements=(("BTC-USD", "FIVE_MINUTE", 200),),
    )
    index = StreamSubscriptionIndex((subscription,))

    assert index.requirements == {
        ("BTC-USD", "ONE_MINUTE"): 200,
        ("BTC-USD", "FIVE_MINUTE"): 200,
    }
    assert index.subscriptions_for_close("BTC-USD", "ONE_MINUTE") == ()
    assert index.subscriptions_for_close("BTC-USD", "FIVE_MINUTE") == (subscription,)
    assert index.requirements_for_close("BTC-USD", "FIVE_MINUTE") == {"FIVE_MINUTE": 200}


def test_subscription_only_bot_retains_public_history_without_evaluation_route():
    subscription = BotStreamSubscription(
        bot_id=1,
        category_user_id=101,
        account_id=10,
        strategy_type="indicator_based",
        requirements=(("BTC-USD", "ONE_MINUTE", 200),),
        open_position_product_ids=(),
        evaluation_requirements=(),
        evaluation_enabled=False,
    )
    index = StreamSubscriptionIndex((subscription,))

    assert index.requirements == {("BTC-USD", "ONE_MINUTE"): 200}
    assert index.route_count == 0
    assert index.subscription_for_bot(1) is subscription
    assert index.subscriptions_for_close("BTC-USD", "ONE_MINUTE") == ()
    assert index.requirements_for_close("BTC-USD", "ONE_MINUTE") == {}


def test_subscription_only_mode_rejects_any_evaluation_route():
    with pytest.raises(ValueError, match="subscription-only"):
        BotStreamSubscription(
            bot_id=1,
            category_user_id=101,
            account_id=10,
            strategy_type="indicator_based",
            requirements=(("BTC-USD", "ONE_MINUTE", 200),),
            open_position_product_ids=(),
            evaluation_requirements=(("BTC-USD", "ONE_MINUTE", 200),),
            evaluation_enabled=False,
        )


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


def test_index_returns_requirements_for_exact_account_scoped_routes():
    selected = _subscription(1, 10, product_id="BTC-USD")
    other_account = _subscription(2, 20, product_id="ETH-USD")
    other_bot = _subscription(3, 10, product_id="SOL-USD")
    index = StreamSubscriptionIndex((selected, other_account, other_bot))

    assert index.requirements_for_routes(((10, 1, 101),)) == {
        ("BTC-USD", "ONE_MINUTE"): 200,
        ("BTC-USD", "FIVE_MINUTE"): 100,
    }
    scoped = index.for_routes(((10, 1, 101),))
    assert scoped.subscriptions == (selected,)


def test_index_keeps_live_execution_routes_and_skips_stopped_ones():
    live = _subscription(1, 10)
    index = StreamSubscriptionIndex((live,))

    scoped = index.for_present_routes(((10, 1, 101), (11, 99, 199)))

    assert scoped.subscriptions == (live,)
    with pytest.raises(ValueError, match="no live canary subscriptions"):
        index.for_present_routes(((11, 99, 199),))


def test_index_rejects_unknown_acceptance_route():
    index = StreamSubscriptionIndex((_subscription(1, 10),))

    with pytest.raises(ValueError, match="acceptance route"):
        index.requirements_for_routes(((10, 2, 102),))


def test_subscription_rejects_requirement_for_unknown_timeframe():
    with pytest.raises(ValueError, match="requirement"):
        _subscription(1, 10, timeframes=(("NOT_REAL", 10),))


def test_subscription_fingerprint_is_order_independent_and_scope_sensitive():
    original = BotStreamSubscription(
        bot_id=1,
        category_user_id=101,
        account_id=10,
        strategy_type="indicator_based",
        requirements=(("BTC-USD", "ONE_MINUTE", 200), ("ETH-USD", "FIVE_MINUTE", 100)),
        open_position_product_ids=("ETH-USD", "BTC-USD"),
    )
    reordered = BotStreamSubscription(
        bot_id=1,
        category_user_id=101,
        account_id=10,
        strategy_type="indicator_based",
        requirements=tuple(reversed(original.requirements)),
        open_position_product_ids=tuple(reversed(original.open_position_product_ids)),
    )
    moved_account = BotStreamSubscription(
        bot_id=1,
        category_user_id=101,
        account_id=20,
        strategy_type="indicator_based",
        requirements=original.requirements,
        open_position_product_ids=original.open_position_product_ids,
    )

    assert subscription_fingerprint(original) == subscription_fingerprint(reordered)
    assert len(subscription_fingerprint(original)) == 64
    assert subscription_fingerprint(original) != subscription_fingerprint(moved_account)


def test_subscription_fingerprint_serializes_once_per_exact_account_scoped_object():
    with patch.object(subscriptions.json, "dumps", wraps=subscriptions.json.dumps) as dumps:
        first = _subscription(1, 10)
        first_fingerprint = subscription_fingerprint(first)
        for _ in range(100):
            assert subscription_fingerprint(first) == first_fingerprint

        second_account = _subscription(1, 20)
        assert subscription_fingerprint(second_account) != first_fingerprint

    assert dumps.call_count == 2


def test_subscription_fingerprint_changes_with_phase_applicable_route_requirements():
    retained = (("BTC-USD", "ONE_MINUTE", 200), ("BTC-USD", "FIVE_MINUTE", 200))
    entry = BotStreamSubscription(
        bot_id=1, category_user_id=101, account_id=10, strategy_type="indicator_based",
        requirements=retained, open_position_product_ids=(),
        evaluation_requirements=(("BTC-USD", "FIVE_MINUTE", 200),),
    )
    exit_route = BotStreamSubscription(
        bot_id=1, category_user_id=101, account_id=10, strategy_type="indicator_based",
        requirements=retained, open_position_product_ids=("BTC-USD",),
        evaluation_requirements=(("BTC-USD", "ONE_MINUTE", 200),),
    )
    subscription_only = BotStreamSubscription(
        bot_id=1, category_user_id=101, account_id=10, strategy_type="indicator_based",
        requirements=retained, open_position_product_ids=(),
        evaluation_requirements=(), evaluation_enabled=False,
    )

    assert subscription_fingerprint(entry) != subscription_fingerprint(exit_route)
    assert subscription_fingerprint(entry) != subscription_fingerprint(subscription_only)


def test_subscription_fingerprint_changes_when_new_entry_support_changes():
    unsupported = _subscription(1, 10)
    supported = BotStreamSubscription(
        bot_id=unsupported.bot_id,
        category_user_id=unsupported.category_user_id,
        account_id=unsupported.account_id,
        strategy_type=unsupported.strategy_type,
        requirements=unsupported.requirements,
        open_position_product_ids=unsupported.open_position_product_ids,
        new_entry_supported=True,
    )

    assert subscription_fingerprint(unsupported) != subscription_fingerprint(supported)


def test_subscription_rejects_non_boolean_new_entry_support():
    with pytest.raises(ValueError, match="new-entry support"):
        BotStreamSubscription(
            bot_id=1,
            category_user_id=101,
            account_id=10,
            strategy_type="indicator_based",
            requirements=(("BTC-USD", "ONE_MINUTE", 200),),
            open_position_product_ids=(),
            new_entry_supported="yes",
        )
