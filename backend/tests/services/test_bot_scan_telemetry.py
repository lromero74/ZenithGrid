import pytest

from app.services.bot_scan_telemetry import get_bot_scan_telemetry, update_bot_scan_telemetry


class FakeRedis:
    def __init__(self):
        self.values = {}

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, ex=None):
        self.values[key] = value
        self.expiry = ex


@pytest.mark.asyncio
async def test_telemetry_updates_are_isolated_per_bot(monkeypatch):
    redis = FakeRedis()
    monkeypatch.setattr("app.services.bot_scan_telemetry.get_redis", lambda: _async_value(redis))
    await update_bot_scan_telemetry(41, configured_pairs=393, selected_pairs=36)
    await update_bot_scan_telemetry(42, configured_pairs=10)

    assert (await get_bot_scan_telemetry(41))["selected_pairs"] == 36
    assert (await get_bot_scan_telemetry(42))["configured_pairs"] == 10
    assert "selected_pairs" not in (await get_bot_scan_telemetry(42))
    assert redis.expiry == 86400


async def _async_value(value):
    return value


@pytest.mark.asyncio
async def test_get_telemetry_returns_deserialized_copy(monkeypatch):
    redis = FakeRedis()
    monkeypatch.setattr("app.services.bot_scan_telemetry.get_redis", lambda: _async_value(redis))
    await update_bot_scan_telemetry(43, configured_pairs=5)

    result = await get_bot_scan_telemetry(43)
    result["configured_pairs"] = 999

    assert (await get_bot_scan_telemetry(43))["configured_pairs"] == 5
