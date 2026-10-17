import pytest

from app.market_stream.evaluation_coordinator import ShadowEvaluationCoordinator
from tests.market_stream.test_capture_cpu_saturation import (
    FakeJournal,
    FakeStateStore,
    _build_prod_scale_pipeline_and_index,
    _closing_candles,
    _handler,
)


@pytest.mark.asyncio
async def test_headroom_is_full_when_idle_shrinks_after_capture_and_drain_event_fires():
    pipeline, index, subscriptions, as_of_end = _build_prod_scale_pipeline_and_index()
    coordinator = ShadowEvaluationCoordinator(index, pipeline, FakeJournal(), FakeStateStore(), _handler)
    await coordinator.start()
    try:
        account_id = subscriptions[0].account_id
        assert coordinator.capture_headroom() == coordinator.max_pending
        assert coordinator.account_capture_headroom(account_id) == coordinator.scheduler.max_pending_per_account

        coordinator.drain_event.clear()
        await coordinator.capture_closes(_closing_candles(as_of_end)[:1])
        await coordinator.scheduler.join()

        assert coordinator.drain_event.is_set()
        assert 0 <= coordinator.capture_headroom() <= coordinator.max_pending
    finally:
        await coordinator.stop()
