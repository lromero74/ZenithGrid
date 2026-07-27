import asyncio
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
import pytest_asyncio
from redis.asyncio import Redis
from redis.exceptions import ConnectionError

from app.market_stream.decision_comparison import StrategyAnalysisObservation
from app.market_stream.decision_comparison_store import (
    BoundedRestDecisionRecorder,
    DecisionComparisonCapacityError,
    ShadowCommittedDecisionObserver,
    ShadowDecisionComparisonStore,
    decision_comparison_keys,
)
from app.market_stream.shadow_state import ShadowRoute
from app.market_stream.shadow_state import ShadowEvaluationResult
from app.market_stream.subscriptions import BotStreamSubscription, StreamSubscriptionIndex


NOW = datetime(2026, 7, 14, 12, 0, tzinfo=timezone.utc)
FP = "a" * 64


def _observation(
    source,
    *,
    account_id=10,
    bot_id=1,
    category_user_id=100,
    product_id="BTC-USD",
    candle_start=60,
    input_fingerprint=FP,
    config_fingerprint=FP,
    prior_fingerprint=FP,
    position_fingerprint=FP,
    decision_fingerprint=FP,
):
    return StrategyAnalysisObservation(
        route=ShadowRoute(account_id, bot_id, category_user_id, product_id, "ONE_MINUTE"),
        candle_start=candle_start,
        source=source,
        input_fingerprint=input_fingerprint,
        config_fingerprint=config_fingerprint,
        prior_fingerprint=prior_fingerprint,
        position_fingerprint=position_fingerprint,
        decision_fingerprint=decision_fingerprint,
        strategy_signals=("base_order",),
        observed_at=NOW,
    )


@pytest_asyncio.fixture
async def comparison_redis():
    executable = shutil.which("redis-server")
    if executable is None:
        pytest.skip("redis-server is required for comparison store integration tests")
    socket_path = Path("/tmp") / f"zg-decision-comparison-{uuid4().hex}.sock"
    process = subprocess.Popen(
        [
            executable,
            "--port", "0",
            "--save", "",
            "--appendonly", "no",
            "--unixsocket", str(socket_path),
            "--unixsocketperm", "700",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    client = Redis(unix_socket_path=str(socket_path), decode_responses=True)
    try:
        for _ in range(100):
            if process.poll() is not None:
                error = process.stdout.read().decode() if process.stdout else ""
                if "Operation not permitted" in error:
                    pytest.skip("sandbox does not permit a local Redis listener")
                raise RuntimeError(f"test Redis server exited during startup: {error}")
            if socket_path.exists():
                try:
                    await client.ping()
                    break
                except ConnectionError:
                    pass
            await asyncio.sleep(0.01)
        else:
            raise RuntimeError("test Redis server did not start")
        yield client
    finally:
        await client.aclose()
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=5)
        if process.stdout is not None:
            process.stdout.close()
        socket_path.unlink(missing_ok=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("first_source", ["rest", "stream"])
async def test_store_pairs_in_either_order_and_is_idempotent_across_restart(comparison_redis, first_source):
    store = ShadowDecisionComparisonStore(comparison_redis)
    first = _observation(first_source)
    second = _observation("stream" if first_source == "rest" else "rest")

    assert await store.record_observation(first) is None
    result = await ShadowDecisionComparisonStore(comparison_redis).record_observation(second)

    assert result.classification == "decision_match"
    assert await store.record_observation(first) == result
    assert await store.load_result(first.route, first.candle_start) == result


@pytest.mark.asyncio
async def test_concurrent_duplicate_second_source_finalizes_once_with_one_metric(comparison_redis):
    store = ShadowDecisionComparisonStore(comparison_redis)
    await store.record_observation(_observation("rest"))
    stream = _observation("stream")

    results = await asyncio.gather(*(store.record_observation(stream) for _ in range(10)))

    assert all(result == results[0] for result in results)
    telemetry = await store.comparison_telemetry((10,))
    assert telemetry["decision_comparisons"] == 1
    assert telemetry["decision_matches"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "classification"),
    [
        ("input_fingerprint", "input_mismatch"),
        ("config_fingerprint", "config_mismatch"),
        ("prior_fingerprint", "prior_mismatch"),
        ("position_fingerprint", "position_mismatch"),
        ("decision_fingerprint", "decision_divergence"),
    ],
)
async def test_store_classifies_context_drift_separately_from_decision_divergence(
    comparison_redis, field, classification
):
    store = ShadowDecisionComparisonStore(comparison_redis)
    await store.record_observation(_observation("rest"))

    result = await store.record_observation(_observation("stream", **{field: "b" * 64}))

    assert result.classification == classification
    assert result.comparable is (classification in {"decision_match", "decision_divergence"})


@pytest.mark.asyncio
async def test_same_route_shape_never_pairs_across_same_user_or_different_user_accounts(comparison_redis):
    store = ShadowDecisionComparisonStore(comparison_redis)
    account_10 = _observation("rest", account_id=10, category_user_id=100)
    account_20 = _observation("rest", account_id=20, category_user_id=100)
    account_30 = _observation("rest", account_id=30, category_user_id=200)
    for item in (account_10, account_20, account_30):
        assert await store.record_observation(item) is None

    result = await store.record_observation(_observation("stream", account_id=20, category_user_id=100))

    assert result.route.account_id == 20
    assert await store.load_result(account_10.route, 60) is None
    assert await store.load_result(account_30.route, 60) is None


@pytest.mark.asyncio
async def test_comparison_telemetry_aggregates_only_explicit_account_scopes(comparison_redis):
    store = ShadowDecisionComparisonStore(comparison_redis)
    await store.record_observation(_observation("rest", account_id=10))
    await store.record_observation(_observation("stream", account_id=10))
    await store.record_observation(_observation("rest", account_id=20))
    await store.record_observation(_observation(
        "stream", account_id=20, decision_fingerprint="b" * 64,
    ))
    await store.record_observation(_observation("rest", account_id=10))

    assert await store.comparison_telemetry((10,)) == {
        "decision_comparisons": 1,
        "decision_matches": 1,
        "decision_divergences": 0,
        "input_mismatches": 0,
        "config_mismatches": 0,
        "prior_mismatches": 0,
        "position_mismatches": 0,
        "comparison_pending": 0,
        "comparison_results": 1,
        "comparison_capacity": 2_000,
    }
    combined = await store.comparison_telemetry((10, 20))
    assert combined["decision_comparisons"] == 2
    assert combined["decision_matches"] == 1
    assert combined["decision_divergences"] == 1
    assert combined["comparison_results"] == 2
    assert combined["comparison_capacity"] == 4_000

    with pytest.raises(ValueError, match="unique account"):
        await store.comparison_telemetry((10, 10))


@pytest.mark.asyncio
async def test_conflicting_same_source_or_corrupt_cross_scope_payload_fails_closed(comparison_redis):
    store = ShadowDecisionComparisonStore(comparison_redis)
    rest = _observation("rest")
    await store.record_observation(rest)
    with pytest.raises(ValueError, match="conflicts"):
        await store.record_observation(_observation("rest", decision_fingerprint="b" * 64))

    pending_key, _pending_expiry, _results_key, _results_expiry = decision_comparison_keys(10)
    await comparison_redis.hset(
        pending_key,
        f"{rest.comparison_field}:rest",
        rest.serialized_payload().replace('"account_id":10', '"account_id":20'),
    )
    with pytest.raises(ValueError, match="scope"):
        await store.record_observation(_observation("stream"))


@pytest.mark.asyncio
async def test_capacity_evicts_completed_result_but_never_unmatched_work(comparison_redis):
    store = ShadowDecisionComparisonStore(comparison_redis, max_records_per_account=1)
    first = _observation("rest", candle_start=60)
    await store.record_observation(first)
    await store.record_observation(_observation("stream", candle_start=60))

    next_rest = _observation("rest", candle_start=120)
    assert await store.record_observation(next_rest) is None
    assert await store.load_result(first.route, 60) is None
    with pytest.raises(DecisionComparisonCapacityError):
        await store.record_observation(_observation("rest", bot_id=2, candle_start=180))


@pytest.mark.asyncio
async def test_stream_closes_coalesce_until_delayed_rest_revisit(comparison_redis):
    subscription = BotStreamSubscription(
        bot_id=1,
        category_user_id=100,
        account_id=10,
        strategy_type="indicator_based",
        requirements=(("BTC-USD", "ONE_MINUTE", 10),),
        open_position_product_ids=(),
    )
    store = ShadowDecisionComparisonStore(comparison_redis)
    store.configure_route_capacities(StreamSubscriptionIndex((subscription,)))

    for candle_start in range(60, 601, 60):
        assert await store.record_observation(
            _observation("stream", candle_start=candle_start)
        ) is None

    before_rest = await store.comparison_telemetry((10,))
    result = await store.record_observation(_observation("rest", candle_start=600))

    assert before_rest["comparison_pending"] == 1
    assert result.classification == "decision_match"
    assert (await store.comparison_telemetry((10,)))["decision_comparisons"] == 1


@pytest.mark.asyncio
async def test_older_same_source_delivery_cannot_replace_newest_close(comparison_redis):
    subscription = BotStreamSubscription(
        bot_id=1,
        category_user_id=100,
        account_id=10,
        strategy_type="indicator_based",
        requirements=(("BTC-USD", "ONE_MINUTE", 10),),
        open_position_product_ids=(),
    )
    store = ShadowDecisionComparisonStore(comparison_redis)
    store.configure_route_capacities(StreamSubscriptionIndex((subscription,)))

    assert await store.record_observation(_observation("stream", candle_start=120)) is None
    assert await store.record_observation(_observation("stream", candle_start=60)) is None
    result = await store.record_observation(_observation("rest", candle_start=120))

    assert result.classification == "decision_match"
    telemetry = await store.comparison_telemetry((10,))
    assert telemetry["comparison_pending"] == 0
    assert telemetry["decision_comparisons"] == 1


@pytest.mark.asyncio
async def test_committed_observer_records_only_evaluated_results_with_complete_context():
    store = AsyncMock()
    observer = ShadowCommittedDecisionObserver(store)
    work = AsyncMock()
    work.shadow_route = ShadowRoute(10, 1, 100, "BTC-USD", "ONE_MINUTE")
    work.trigger_start = 60
    result = ShadowEvaluationResult(
        route=work.shadow_route,
        candle_start=60,
        status="evaluated",
        action="hold",
        reason="raw strategy signals: base_order",
        evaluated_at=NOW,
        strategy_signals=("base_order",),
        comparison_fingerprints={
            "input": FP, "config": FP, "prior": FP, "position": FP, "decision": FP,
        },
    )

    await observer(work, result)
    await observer(work, ShadowEvaluationResult(
        route=work.shadow_route, candle_start=60, status="suppressed", action="skip",
        reason="not comparable", evaluated_at=NOW,
    ))

    observation = store.record_observation.await_args.args[0]
    assert observation.route.account_id == 10
    assert observation.source == "stream"
    assert observation.strategy_signals == ("base_order",)
    assert store.record_observation.await_count == 1
    assert observer.recorded == 1
    assert observer.not_comparable == 1


@pytest.mark.asyncio
async def test_rest_recorder_is_nonblocking_bounded_and_contains_redis_failures():
    store = AsyncMock()
    release = asyncio.Event()

    async def blocked_write(_observation):
        await release.wait()
        raise RuntimeError("redis unavailable")

    store.record_observation.side_effect = blocked_write
    recorder = BoundedRestDecisionRecorder(
        store,
        worker_count=1,
        max_pending=1,
        max_pending_per_account=2,
        write_timeout_seconds=1,
    )
    await recorder.start()

    assert recorder.submit(_observation("rest", candle_start=60)) is True
    await asyncio.sleep(0)
    assert recorder.submit(_observation("rest", candle_start=120)) is True
    assert recorder.submit(_observation("rest", candle_start=180)) is False
    release.set()
    await recorder.join()
    await recorder.stop()

    assert recorder.overflowed == 1
    assert recorder.failed == 2
    assert store.record_observation.await_count == 2


@pytest.mark.asyncio
async def test_rest_recorder_rejects_new_admission_after_close():
    recorder = BoundedRestDecisionRecorder(AsyncMock(), worker_count=1, max_pending=1)
    await recorder.start()

    recorder.close_admission()

    assert recorder.submit(_observation("rest")) is False
    assert recorder.overflowed == 1
    recorder.record_not_comparable()
    assert recorder.not_comparable == 1
    await recorder.stop()


@pytest.mark.asyncio
async def test_rest_recorder_rejects_routes_outside_active_subscription_index():
    subscription = BotStreamSubscription(
        bot_id=1, category_user_id=100, account_id=10, strategy_type="indicator_based",
        requirements=(("BTC-USD", "ONE_MINUTE", 10),), open_position_product_ids=(),
    )
    store = ShadowDecisionComparisonStore(AsyncMock())
    store.configure_route_capacities(StreamSubscriptionIndex((subscription,)))
    recorder = BoundedRestDecisionRecorder(
        AsyncMock(),
        route_predicate=store.accepts_route,
        worker_count=1,
        max_pending=4,
    )
    await recorder.start()

    assert recorder.submit(_observation("rest")) is True
    assert recorder.submit(_observation("rest", account_id=20)) is False
    assert recorder.submit(_observation("rest", bot_id=2)) is False
    assert recorder.submit(_observation("rest", product_id="ETH-USD")) is False
    store.configure_route_capacities(StreamSubscriptionIndex(()))
    assert recorder.submit(_observation("rest")) is False
    await recorder.stop()

    assert recorder.rejected == 4


@pytest.mark.asyncio
async def test_rest_recorder_preserves_capacity_for_second_account():
    store = AsyncMock()
    release = asyncio.Event()

    async def blocked_write(_observation):
        await release.wait()

    store.record_observation.side_effect = blocked_write
    recorder = BoundedRestDecisionRecorder(
        store,
        route_predicate=MagicMock(return_value=True),
        worker_count=1,
        max_pending=3,
        max_pending_per_account=1,
    )
    await recorder.start()

    assert recorder.submit(_observation("rest", account_id=10)) is True
    await asyncio.sleep(0)
    assert recorder.submit(_observation("rest", account_id=10, candle_start=120)) is False
    assert recorder.submit(_observation("rest", account_id=20)) is True
    release.set()
    await recorder.join()
    await recorder.stop()

    assert recorder.accepted == 2
    assert recorder.overflowed == 1


def test_active_comparison_capacity_is_route_proportional_and_account_scoped():
    subscriptions = (
        BotStreamSubscription(
            bot_id=1, category_user_id=100, account_id=10, strategy_type="indicator_based",
            requirements=(("BTC-USD", "ONE_MINUTE", 10), ("ETH-USD", "ONE_MINUTE", 10)),
            open_position_product_ids=(),
        ),
        BotStreamSubscription(
            bot_id=2, category_user_id=100, account_id=20, strategy_type="indicator_based",
            requirements=(("SOL-USD", "ONE_MINUTE", 10),), open_position_product_ids=(),
        ),
    )
    store = ShadowDecisionComparisonStore(AsyncMock())
    assert store.comparison_capacity_for_account(999) == 2_000

    store.configure_route_capacities(StreamSubscriptionIndex(subscriptions))

    assert store.comparison_capacity_for_account(10) == 4
    assert store.comparison_capacity_for_account(20) == 2
    assert store.comparison_capacity_for_account(999) == 0
    assert sum(store._account_capacities.values()) == 6
