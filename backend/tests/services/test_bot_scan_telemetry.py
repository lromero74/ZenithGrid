import pytest
import json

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
    await update_bot_scan_telemetry(7, 41, configured_pairs=393, selected_pairs=36)
    await update_bot_scan_telemetry(7, 42, configured_pairs=10)

    assert (await get_bot_scan_telemetry(7, 41))["selected_pairs"] == 36
    assert (await get_bot_scan_telemetry(7, 42))["configured_pairs"] == 10
    assert "selected_pairs" not in (await get_bot_scan_telemetry(7, 42))
    assert redis.expiry == 86400


async def _async_value(value):
    return value


@pytest.mark.asyncio
async def test_get_telemetry_returns_deserialized_copy(monkeypatch):
    redis = FakeRedis()
    monkeypatch.setattr("app.services.bot_scan_telemetry.get_redis", lambda: _async_value(redis))
    await update_bot_scan_telemetry(8, 43, configured_pairs=5)

    result = await get_bot_scan_telemetry(8, 43)
    result["configured_pairs"] = 999

    assert (await get_bot_scan_telemetry(8, 43))["configured_pairs"] == 5


@pytest.mark.asyncio
async def test_same_bot_identity_cannot_bleed_between_accounts(monkeypatch):
    redis = FakeRedis()
    monkeypatch.setattr("app.services.bot_scan_telemetry.get_redis", lambda: _async_value(redis))

    await update_bot_scan_telemetry(11, 43, configured_pairs=5)
    await update_bot_scan_telemetry(12, 43, configured_pairs=99)

    assert (await get_bot_scan_telemetry(11, 43))["configured_pairs"] == 5
    assert (await get_bot_scan_telemetry(12, 43))["configured_pairs"] == 99
    assert all(":account:none:" not in key for key in redis.values)


@pytest.mark.asyncio
async def test_foreign_scope_payload_under_account_key_fails_closed(monkeypatch):
    redis = FakeRedis()
    monkeypatch.setattr("app.services.bot_scan_telemetry.get_redis", lambda: _async_value(redis))
    await update_bot_scan_telemetry(11, 43, configured_pairs=5)
    key = next(iter(redis.values))
    redis.values[key] = json.dumps({"account_id": 12, "bot_id": 43, "configured_pairs": 99})

    assert await get_bot_scan_telemetry(11, 43) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_account,bad_bot", [(True, 43), (11.0, 43), (11, True), (11, 43.0)])
async def test_bool_or_float_cached_identity_fails_closed(monkeypatch, bad_account, bad_bot):
    redis = FakeRedis()
    monkeypatch.setattr("app.services.bot_scan_telemetry.get_redis", lambda: _async_value(redis))
    await update_bot_scan_telemetry(11, 43, configured_pairs=5)
    key = next(iter(redis.values))
    redis.values[key] = json.dumps({"account_id": bad_account, "bot_id": bad_bot, "configured_pairs": 99})

    assert await get_bot_scan_telemetry(11, 43) is None


@pytest.mark.asyncio
async def test_unknown_cached_field_fails_closed(monkeypatch):
    redis = FakeRedis()
    monkeypatch.setattr("app.services.bot_scan_telemetry.get_redis", lambda: _async_value(redis))
    await update_bot_scan_telemetry(11, 43, configured_pairs=5)
    key = next(iter(redis.values))
    redis.values[key] = json.dumps({
        "account_id": 11,
        "bot_id": 43,
        "configured_pairs": 5,
        "foreign_secret": "must not escape",
    })

    assert await get_bot_scan_telemetry(11, 43) is None


@pytest.mark.asyncio
async def test_writer_rejects_unknown_or_invalid_fields(monkeypatch):
    redis = FakeRedis()
    monkeypatch.setattr("app.services.bot_scan_telemetry.get_redis", lambda: _async_value(redis))

    assert await update_bot_scan_telemetry(11, 43, foreign_secret="no") is None
    assert await update_bot_scan_telemetry(11, 43, configured_pairs=-1) is None
    assert redis.values == {}
