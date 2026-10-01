#!/usr/bin/env python3
"""Golden fixture for the stream candle pipeline live path
(market_stream/pipeline.StreamCandlePipeline): trade ingestion, source close
watermarks, provisional previews, late-trade repair marks, quarantine, alias
transports, and the rollup cascade. Python is authoritative.

Each case simulates a multi-hour session: trades with realistic and late
latencies, quiet stretches, two sources on one shard, disconnects,
heartbeat sweeps and a mid-run requirement change.

    backend/venv/bin/python3 parity/stream/gen_pipeline_golden.py
Writes parity/stream/pipeline_golden.json.gz
"""

import asyncio
import gzip
import json
import random
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "backend"))

from app.market_stream.checkpoint import _encode_candle  # noqa: E402
from app.market_stream.models import TradeEvent  # noqa: E402
from app.market_stream.pipeline import StreamCandlePipeline  # noqa: E402

LATENESS = 1.5
SETTLE = 3.5
TIMEFRAMES = ["ONE_MINUTE", "THREE_MINUTE", "FIVE_MINUTE", "TEN_MINUTE", "FIFTEEN_MINUTE", "THIRTY_MINUTE",
              "ONE_HOUR", "TWO_HOUR", "FOUR_HOUR"]
T0 = datetime(2026, 9, 26, 7, 58, 0, tzinfo=timezone.utc)  # just before a 4h boundary (08:00)


class NullCheckpoints:
    """Checkpoint persistence is golden-pinned separately; restore reads the
    prepared per-series (checkpoint, history) data."""

    def __init__(self):
        self.loaded = {}

    async def save_checkpoints(self, *_args, **_kwargs):
        return None

    async def load_checkpoint(self, product_id, timeframe):
        return self.loaded.get((product_id, timeframe), (None, ()))[0]

    async def load_history(self, product_id, timeframe, *, capacity):
        return self.loaded.get((product_id, timeframe), (None, ()))[1]


def restore_data(rng, pipeline, products, until: datetime):
    """Plausible persisted state per restore key: histories with holes and
    checkpoints that match, trail, or lead the history tail."""
    from app.market_stream.models import ClosedCandle
    from app.utils.candle_utils import TIMEFRAME_MAP

    loaded = {}
    for p in products:
        for tf in sorted(pipeline._required_timeframes.get(p, {"ONE_MINUTE"})):
            if rng.random() < 0.15:
                continue  # nothing persisted for this series
            interval = TIMEFRAME_MAP[tf]
            # A skewed writer can leave a close at/after startup (offset 0 or -1).
            offset = rng.choice([1, 1, 2, 5, 0, -1]) if tf == "ONE_MINUTE" else rng.choice([1, 1, 2, 5])
            last = (int(until.timestamp()) // interval - offset) * interval
            starts = [last - interval * k for k in range(rng.randint(1, 40)) if rng.random() > 0.08][::-1]
            price = Decimal("100.00")
            history = []
            for start in starts:
                price += Decimal(rng.randint(-50, 50)) / 100
                high, low = price + Decimal("0.50"), price - Decimal("0.25")
                history.append(ClosedCandle(product_id=p, timeframe=tf, start=start, open=price, high=high,
                                            low=low, close=price, volume=Decimal("3.5"),
                                            trade_count=rng.randint(1, 9)))
            roll = rng.random()
            if roll < 0.15 or not history:
                checkpoint = None
            elif roll < 0.7:
                checkpoint = history[-1]
            elif roll < 0.85:
                checkpoint = history[max(0, len(history) - 3)]  # trails the history tail
            else:  # same start as the tail, different content
                checkpoint = ClosedCandle(**{**history[-1].__dict__, "close": history[-1].low,
                                             "trade_count": history[-1].trade_count + 1})
            loaded[(p, tf)] = (checkpoint, tuple(history))
    return loaded


def iso(dt: datetime) -> str:
    return dt.isoformat()


def trade_json(t: TradeEvent) -> dict:
    return {"product_id": t.product_id, "trade_id": t.trade_id, "price": str(t.price), "size": str(t.size),
            "side": t.side, "event_time": iso(t.event_time), "sequence_num": t.sequence_num, "snapshot": t.snapshot}


def enc(c) -> dict:
    return {"product_id": c.product_id, "timeframe": c.timeframe, "encoded": _encode_candle(c)}


def random_requirements(rng, products):
    req = {}
    for p in products:
        for tf in rng.sample(TIMEFRAMES, rng.randint(1, 4)):
            req[(p, tf)] = rng.randint(1, 30)
    return req


def state(pipeline) -> list:
    out = []
    for (p, tf) in sorted(pipeline._requirements):
        store = pipeline.store
        out.append({
            "series": [p, tf],
            "history": [_encode_candle(c) for c in store.get_history(p, tf)],
            "health": store.get_health(p, tf).value,
            "gaps": sorted(store.get_gap_bucket_starts(p, tf) or []),
            "restart_gaps": sorted(pipeline._restart_gap_buckets.get((p, tf), ())),
            "reconnect_inherited": sorted(pipeline._reconnect_inherited_gap_buckets.get((p, tf), ())),
            "reconnect_live": sorted(pipeline._reconnect_live_gap_buckets.get((p, tf), ())),
        })
    out.append({"quarantined": sorted(list(b) for b in pipeline._quarantined_buckets),
                "restart_quarantined": sorted(list(b) for b in pipeline._restart_quarantined_buckets),
                "reconnect_quarantined": sorted(list(b) for b in pipeline._reconnect_quarantined_buckets)})
    return out


def rest_candle(rng, p, tf, start, prior):
    """A plausible REST candle; sometimes a verified-empty (synthetic) bucket."""
    from app.market_stream.models import ClosedCandle
    if prior is not None and rng.random() < 0.2:
        return ClosedCandle(product_id=p, timeframe=tf, start=start, open=prior, high=prior, low=prior, close=prior,
                            volume=Decimal(0), trade_count=0, _synthetic=True)
    base = prior if prior is not None else Decimal("100.00")
    open_ = max(Decimal("0.01"), base + Decimal(rng.randint(-20, 20)) / 100)
    close = max(Decimal("0.01"), open_ + Decimal(rng.randint(-20, 20)) / 100)
    return ClosedCandle(product_id=p, timeframe=tf, start=start, open=open_, high=max(open_, close) + Decimal("0.05"),
                        low=max(Decimal("0.005"), min(open_, close) - Decimal("0.05")), close=close,
                        volume=Decimal(rng.randint(0, 500)) / 10, trade_count=rng.randint(1, 20))


def repair_queries(pipeline, now) -> dict:
    pending = pipeline.get_repair_requirements(now=now)

    def pairs(d):
        return sorted([p, t, v] for (p, t), v in d.items())
    return {
        "now": iso(now),
        "pending": pairs(pending),
        "pending_no_now": pairs(pipeline.get_repair_requirements()),
        "gaps": pairs(pipeline.get_gap_requirements()),
        "restart_gaps": pairs(pipeline.get_gap_requirements(restart_only=True)),
        "warming": pairs(pipeline.get_warming_requirements()),
        "fences": sorted([p, t, v] for (p, t), v in pipeline.get_repair_fences(pending).items()),
        "anchors": pairs(pipeline.get_repair_gap_anchors(pending)),
        "windows": sorted([p, t, a, b] for (p, t), (a, b) in pipeline.get_repair_gap_windows(pending, now=now).items()),
        "priors": sorted([p, t, _encode_candle(c)]
                         for (p, t), c in pipeline.get_restart_repair_prior_candles(pending).items()),
    }


async def repair_ops(rng, pipeline, op, now, logical, stale_fences=None):
    """Backfill repairs and canonical finalization, as the supervisor drives them.

    `stale_fences` are fences from an earlier cycle: live closes landed past
    them while that REST fetch was in flight (the v3.57.1 race)."""
    from app.market_stream.models import ClosedCandle
    from app.utils.candle_utils import TIMEFRAME_MAP
    queries = repair_queries(pipeline, now)
    op({"op": "queries", **queries})
    pending = pipeline.get_repair_requirements(now=now)
    if pending and rng.random() < 0.6:
        fences = pipeline.get_repair_fences(pending)
        if stale_fences and rng.random() < 0.5:
            fences = {k: stale_fences.get(k, v) for k, v in fences.items()}
        windows = pipeline.get_repair_gap_windows(pending, now=now)
        completed, empties = {}, {}
        for key, lookback in sorted(pending.items()):
            if rng.random() < 0.25:
                continue
            p, tf = key
            interval = TIMEFRAME_MAP[tf]
            end = (int(now.timestamp()) // interval - rng.choice([1, 2])) * interval
            count = min(lookback + rng.randint(0, 3), 60)
            stored = {c.start: c for c in pipeline.store.get_history(p, tf)}
            prior, candles = None, []
            for k in range(count):
                start = end - (count - 1 - k) * interval
                if start < 0 or rng.random() < 0.05:
                    continue
                same = stored.get(start)
                if same is not None and not same._synthetic and rng.random() < 0.3:
                    # REST agrees on price but not volume.
                    c = ClosedCandle(**{**same.__dict__, "volume": same.volume + 1})
                else:
                    c = rest_candle(rng, p, tf, start, prior)
                prior = c.close
                candles.append(c)
            if candles:
                completed[key] = tuple(candles)
                if rng.random() < 0.5:
                    empties[key] = frozenset(c.start for c in candles if c._synthetic)
        # Fences are the supervisor's (the stored tail at fetch time); coverage
        # windows are sometimes absent (a fetch that did not prove its range).
        fence_arg = fences
        window_arg = {k: v for k, v in windows.items() if rng.random() < 0.8}
        degraded = await pipeline.apply_backfill(completed, recorded_at=now, repair_fences=fence_arg,
                                                 repair_windows=window_arg, authoritative_empty_starts=empties)
        op({"op": "backfill", "recorded_at": iso(now),
            "completed": [[p, t, [enc(c) for c in cs]] for (p, t), cs in sorted(completed.items())],
            "fences": sorted([p, t, v] for (p, t), v in fence_arg.items()),
            "windows": sorted([p, t, a, b] for (p, t), (a, b) in window_arg.items()),
            "empties": sorted([p, t, sorted(v)] for (p, t), v in empties.items()),
            "result": sorted([p, t, v] for (p, t), v in degraded.items())})
    # Canonical finalization of recently closed one-minute buckets.
    completed = {}
    horizon = (int(now.timestamp()) // 60 - 2) * 60
    for p in logical:
        if (p, "ONE_MINUTE") not in pipeline._requirements or rng.random() < 0.3:
            continue
        history = {c.start: c for c in pipeline.store.get_history(p, "ONE_MINUTE")}
        span = rng.randint(1, 20)
        prior = pipeline.store.last_before(p, "ONE_MINUTE", horizon - (span - 1) * 60)
        prior_close = prior.close if prior is not None else None
        candles = []
        for k in range(span):
            start = horizon - (span - 1 - k) * 60
            stored = history.get(start)
            roll = rng.random()
            if stored is not None and roll < 0.6:
                c = stored  # REST agrees with the provisional close
            elif prior_close is not None and (stored is None and roll < 0.8):
                c = rest_candle(rng, p, "ONE_MINUTE", start, prior_close)
            else:
                c = rest_candle(rng, p, "ONE_MINUTE", start, None if roll < 0.9 else prior_close)
            prior_close = c.close
            candles.append(c)
        completed[(p, "ONE_MINUTE")] = tuple(candles)
    if completed:
        published = await pipeline.apply_canonical_backfill(completed, recorded_at=now)
        op({"op": "canonical", "recorded_at": iso(now),
            "completed": [[p, t, [enc(c) for c in cs]] for (p, t), cs in sorted(completed.items())],
            "published": [enc(c) for c in published]})
    op({"op": "state", "state": state(pipeline)})
    return pipeline.get_repair_fences(pipeline.get_repair_requirements(now=now))


async def run_case(rng, alias: bool, duration_s: int, noisy: bool, sparse: bool = False, restore: bool = False,
                   repairs: bool = False):
    checkpoints = NullCheckpoints()
    pipeline = StreamCandlePipeline(redis=None, allowed_lateness_seconds=LATENESS, close_settle_delay_seconds=SETTLE,
                                    checkpoint_store=checkpoints)
    transports = ["ETH-USD", "BTC-USD", "SOL-USD"][: rng.randint(1, 3)]
    # Half the alias cases add ETH-USDC mid-run, so it is seeded from ETH-USD's history.
    late_alias = alias and "ETH-USD" in transports and rng.random() < 0.5
    logical = list(transports) + (["ETH-USDC"] if alias and "ETH-USD" in transports and not late_alias else [])
    heartbeat_rate = 0.02 if sparse else rng.choice([0.3, 0.02])  # rare heartbeats: rollups come due between sweeps
    ops = []

    def op(record):
        ops.append(record)
        return record

    req = random_requirements(rng, logical)
    if sparse:
        req.update({(p, "FIVE_MINUTE"): 5 for p in logical})
    op({"op": "configure", "requirements": [[p, t, n] for (p, t), n in req.items()],
        "result": sorted([p, t, n] for (p, t), n in pipeline.configure_requirements(req).items())})
    if "ETH-USDC" in logical:
        mapping = {"ETH-USDC": "ETH-USD", **{t: t for t in transports}}
        pipeline.configure_product_transports(mapping)
        op({"op": "transports", "mapping": sorted([k, v] for k, v in mapping.items())})
    if restore:
        checkpoints.loaded = restore_data(rng, pipeline, logical, T0)
        restored = await pipeline.restore(logical, started_at=T0)
        op({"op": "restore", "products": list(logical), "started_at": iso(T0), "result": restored,
            "loaded": [[p, tf, enc(c) if c else None, [enc(h) for h in hist]]
                       for (p, tf), (c, hist) in sorted(checkpoints.loaded.items())]})
    stale_fences = None
    if repairs and restore:  # repair before any close source is known (no watermark yet)
        stale_fences = await repair_ops(rng, pipeline, op, T0, logical)
    for key in ((0, 0), (0, 1)):
        await pipeline.set_close_source_active(key, active=True)
        op({"op": "source", "key": list(key), "active": True})

    if noisy and rng.random() < 0.7:  # a process restart: trades before now are not trusted into candles
        await pipeline.begin_observation(logical, observed_at=T0, restart=True)
        op({"op": "observe", "products": list(logical), "observed_at": iso(T0), "restart": True, "planned": False})
    active = {(0, 0): True, (0, 1): True}
    prices = {p: Decimal(rng.choice(["100.00", "2500.50", "0.1234"])) for p in transports}
    next_id = {p: rng.randint(1, 10_000) for p in transports}
    quiet_until = {p: T0 for p in transports}
    # Sparse products leave empty minutes.
    activity = {p: 0.03 if sparse else rng.choice([1.0, 0.5, 0.08, 0.03]) for p in transports}
    now = T0
    end = T0 + timedelta(seconds=duration_s)
    reconfigured = False
    while now < end:
        now += timedelta(seconds=rng.choice([0.3, 0.7, 1.1, 2.5, 4.0, 9.0, 17.0]))
        roll = rng.random()
        if noisy and roll < 0.002:  # disconnect a source: quarantine its open buckets
            key = rng.choice([k for k, a in active.items() if a] or [(0, 0)])
            if active[key]:
                active[key] = False
                await pipeline.set_close_source_active(key, active=False)
                op({"op": "source", "key": list(key), "active": False})
                reconnect = rng.random() < 0.5
                dropped = await pipeline.quarantine_products(logical, observed_at=now, reconnect_recovery=reconnect)
                op({"op": "quarantine", "products": list(logical), "observed_at": iso(now), "reconnect": reconnect,
                    "dropped": dropped})
            continue
        if noisy and roll < 0.012:  # planned restart extends restart quarantine; exact-bucket quarantine
            if rng.random() < 0.5:
                await pipeline.begin_observation(logical, observed_at=now, planned_restart=True)
                op({"op": "observe", "products": list(logical), "observed_at": iso(now), "restart": False,
                    "planned": True})
            else:
                bucket = int(now.timestamp() // 60) * 60
                buckets = [(p, bucket - 60 * rng.choice([0, 0, 1, 2])) for p in rng.sample(logical, 1)]
                restart = rng.random() < 0.5
                dropped = await pipeline.quarantine_buckets(buckets, restart=restart)
                op({"op": "quarantine_buckets", "buckets": [list(b) for b in buckets], "restart": restart,
                    "dropped": dropped})
            continue
        if roll < 0.02:
            for key, a in active.items():
                if not a:
                    active[key] = True
                    await pipeline.set_close_source_active(key, active=True)
                    op({"op": "source", "key": list(key), "active": True})
            continue
        if not reconfigured and now > T0 + timedelta(seconds=duration_s * 0.6) and (late_alias or rng.random() < 0.5):
            reconfigured = True
            if late_alias:
                logical.append("ETH-USDC")
            req = random_requirements(rng, logical)
            if late_alias:
                req[("ETH-USDC", "ONE_MINUTE")] = 30
            op({"op": "configure", "requirements": [[p, t, n] for (p, t), n in req.items()],
                "result": sorted([p, t, n] for (p, t), n in pipeline.configure_requirements(req).items())})
            if late_alias:
                mapping = {"ETH-USDC": "ETH-USD", **{t: t for t in transports}}
                pipeline.configure_product_transports(mapping)
                op({"op": "transports", "mapping": sorted([k, v] for k, v in mapping.items())})
            continue
        live = [k for k, a in active.items() if a]
        if not live:
            continue
        source = rng.choice(live)
        trades = []
        for p in transports:
            if now < quiet_until[p]:
                continue
            if rng.random() < 0.002:
                quiet_until[p] = now + timedelta(seconds=rng.choice([90, 300, 900, 2400]))
                continue
            if rng.random() > activity[p]:
                continue
            for _ in range(rng.choice([0, 0, 1, 1, 2, 3])):
                late = noisy and rng.random() < 0.004
                latency = rng.uniform(2, 120) if late else rng.uniform(0, 0.8)
                prices[p] = max(Decimal("0.0001"), prices[p] + Decimal(rng.randint(-5, 5)) / 100)
                event_time = now - timedelta(seconds=latency)
                event_time = event_time.replace(microsecond=event_time.microsecond // 1000 * 1000)
                next_id[p] += 1 if rng.random() > 0.05 else 0  # occasional duplicate delivery
                trade = TradeEvent(product_id=p, trade_id=str(next_id[p]), price=prices[p],
                                   size=Decimal(rng.choice(["0.1", "1", "0.00500", "12.5"])),
                                   side=rng.choice(["BUY", "SELL"]), event_time=event_time, sequence_num=None,
                                   snapshot=rng.random() < 0.01)
                trades.append(trade)
                if p == "ETH-USD" and "ETH-USDC" in logical:
                    trades.append(TradeEvent(**{**trade.__dict__, "product_id": "ETH-USDC"}))
        published_at = now - timedelta(seconds=rng.uniform(0, 0.3))
        if trades:
            published_at = max(published_at, max(t.event_time for t in trades))
        sweep = rng.random() < heartbeat_rate
        record = op({"op": "trades", "trades": [trade_json(t) for t in trades], "received_at": iso(now),
                     "published_at": iso(published_at), "source": list(source), "products": list(logical),
                     "sweep": sweep})
        published = await pipeline.process_trades(
            trades, received_at=now, source_published_at=published_at, source_key=source, product_ids=logical,
            sweep_rollups=sweep,
        )
        record["published"] = [enc(c) for c in published]
        record["provisional"] = [enc(c) for c in await pipeline.drain_provisional_closes()]
        record["invalidations"] = [list(i) for i in await pipeline.drain_parity_invalidations()]
        if rng.random() < 0.01:
            op({"op": "state", "state": state(pipeline)})
        if repairs and rng.random() < 0.02:
            stale_fences = await repair_ops(rng, pipeline, op, now, logical, stale_fences)
    op({"op": "state", "state": state(pipeline)})
    if pipeline._checkpoint_flush_task is not None:
        await pipeline._checkpoint_flush_task
    return {"lateness": LATENESS, "settle": SETTLE, "noisy": noisy, "ops": ops}


class Recorder:
    """Drives a pipeline through a crafted scenario, recording ops in the
    same schema the random sessions use."""

    def __init__(self):
        self.pipeline = StreamCandlePipeline(redis=None, allowed_lateness_seconds=LATENESS,
                                             close_settle_delay_seconds=SETTLE, checkpoint_store=NullCheckpoints())
        self.ops = []

    def configure(self, req):
        result = self.pipeline.configure_requirements(req)
        self.ops.append({"op": "configure", "requirements": [[p, t, n] for (p, t), n in req.items()],
                         "result": sorted([p, t, n] for (p, t), n in result.items())})

    async def source(self, key, active):
        await self.pipeline.set_close_source_active(key, active=active)
        self.ops.append({"op": "source", "key": list(key), "active": active})

    async def observe(self, products, at, restart):
        await self.pipeline.begin_observation(products, observed_at=at, restart=restart)
        self.ops.append({"op": "observe", "products": list(products), "observed_at": iso(at), "restart": restart,
                         "planned": False})

    async def backfill(self, completed, at, fences, windows=None, empties=None):
        degraded = await self.pipeline.apply_backfill(completed, recorded_at=at, repair_fences=fences,
                                                      repair_windows=windows or {},
                                                      authoritative_empty_starts=empties or {})
        self.ops.append({"op": "backfill", "recorded_at": iso(at),
                         "completed": [[p, t, [enc(c) for c in cs]] for (p, t), cs in sorted(completed.items())],
                         "fences": sorted([p, t, v] for (p, t), v in fences.items()),
                         "windows": sorted([p, t, a, b] for (p, t), (a, b) in (windows or {}).items()),
                         "empties": sorted([p, t, sorted(v)] for (p, t), v in (empties or {}).items()),
                         "result": sorted([p, t, v] for (p, t), v in degraded.items())})

    async def canonical(self, completed, at):
        published = await self.pipeline.apply_canonical_backfill(completed, recorded_at=at)
        self.ops.append({"op": "canonical", "recorded_at": iso(at),
                         "completed": [[p, t, [enc(c) for c in cs]] for (p, t), cs in sorted(completed.items())],
                         "published": [enc(c) for c in published]})
        return published

    async def trades(self, trades, at, source, products):
        record = {"op": "trades", "trades": [trade_json(t) for t in trades], "received_at": iso(at),
                  "published_at": iso(at), "source": list(source), "products": list(products), "sweep": True}
        published = await self.pipeline.process_trades(trades, received_at=at, source_published_at=at,
                                                       source_key=source, product_ids=products, sweep_rollups=True)
        record["published"] = [enc(c) for c in published]
        record["provisional"] = [enc(c) for c in await self.pipeline.drain_provisional_closes()]
        record["invalidations"] = [list(i) for i in await self.pipeline.drain_parity_invalidations()]
        self.ops.append(record)
        return published

    def queries(self, now):
        q = repair_queries(self.pipeline, now)
        self.ops.append({"op": "queries", **q})
        return q

    def state(self):
        self.ops.append({"op": "state", "state": state(self.pipeline)})

    def case(self):
        return {"lateness": LATENESS, "settle": SETTLE, "noisy": False, "ops": self.ops}


def minute(p, start, price="100", *, volume="1", synthetic=False, tf="ONE_MINUTE"):
    from app.market_stream.models import ClosedCandle
    d = Decimal(price)
    return ClosedCandle(product_id=p, timeframe=tf, start=start, open=d, high=d, low=d, close=d,
                        volume=Decimal(0) if synthetic else Decimal(volume), trade_count=0 if synthetic else 1,
                        _synthetic=synthetic)


def at(epoch: float) -> datetime:
    return datetime.fromtimestamp(epoch, tz=timezone.utc)


async def crafted_volume_only_proof():
    """REST agrees on price but not volume with a live close it cannot
    overwrite (past a stale fence): that minute loses its REST proof, so a
    canonical rollup over it must not be refreshed."""
    r, p = Recorder(), "BTC-USD"
    key = (p, "ONE_MINUTE")
    r.configure({key: 10, (p, "THREE_MINUTE"): 2})
    w = int(T0.timestamp()) // 180 * 180 - 540
    now = at(w + 190)  # window w just closed: the newest rollup a canonical pass refreshes
    await r.backfill({key: tuple(minute(p, w + 60 * i) for i in range(3))}, now, {key: None})
    await r.backfill({key: (minute(p, w + 120, volume="2"),)}, now, {key: w + 60})
    r.state()
    await r.canonical({key: (minute(p, w),)}, now)
    r.state()
    return r.case()


async def crafted_repair_before_first_close():
    """A repair lands after the source connects but before its first close
    watermark: the builder must not treat the repaired minutes as closed."""
    r, p = Recorder(), "ETH-USD"
    key = (p, "ONE_MINUTE")
    r.configure({key: 5})
    await r.source((0, 0), True)
    t = int(T0.timestamp()) // 60 * 60
    now = at(t + 2)
    await r.backfill({key: tuple(minute(p, t - 60 * i) for i in range(3, 0, -1))}, now, {key: None})
    # Timely for its bucket (before the t+5 close deadline): it must not be
    # treated as arriving after a close the builder never made.
    timely = TradeEvent(product_id=p, trade_id="1", price=Decimal("101"), size=Decimal("1"), side="BUY",
                        event_time=at(t - 1), sequence_num=None, snapshot=False)
    await r.trades([timely], at(t + 3), (0, 0), [p])
    await r.trades([], at(t + 70), (0, 0), [p])
    r.queries(at(t + 70))
    r.state()
    return r.case()


async def crafted_synthetic_seed_before_restart_gap():
    """Restart repairs seed only from a real (non-synthetic) prior minute."""
    r, p = Recorder(), "SOL-USD"
    key = (p, "ONE_MINUTE")
    r.configure({key: 5})
    t = int(T0.timestamp()) // 60 * 60
    history = (minute(p, t - 180), minute(p, t - 120, synthetic=True))
    await r.backfill({key: history}, at(t - 50), {key: None}, empties={key: frozenset({t - 120})})
    await r.observe([p], at(t - 50), True)
    await r.source((0, 0), True)
    for step in range(1, 4):
        trade = TradeEvent(product_id=p, trade_id=str(step), price=Decimal("100"), size=Decimal("1"), side="SELL",
                           event_time=at(t - 60 + 20 * step), sequence_num=None, snapshot=False)
        await r.trades([trade], at(t - 60 + 20 * step + 0.5), (0, 0), [p])
    await r.trades([], at(t + 30), (0, 0), [p])
    q = r.queries(at(t + 30))
    r.state()
    return r.case(), q


def main():
    rng = random.Random(20260926)
    cases = []
    for i in range(12):
        duration = rng.choice([3600, 7200, 5 * 3600])
        cases.append(asyncio.run(run_case(rng, alias=i % 2 == 0, duration_s=duration, noisy=i % 3 == 2)))
    for i in range(4):  # restart: restore persisted histories, then continue live
        cases.append(asyncio.run(run_case(rng, alias=i % 2 == 0, duration_s=3600, noisy=False, restore=True)))
    for i in range(3):  # sparse trading + rare heartbeats: rollups come due only at a sweep
        cases.append(asyncio.run(run_case(rng, alias=i == 0, duration_s=7200, noisy=False, sparse=True)))
    for i in range(8):  # repair backfill + canonical finalization interleaved with live ingestion
        cases.append(asyncio.run(run_case(rng, alias=i % 2 == 0, duration_s=3600, noisy=i % 2 == 1,
                                          restore=i % 4 == 1, repairs=True)))
    cases.append(asyncio.run(crafted_volume_only_proof()))
    cases.append(asyncio.run(crafted_repair_before_first_close()))
    cases.append(asyncio.run(crafted_synthetic_seed_before_restart_gap())[0])
    with gzip.open(HERE / "pipeline_golden.json.gz", "wt", compresslevel=9) as fh:
        fh.write(json.dumps(cases, separators=(",", ":")) + "\n")
    ops = [o for c in cases for o in c["ops"]]
    published = [c for o in ops for c in o.get("published", [])]
    by_tf = {}
    for c in published:
        by_tf[c["timeframe"]] = by_tf.get(c["timeframe"], 0) + 1
    synthetic = sum('"x":true' in c["encoded"] for c in published)
    print(f"cases={len(cases)} ops={len(ops)} published={len(published)} synthetic={synthetic} "
          f"invalidations={sum(len(o.get('invalidations', [])) for o in ops)} "
          f"quarantines={sum(o['op'] == 'quarantine' for o in ops)} by_tf={by_tf} "
          f"backfills={sum(o['op'] == 'backfill' for o in ops)} canonical={sum(o['op'] == 'canonical' for o in ops)}")


if __name__ == "__main__":
    main()
