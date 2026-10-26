"""Write-amplification guard for the candle-checkpoint history merge.

Prod incident: the merge Lua rewrote the FULL window (LRANGE + DEL + RPUSH x
window) on every close, per series, on two writers (~83k RPUSH/s, valkey
saturated, trader event loop starved). Per-save Redis list writes must stay
bounded in the number of CHANGED candles, not the window size.

Uses the shared ``real_market_stream_redis`` fixture (throwaway redis-server
on a unix socket -- never the default :6379).
"""

from decimal import Decimal

import pytest

from app.market_stream.checkpoint import CandleCheckpointStore
from app.market_stream.checkpoint_lua import _SAVE_HISTORY_LUA
from app.market_stream.models import ClosedCandle

ONE_MINUTE = 60
BASE_START = 1783857600  # aligned to every supported timeframe
WINDOW = 300
TTL = 3600

# Frozen oracle: the pre-fix merge script (full DEL + RPUSH rewrite). The new
# script must leave byte-identical state on every scenario below.
OLD_LUA = """
local capacity = tonumber(ARGV[1])
local ttl = tonumber(ARGV[2])
local incoming_latest = cjson.decode(ARGV[3])
local prior_raw = redis.call('GET', KEYS[1])
local prior = nil
if prior_raw then
    local ok, decoded = pcall(cjson.decode, prior_raw)
    if ok and type(decoded) == 'table' and type(decoded.s) == 'number' then prior = decoded end
end
local stale = prior and prior.s > incoming_latest.s
local by_start = {}
for _, raw in ipairs(redis.call('LRANGE', KEYS[2], 0, -1)) do
    local ok, candle = pcall(cjson.decode, raw)
    if ok and type(candle) == 'table' and type(candle.s) == 'number' then
        by_start[candle.s] = raw
    end
end
for i = 3, #ARGV do
    local candle = cjson.decode(ARGV[i])
    if not stale or not by_start[candle.s] then by_start[candle.s] = ARGV[i] end
end
if stale then by_start[prior.s] = prior_raw else by_start[incoming_latest.s] = ARGV[3] end
local starts = {}
for start, _ in pairs(by_start) do table.insert(starts, start) end
table.sort(starts)
redis.call('DEL', KEYS[2])
for i = math.max(1, #starts - capacity + 1), #starts do
    redis.call('RPUSH', KEYS[2], by_start[starts[i]])
end
redis.call('EXPIRE', KEYS[2], ttl)
if not stale then redis.call('SET', KEYS[1], ARGV[3], 'EX', ttl) end
return #starts
"""


def _candle(start: int, *, close: str = "100.5") -> ClosedCandle:
    return ClosedCandle(
        product_id="BTC-USD",
        timeframe="ONE_MINUTE",
        start=start,
        open=Decimal("100.1"),
        high=Decimal("101.2"),
        low=Decimal("99.9"),
        close=Decimal(close),
        volume=Decimal("1.25"),
        trade_count=12,
    )


def _window(n: int, *, close: str = "100.5") -> tuple[ClosedCandle, ...]:
    return tuple(_candle(BASE_START + i * ONE_MINUTE, close=close) for i in range(n))


async def _cmd_calls(client, *names: str) -> dict[str, int]:
    stats = await client.info("commandstats")
    return {name: stats.get(f"cmdstat_{name}", {}).get("calls", 0) for name in names}


@pytest.mark.asyncio
async def test_steady_close_writes_only_the_new_candle(real_market_stream_redis):
    client = real_market_stream_redis
    store = CandleCheckpointStore(client, ttl_seconds=TTL)
    series = ("BTC-USD", "ONE_MINUTE")
    store.set_history_capacities({series: WINDOW})
    seed = _window(WINDOW)
    await store.save_checkpoints([seed[-1]], histories={series: seed})

    before = await _cmd_calls(client, "rpush", "del", "lset", "ltrim")
    grown = seed[1:] + (_candle(BASE_START + WINDOW * ONE_MINUTE),)
    await store.save_checkpoints([grown[-1]], histories={series: grown})
    delta = {k: (await _cmd_calls(client, k))[k] - before[k] for k in before}

    assert delta["del"] == 0
    assert delta["rpush"] == 1
    assert delta["lset"] == 0
    assert await store.load_history(*series, capacity=WINDOW) == grown
    assert await store.load_checkpoint(*series) == grown[-1]


@pytest.mark.asyncio
async def test_identical_resend_rewrites_tail_slot_only(real_market_stream_redis):
    """Same-start always amends (shape 4): one idempotent LSET over the
    tail slot, never a blind resend NO-OP — a NO-OP could skip a same-start
    correction the retained window already adopted while the store lags."""
    client = real_market_stream_redis
    store = CandleCheckpointStore(client, ttl_seconds=TTL)
    series = ("BTC-USD", "ONE_MINUTE")
    store.set_history_capacities({series: WINDOW})
    seed = _window(WINDOW)
    await store.save_checkpoints([seed[-1]], histories={series: seed})

    before = await _cmd_calls(client, "rpush", "del", "lset", "ltrim")
    await store.save_checkpoints([seed[-1]], histories={series: seed})
    delta = {k: (await _cmd_calls(client, k))[k] - before[k] for k in before}

    assert delta == {"rpush": 0, "del": 0, "lset": 1, "ltrim": 0}
    assert await store.load_history(*series, capacity=WINDOW) == seed


@pytest.mark.asyncio
async def test_same_start_correction_overwrites_without_rewrite(real_market_stream_redis):
    client = real_market_stream_redis
    store = CandleCheckpointStore(client, ttl_seconds=TTL)
    series = ("BTC-USD", "ONE_MINUTE")
    store.set_history_capacities({series: WINDOW})
    seed = _window(WINDOW)
    await store.save_checkpoints([seed[-1]], histories={series: seed})

    before = await _cmd_calls(client, "rpush", "del", "lset", "ltrim")
    fixed = seed[:-1] + (_candle(seed[-1].start, close="100.9"),)
    await store.save_checkpoints([fixed[-1]], histories={series: fixed})
    delta = {k: (await _cmd_calls(client, k))[k] - before[k] for k in before}

    assert delta["del"] == 0
    assert delta["rpush"] == 0
    assert delta["lset"] == 1
    assert await store.load_history(*series, capacity=WINDOW) == fixed
    assert await store.load_checkpoint(*series) == fixed[-1]


async def _run_script(client, script, ckpt, hist, capacity, latest, history):
    from app.market_stream.checkpoint import _encode_candle

    args = [_encode_candle(latest), *(_encode_candle(c) for c in history)]
    return await client.eval(script, 2, ckpt, hist, capacity, TTL, *args)


async def _state(client, ckpt, hist):
    return (
        await client.get(ckpt),
        await client.lrange(hist, 0, -1),
        await client.ttl(ckpt),
        await client.ttl(hist),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario",
    [
        "append", "same-start", "stale", "backfill", "trim", "corrupt", "unordered", "duplicate",
        "latest-overrides-history",
    ],
)
async def test_new_lua_matches_old_lua(real_market_stream_redis, scenario):
    """Result-equivalence with the pre-fix script on every merge shape."""
    from app.market_stream.checkpoint import _encode_candle

    client = real_market_stream_redis
    cap = 5
    base = [_candle(BASE_START + i * ONE_MINUTE) for i in range(5)]
    latest, history, setup_list, setup_ckpt = base[-1], list(base), list(base), None
    if scenario == "same-start":
        latest = _candle(base[-1].start, close="100.9")
        history = [*base[:-1], latest]
    elif scenario == "stale":
        setup_ckpt = _encode_candle(base[-1])
        latest = _candle(BASE_START - ONE_MINUTE)
        history = [latest]
    elif scenario == "backfill":
        latest = _candle(BASE_START + 5 * ONE_MINUTE)
        # An older start the stored window never had (hole fill) plus the newest.
        history = [_candle(BASE_START - 2 * ONE_MINUTE), latest]
    elif scenario == "trim":
        latest = _candle(BASE_START + 6 * ONE_MINUTE)
        history = [_candle(BASE_START + i * ONE_MINUTE) for i in range(1, 7)]
    elif scenario == "corrupt":
        setup_list = [*[_encode_candle(c) for c in base], "not json"]
    elif scenario == "unordered":
        latest = base[-1]
        history = [base[2], base[1], base[-1]]
    elif scenario == "duplicate":
        latest = base[-1]
        history = [base[1], _candle(base[1].start, close="101.0"), base[-1]]
    elif scenario == "latest-overrides-history":
        setup_list = []
        latest = _candle(base[-1].start, close="101.0")
        history = list(base)

    results = []
    for tag, script in (("old", OLD_LUA), ("new", _SAVE_HISTORY_LUA)):
        ckpt, hist = f"ckpt:{tag}", f"hist:{tag}"
        if setup_ckpt is not None:
            await client.set(ckpt, setup_ckpt)
        if scenario == "corrupt":
            for raw in setup_list:
                await client.rpush(hist, raw)
        else:
            for c in setup_list:
                await client.rpush(hist, _encode_candle(c))
        ret = await _run_script(client, script, ckpt, hist, cap, latest, history)
        results.append((ret, await _state(client, ckpt, hist)))
    assert results[1] == results[0]
