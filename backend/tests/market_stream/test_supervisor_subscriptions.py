"""Unit tests for StreamSubscriptionListenerMixin (money path).

Stub supervisor, fake pubsub, real ProductSubscriptionPlan. No network.
"""

import asyncio

import pytest

from app.market_stream.connection import ProductSubscriptionPlan
from app.market_stream.invalidation import (
    STREAM_SUBSCRIPTION_INVALIDATION_CHANNEL as INVALIDATION,
)
from app.market_stream.recovery_exercise import (
    STREAM_RECOVERY_EXERCISE_CHANNEL as RECOVERY,
)
from app.market_stream.supervisor_subscriptions import (
    StreamSubscriptionListenerMixin,
)


class _PubSub:
    def __init__(self, messages):
        self.messages = list(messages)
        self.subscribed = None
        self.closed = False

    async def subscribe(self, *channels):
        self.subscribed = channels

    async def get_message(self, timeout):
        if self.messages:
            item = self.messages.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        return None

    async def aclose(self):
        self.closed = True


class _Redis:
    def __init__(self, pubsub):
        self._pubsub = pubsub

    def pubsub(self):
        return self._pubsub


class _Supervisor(StreamSubscriptionListenerMixin):
    def __init__(self, pubsub=None, plan=None, pinned=None):
        self.redis = _Redis(pubsub or _PubSub([]))
        self._subscription_invalidated = asyncio.Event()
        self._product_plan = plan or ProductSubscriptionPlan((), ())
        self._pinned_product_transports = pinned or {}
        self.transport_reconfigs = 0
        self.recovery_messages = []
        self.sleeps = []

    def _configure_product_transports(self):
        self.transport_reconfigs += 1

    async def _handle_recovery_exercise_message(self, data):
        self.recovery_messages.append(data)

    async def sleep(self, seconds):
        self.sleeps.append(seconds)
        await asyncio.sleep(0)  # yield so cancellation can land


def run(coro):
    return asyncio.run(coro)


# --- reconciliation request ----------------------------------------------

def test_request_sets_the_invalidation_event():
    sup = _Supervisor()
    sup.request_subscription_reconciliation()
    assert sup._subscription_invalidated.is_set()


# --- product plan extension ---------------------------------------------

def test_known_products_leave_the_plan_untouched():
    plan = ProductSubscriptionPlan(("BTC-USD",), (("BTC-USD", "BTC-USD"),))
    sup = _Supervisor(plan=plan)
    sup._ensure_product_plan(["BTC-USD"])
    assert sup._product_plan is plan
    assert sup.transport_reconfigs == 0


def test_missing_product_is_added_with_its_own_transport_by_default():
    sup = _Supervisor()
    sup._ensure_product_plan(["ETH-USD"])
    assert sup._product_plan.logical_products == ("ETH-USD",)
    assert sup._product_plan.logical_to_transport == (("ETH-USD", "ETH-USD"),)
    assert sup.transport_reconfigs == 1


def test_missing_product_uses_its_pinned_transport():
    sup = _Supervisor(pinned={"ETH-USD": "ETH-USDT"})
    sup._ensure_product_plan(["ETH-USD"])
    assert sup._product_plan.logical_to_transport == (("ETH-USD", "ETH-USDT"),)


def test_additions_are_sorted_and_keep_existing_mappings():
    existing = ProductSubscriptionPlan(("SOL-USD",), (("SOL-USD", "SOL-USD"),))
    sup = _Supervisor(plan=existing)
    sup._ensure_product_plan(["ETH-USD", "BTC-USD"])
    assert sup._product_plan.logical_products == (
        "BTC-USD", "ETH-USD", "SOL-USD",
    )


def test_partially_known_request_adds_only_the_new_products():
    plan = ProductSubscriptionPlan(("BTC-USD",), (("BTC-USD", "BTC-USD"),))
    sup = _Supervisor(plan=plan)
    sup._ensure_product_plan(["BTC-USD", "ETH-USD"])
    assert sup._product_plan.logical_products == ("BTC-USD", "ETH-USD")


# --- listener loop -------------------------------------------------------

def test_invalidation_message_requests_reconciliation():
    pubsub = _PubSub([{"type": "message",
                       "channel": INVALIDATION}])
    sup = _Supervisor(pubsub=pubsub)

    async def go():
        task = asyncio.create_task(
            sup._listen_for_subscription_invalidations())
        await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    run(go())
    assert sup._subscription_invalidated.is_set()
    assert pubsub.subscribed == (
        INVALIDATION,
        RECOVERY,
    )
    assert pubsub.closed is True


def test_recovery_exercise_message_is_handed_to_its_handler():
    pubsub = _PubSub([{"type": "message",
                       "channel": RECOVERY,
                       "data": "payload"}])
    sup = _Supervisor(pubsub=pubsub)

    async def go():
        task = asyncio.create_task(
            sup._listen_for_subscription_invalidations())
        await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    run(go())
    assert sup.recovery_messages == ["payload"]
    assert not sup._subscription_invalidated.is_set()


def test_bytes_channel_names_are_decoded():
    pubsub = _PubSub([{"type": "message",
                       "channel": INVALIDATION.encode()}])
    sup = _Supervisor(pubsub=pubsub)

    async def go():
        task = asyncio.create_task(
            sup._listen_for_subscription_invalidations())
        await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    run(go())
    assert sup._subscription_invalidated.is_set()


def test_non_message_types_and_other_channels_are_ignored():
    pubsub = _PubSub([
        {"type": "subscribe", "channel": INVALIDATION},
        {"type": "message", "channel": "unrelated"},
    ])
    sup = _Supervisor(pubsub=pubsub)

    async def go():
        task = asyncio.create_task(
            sup._listen_for_subscription_invalidations())
        await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    run(go())
    assert not sup._subscription_invalidated.is_set()
    assert sup.recovery_messages == []


def test_non_dict_poll_result_backs_off_briefly():
    pubsub = _PubSub(["not-a-dict"])
    sup = _Supervisor(pubsub=pubsub)

    async def go():
        task = asyncio.create_task(
            sup._listen_for_subscription_invalidations())
        await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    run(go())
    assert 0.1 in sup.sleeps


def test_listener_restarts_after_a_failure_and_stops_on_cancel():
    calls = []

    class _Flaky(_Supervisor):
        async def _listen_for_subscription_invalidations(self):
            calls.append("run")
            if len(calls) == 1:
                raise RuntimeError("boom")
            raise asyncio.CancelledError()

    sup = _Flaky()
    with pytest.raises(asyncio.CancelledError):
        run(sup._run_subscription_invalidation_listener())
    assert calls == ["run", "run"]
    assert sup.sleeps == [1]
