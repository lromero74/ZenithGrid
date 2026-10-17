#!/usr/bin/env python3
"""Offline, paper-only load test of today's REST bot-evaluation path.

Drives the REAL MultiBotMonitor wave (get_active_bots -> _collect_due_bots ->
_run_bot_wave -> process_bot -> pair_processor -> strategy -> trading engine ->
PaperTradingClient) with N paper bots against a FakeExchange that serves
replayed candles. The network is blocked for the whole run (parity/safety.py),
credentials are scrubbed, and the DB is a throwaway SQLite file.

    python scripts/loadtest/run_loadtest.py --bots 30 --products 50 --cycles 3 --out r.json
    python scripts/loadtest/run_loadtest.py --bots 100 --products 100 --burst --out b.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import socket
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "parity"), str(Path(__file__).resolve().parent)]

PAIRS_PER_BOT = 3
BURST_CYCLES = 3
LAG_INTERVAL_S = 0.05
CANDLE_CLOSE_STEP_S = 180


def install_guards(workdir: str) -> Counter:
    """Scrub credentials, point the app at a throwaway SQLite file, block the network.

    Must run before any `app.*` import. Returns a counter of blocked/loopback
    connection attempts (the smoke test asserts the blocked count is zero).
    """
    import safety  # parity/safety.py

    safety.scrub_environment()
    os.chdir(workdir)  # pydantic reads ".env" from the cwd: keep any real .env out of reach
    os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{workdir}/loadtest.db"
    os.environ.setdefault("JWT_SECRET_KEY", "loadtest-only")
    safety.block_outbound_network()

    seen: Counter = Counter()
    inner_connect, inner_ex, inner_dns = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo

    def _count(host, exc):
        seen["blocked" if exc else "loopback"] += 1

    def connect(self, address):
        try:
            result = inner_connect(self, address)
        except ConnectionRefusedError:
            _count(address, True)
            raise
        if self.family != socket.AF_UNIX:
            _count(address, False)
        return result

    def connect_ex(self, address):
        try:
            result = inner_ex(self, address)
        except ConnectionRefusedError:
            _count(address, True)
            raise
        if self.family != socket.AF_UNIX:
            _count(address, False)
        return result

    def getaddrinfo(host, *args, **kwargs):
        try:
            return inner_dns(host, *args, **kwargs)
        except socket.gaierror:
            seen["blocked"] += 1
            raise

    socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo = connect, connect_ex, getaddrinfo
    return seen


def bot_config() -> dict:
    """Shape of a typical live config (TP minimum 1.62% + BB% crossing_below 90 on THREE_MINUTE)."""
    rsi = {"type": "rsi", "operator": "less_than", "value": 30, "timeframe": "THREE_MINUTE", "period": 14}
    return {
        "max_concurrent_deals": PAIRS_PER_BOT,
        "base_order_type": "fixed_usd", "base_order_fixed": 50.0,
        "max_safety_orders": 3, "safety_order_type": "percentage_of_base",
        "safety_order_percentage": 100.0, "safety_order_volume_scale": 1.0,
        "safety_order_step_scale": 1.0, "price_deviation": 2.0,
        "take_profit_mode": "minimum", "take_profit_percentage": 1.62,
        "take_profit_conditions": [{
            "type": "bb_percent", "operator": "crossing_below", "value": 90,
            "timeframe": "THREE_MINUTE", "period": 20, "std_dev": 2,
        }],
        "take_profit_logic": "and",
        "base_order_conditions": [dict(rsi)], "base_order_logic": "and",
        "safety_order_conditions": [dict(rsi)], "safety_order_logic": "and",
        "stop_loss_enabled": False, "trailing_stop_loss": False,
    }


async def seed(n_bots: int, groups: list, n_accounts: int) -> None:
    """Create one user, paper accounts and N active indicator_based bots in the throwaway DB."""
    from app.database import async_session_maker, engine
    from app.models import Account, Base, Bot, User

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    balances = json.dumps({"USD": 1e9, "BTC": 1e4, "ETH": 1e5, "USDC": 1e9, "USDT": 1e9})
    async with async_session_maker() as db:
        user = User(email="loadtest@example.invalid", hashed_password="x", is_active=True)
        db.add(user)
        await db.flush()
        accounts = [
            Account(user_id=user.id, name=f"paper-{i}", type="cex", exchange="coinbase", is_active=True,
                    is_paper_trading=True, paper_balances=balances)
            for i in range(n_accounts)
        ]
        db.add_all(accounts)
        await db.flush()
        for i in range(n_bots):
            pairs = [g[(i * (3 + 2 * k) + k) % len(g)] for k, g in enumerate(groups)]
            db.add(Bot(
                user_id=user.id, account_id=accounts[i % n_accounts].id, name=f"lt-bot-{i}",
                strategy_type="indicator_based", strategy_config=bot_config(), product_id=pairs[0],
                product_ids=pairs, is_active=True, exchange_type="cex", market_type="spot",
                check_interval_seconds=300, budget_percentage=100.0,
            ))
        await db.commit()


def scenario(name: str, cycle: int, groups: list) -> tuple[dict, dict]:
    """(product -> market mode, product -> expected order kind) for one cycle."""
    a, b, c = groups
    if name == "steady":  # cycle 0 = entry wave on ~1/3 of group C; afterwards everything flat
        modes = {p: "flat" for g in groups for p in g}
        if cycle == 0:
            modes.update({p: "down" for p in c[::3]})
        return modes, {p: "entry" for p in c}
    modes = {p: "flat" for g in groups for p in g}
    if cycle == 0:  # open positions on A and B
        modes.update({p: "down" for p in a + b})
        return modes, {p: "entry" for g in groups for p in g}
    if cycle == 1:  # A spikes (BB% above 90 recorded), B holds
        modes.update({p: "spike" for p in a})
    else:  # BURST: A pulls back (take profit), B drops (DCA), C falls (new entries)
        modes.update({p: "pullback" for p in a})
        modes.update({p: "drop" for p in b})
        modes.update({p: "down" for p in c})
    return modes, {**{p: "exit" for p in a}, **{p: "dca" for p in b}, **{p: "entry" for p in c}}


class Probe:
    """Wraps the real functions to timestamp decisions, orders and exchange demand."""

    def __init__(self, monitor, fake, kinds_ref: dict):
        from app.exchange_clients.paper_trading_client import PaperTradingClient
        from app.monitor import pair_processor

        self.t0 = 0.0
        self.decisions: list[float] = []
        self.orders: list[tuple[float, str]] = []  # (seconds since candle close, kind)
        self.order_errors = 0
        self.demand: Counter = Counter()
        self.kinds = kinds_ref

        real_analyze = pair_processor._analyze_signal

        async def analyze(*args, **kwargs):
            try:
                return await real_analyze(*args, **kwargs)
            finally:
                self.decisions.append(time.perf_counter() - self.t0)

        pair_processor._analyze_signal = analyze

        real_place = PaperTradingClient.place_order

        async def place_order(client, product_id, side, *args, **kwargs):
            when = time.perf_counter() - self.t0
            kind = "exit" if str(side).lower() == "sell" else self.kinds.get(product_id, "entry")
            self.orders.append((when, kind))
            try:
                return await real_place(client, product_id, side, *args, **kwargs)
            except Exception:
                self.order_errors += 1
                raise

        PaperTradingClient.place_order = place_order

        real_cached = monitor.get_candles_cached

        async def cached(product_id, granularity, *args, **kwargs):
            self.demand[(product_id, granularity)] += 1
            return await real_cached(product_id, granularity, *args, **kwargs)

        monitor.get_candles_cached = cached
        self.fake = fake


class ErrorLog(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.ERROR)
        self.count, self.samples = 0, []

    def emit(self, record):
        self.count += 1
        if len(self.samples) < 5:
            self.samples.append(record.getMessage()[:200])


def stats_ms(values: list[float]) -> dict:
    from app.performance_metrics import _percentile

    ms = [v * 1000 for v in values]
    return {"n": len(ms), "p50": _percentile(ms, 0.5), "p95": _percentile(ms, 0.95),
            "p99": _percentile(ms, 0.99), "max": round(max(ms), 1) if ms else 0.0}


async def run_cycle(monitor, fake, probe, sampler, modes: dict, kinds: dict) -> dict:
    from app.database import async_session_maker

    # The "candle close" is simulated by changing the price path under a fixed wall-clock window:
    # the app builds its candle window from real time.time(), so the fake clock must follow it.
    fake.now = int(time.time()) // CANDLE_CLOSE_STEP_S * CANDLE_CLOSE_STEP_S
    for product, mode in modes.items():
        fake.set_mode(product, mode)
    probe.kinds.clear()
    probe.kinds.update(kinds)
    for cache in (monitor._candle_cache, monitor._empty_candle_cache, monitor._bot_next_check):
        cache.clear()  # a fresh candle has closed: nothing is cached, every bot is due
    fake.calls.clear()
    probe.demand.clear()
    probe.decisions, probe.orders, probe.order_errors = [], [], 0

    async with async_session_maker() as db:
        due = await monitor._collect_due_bots(db, await monitor.get_active_bots(db))

    lags: list[float] = []
    stop = asyncio.Event()

    async def watch():
        while not stop.is_set():
            started = time.monotonic()
            await asyncio.sleep(sampler.interval)
            lags.append(sampler.record(time.monotonic() - started))

    watcher = asyncio.create_task(watch())
    wall0, cpu0 = time.perf_counter(), time.process_time()
    probe.t0 = wall0
    await monitor._run_bot_wave(due)
    wall, cpu = time.perf_counter() - wall0, time.process_time() - cpu0
    stop.set()
    await watcher

    by_method: Counter = Counter()
    for (method, _, _), n in fake.calls.items():
        by_method[method] += n
    candle_keys = {(p, g) for (m, p, g) in fake.calls if m == "get_candles"}
    candle_calls = sum(n for (m, _, _), n in fake.calls.items() if m == "get_candles")
    by_kind = {k: [t for t, kind in probe.orders if kind == k] for k in ("entry", "dca", "exit")}
    return {
        "bots_due": len(due), "wall_s": round(wall, 3), "cpu_s": round(cpu, 3),
        "cpu_over_wall": round(cpu / wall, 3) if wall else 0.0,
        "decision_ms": stats_ms(probe.decisions),
        "order_ms": stats_ms([t for t, _ in probe.orders]),
        "orders": {k: len(v) for k, v in by_kind.items()}, "order_errors": probe.order_errors,
        "order_ms_by_kind": {k: stats_ms(v) for k, v in by_kind.items() if v},
        "loop_lag_ms": stats_ms(lags),
        "exchange": {
            "candle_calls": candle_calls, "unique_product_timeframes": len(candle_keys),
            "calls_per_unique_key": round(candle_calls / len(candle_keys), 2) if candle_keys else 0.0,
            "demand_requests": sum(probe.demand.values()),
            "demand_unique_keys": len(probe.demand),
            "calls_by_method": dict(by_method), "total_rest_calls": sum(by_method.values()),
            "unexpected_methods": dict(fake.unexpected),
        },
        "exit_vs_other": exits_behind_others(probe.orders),
    }


def exits_behind_others(orders: list[tuple[float, str]]) -> dict:
    """Were exits queued behind entry/DCA orders? (times in seconds since candle close)"""
    exits = [t for t, k in orders if k == "exit"]
    others = [t for t, k in orders if k != "exit"]
    if not exits:
        return {"exits": 0}
    last_exit = max(exits)
    return {
        "exits": len(exits), "first_exit_s": round(min(exits), 3), "last_exit_s": round(last_exit, 3),
        "entry_dca_orders": len(others),
        "entry_dca_before_last_exit": sum(1 for t in others if t < last_exit),
        "exits_after_first_entry_dca": sum(1 for t in exits if others and t > min(others)),
    }


async def run(args) -> dict:
    import app.services.exchange_service as exchange_service
    from app.exchange_clients.paper_trading_client import PaperTradingClient
    from app.monitor.multi_bot_monitor import MultiBotMonitor
    from app.services.loop_health import LoopLagSampler
    from app import constants, server_resources
    from app.coinbase_api import public_market_data
    from app.product_precision import get_precision_data
    from fake_exchange import FakeExchange

    products = [f"LT{i:03d}-USD" for i in range(max(args.products, 3))]
    groups = [products[0::3], products[1::3], products[2::3]]
    fake = FakeExchange(products, latency_s=args.latency_ms / 1000.0)
    fake.t0 = fake.now = int(time.time()) // CANDLE_CLOSE_STEP_S * CANDLE_CLOSE_STEP_S

    class LoadtestPaperClient(PaperTradingClient):
        # Prod stable-order clients need the Redis-backed FinalEntryAuthorizer lease; this tool is
        # offline (no Redis), so the lease/ownership round-trips are deliberately NOT exercised.
        supports_stable_order_identity = False

    async def paper_client(db, account, session_maker):
        return LoadtestPaperClient(account, db, real_client=fake, session_maker=session_maker)

    exchange_service._build_paper_client = paper_client
    # Coinbase's public REST layer (catalog, product, ticker) is replaced at its single choke point,
    # so the app's real caching (api_cache TTLs) still decides how many calls reach the fake.
    # Precision is pre-seeded in memory so ensure_product_precision() never fetches (it would also
    # rewrite product_precision.json).
    public_market_data._public_request = fake.public_request
    precision = get_precision_data()
    for product in products:
        precision.setdefault(product, {"quote_increment": "0.01", "quote_decimals": 2,
                                       "base_increment": "0.00000001"})
    if args.pg_max:  # concurrency caps are derived from Postgres max_connections (SQLite default: 25)
        os.environ["PROCESS_ROLE"] = args.role
        server_resources._get_pg_max_connections = lambda: args.pg_max
        server_resources._plan = None
    if args.headroom:  # pin the RAM-headroom factor that scales concurrency and the per-pair sleep
        constants._resource_headroom_t = lambda: args.headroom
    errors = ErrorLog()
    logging.getLogger().addHandler(errors)
    # INFO logs per pair would dominate the CPU numbers; --log-level lets a human debug a scenario
    logging.getLogger().setLevel(args.log_level.upper())
    if args.log_level.upper() != "ERROR":
        logging.getLogger().addHandler(logging.StreamHandler(sys.stderr))

    await seed(args.bots, groups, args.accounts)
    monitor = MultiBotMonitor()
    probe = Probe(monitor, fake, {})
    sampler = LoopLagSampler(interval=LAG_INTERVAL_S)

    name = "burst" if args.burst else "steady"
    n_cycles = BURST_CYCLES if args.burst else args.cycles
    cycles = []
    for k in range(n_cycles):
        modes, kinds = scenario(name, k, groups)
        cycles.append(await run_cycle(
            monitor, fake, probe, sampler, modes, kinds))
    return {
        "scenario": name, "bots": args.bots, "products": len(products), "accounts": args.accounts,
        "pairs_per_bot": PAIRS_PER_BOT, "fake_latency_ms": args.latency_ms,
        "headroom": args.headroom or round(constants._resource_headroom_t(), 3),
        "pair_delay_s": round(constants.compute_pair_processing_delay(), 3),
        "bot_concurrency": monitor._bot_concurrency, "pair_concurrency": monitor._pair_concurrency,
        "cpu_count": os.cpu_count(), "cycles": cycles, "logged_errors": errors.count,
        "error_samples": errors.samples,
    }


def print_table(result: dict) -> None:
    head = (f"{'cyc':>3} {'due':>4} {'wall_s':>7} {'cpu/wall':>8} {'dec p50/p95/p99 ms':>22} "
            f"{'ord p50/p95/p99 ms':>22} {'ent/dca/exit':>13} {'lag p99 ms':>10} {'calls/key':>9} {'err':>4}")
    print(f"scenario={result['scenario']} bots={result['bots']} products={result['products']} "
          f"bot_conc={result['bot_concurrency']} pair_conc={result['pair_concurrency']} "
          f"headroom={result['headroom']} pair_sleep_s={result['pair_delay_s']} cpus={result['cpu_count']}")
    print(head)
    for i, c in enumerate(result["cycles"]):
        d, o, o_k = c["decision_ms"], c["order_ms"], c["orders"]
        print(f"{i:>3} {c['bots_due']:>4} {c['wall_s']:>7} {c['cpu_over_wall']:>8} "
              f"{d['p50']:>7}/{d['p95']:>6}/{d['p99']:>6} {o['p50']:>7}/{o['p95']:>6}/{o['p99']:>6} "
              f"{o_k['entry']:>4}/{o_k['dca']:>3}/{o_k['exit']:>4} {c['loop_lag_ms']['p99']:>10} "
              f"{c['exchange']['calls_per_unique_key']:>9} {c['order_errors']:>4}")
    print(f"logged_errors={result['logged_errors']} network_blocked={result['network_blocked']} "
          f"loopback_connections={result['loopback_connections']}")
    last = result["cycles"][-1]
    if result["scenario"] == "burst":
        print("burst exits:", json.dumps(last["exit_vs_other"]))
        print("burst order ms by kind:", json.dumps(last["order_ms_by_kind"]))
    print("exchange (last cycle):", json.dumps(last["exchange"]))
    for sample in result["error_samples"]:
        print("  error sample:", sample)


def parse_args(argv=None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--bots", type=int, default=30)
    ap.add_argument("--products", type=int, default=60)
    ap.add_argument("--cycles", type=int, default=3, help="steady scenario cycles (burst always runs 3)")
    ap.add_argument("--accounts", type=int, default=3)
    ap.add_argument("--latency-ms", type=float, default=0.0, help="simulated per-call exchange latency")
    ap.add_argument("--headroom", type=float, default=0.0,
                    help="pin the RAM-headroom factor in (0,1] that the app derives concurrency and the "
                         "per-pair sleep from (0 = use this host's real free RAM, which varies run to run)")
    ap.add_argument("--pg-max", type=int, default=0,
                    help="emulate Postgres max_connections for the app's concurrency caps (0 = SQLite's 25); "
                         "the DB is still SQLite")
    ap.add_argument("--role", default="trader", choices=["combined", "trader"],
                    help="PROCESS_ROLE used with --pg-max")
    ap.add_argument("--log-level", default="ERROR", help="app log level (errors are always counted)")
    ap.add_argument("--keep-db", action="store_true", help="keep the throwaway SQLite dir (path printed) for debugging")
    ap.add_argument("--burst", action="store_true", help="TP + DCA + entry burst scenario")
    ap.add_argument("--out", type=str, default="", help="write full JSON results here")
    return ap.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="zenith-loadtest-", delete=not args.keep_db) as workdir:
        out = Path(args.out).resolve() if args.out else None
        seen = install_guards(workdir)
        if args.keep_db:
            print("throwaway db dir:", workdir)
        result = asyncio.run(run(args))
        result["network_blocked"] = seen["blocked"]
        result["loopback_connections"] = seen["loopback"]
        print_table(result)
        if out:
            out.write_text(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
