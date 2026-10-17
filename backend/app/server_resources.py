"""
Server Resource Plan

Auto-derives DB pool sizes and concurrency caps from pg_max_connections.
The only value you ever need to change manually is MONITOR_RESOURCE_SHARE —
everything else recalculates when you bump hardware.
"""

import logging
import math
import os

logger = logging.getLogger(__name__)

# ── Tunable knobs ────────────────────────────────────────────────────────────
# Fraction of usable PG connections reserved for the bot monitor.
# Raise this to be more aggressive (faster bots, API may queue under load).
# Lower it to favour API responsiveness over bot throughput.
MONITOR_RESOURCE_SHARE = 0.60

# Connections always reserved for superuser / DBA emergency access,
# plus one spare slot for external ad-hoc access (psql, scripts, etc.).
PG_SUPERUSER_RESERVED = 4

# Fraction reserved for the read-only analytics pool (reports, account values).
READ_POOL_SHARE = 0.12

# Split-process deployments run a web process and a trader process on the same
# database. Each process must budget only its own slice of pg_max_connections.
WEB_API_SHARE = 0.18
WEB_READ_SHARE = 0.08
# Trader owns the monitor hot path and nothing else, so it gets a larger
# monitor slice than its 20% legacy share: at pg_max=100, usable=96,
# monitor=24 and the sqrt formula below yields bot=6 pair=3, using
# 6*(1+3)=24=monitor_slots exactly — the full dedicated budget, no waste,
# no overflow. Split-process pool total stays far under usable, sync included
# (trader 24+3+3 + web 17+7+3 = 51+6 = 57 <= 96), so the API keeps headroom.
TRADER_MONITOR_SHARE = 0.25
TRADER_READ_SHARE = 0.04
# Sync engine (app.database.get_sync_engine) serves the read-only position
# lookups inside calculate_market_budget on blocking connections. It gets a
# small fixed slice (2+1=3) that is capped AND accounted separately — NEVER
# carved from write_pool_overflow. Write-pool burst overflow is LOAD-BEARING
# under real bot concurrency: v3.62.20 carved 3 conns (trader 16+8 -> 16+5)
# and prod starved on 2026-10-16 (441x "QueuePool limit of size 16 overflow
# 5 reached", bot/auto-buy/limit-order failures, fills halted ~50min,
# rolled back to v3.62.19). Hold time is one fast local SELECT per call —
# 2+1 is plenty — and QueuePool would otherwise default to 5+10=15
# unbudgeted connections. Split-prod worst case with the uncarved sync cap
# is web(17+7+3) + trader(24+3+3) = 51+6 = 57 <= 96 usable, so no carve is
# needed. Combined-role worst case write+read+sync = 99 vs 96 is accepted:
# the 3 sync conns are rarely held with full pool saturation.
SYNC_POOL_SIZE = 2
SYNC_POOL_OVERFLOW = 1
# Non-critical write pool (warmup-rebuild lane, 2026-10-01 incident): a
# warmup-rebuild surge exhausted the shared write pool and a trading-critical
# fail-mark commit was lost (row stayed open). Non-critical writes (warmup
# rebuilds, backfills) get their own fixed 3+0 slice so they can never starve
# trading writes. Funded from pg_max headroom above usable — NEVER carved from
# write_pool_overflow, which is load-bearing burst capacity (2026-10-16
# starvation, see SYNC note above). Arithmetic (worst case, combined role):
# write+read == usable == pg_max-4 by construction, so write + read +
# NONCRITICAL_POOL_MAX(3) + sync-steady-state(1) == pg_max exactly; the sync
# full-3 slice and the superuser reserve are statistically never co-saturated
# (sync holds one fast local SELECT at a time). Split-prod (real topology)
# stays far under usable. The pool-isolation budget test enforces the bound.
NONCRITICAL_POOL_MAX = 3
NONCRITICAL_POOL_OVERFLOW = 0
NONCRITICAL_POOL_TIMEOUT = 10
# ─────────────────────────────────────────────────────────────────────────────


def _get_pg_max_connections() -> int:
    """Query PostgreSQL max_connections synchronously. Returns 25 on SQLite or error."""
    try:
        from app.config import settings
        if not settings.is_postgres:
            return 25  # SQLite — use conservative baseline
        import psycopg2
        sync_url = settings.database_url.replace('+asyncpg', '')
        with psycopg2.connect(sync_url) as conn:
            with conn.cursor() as cur:
                cur.execute('SHOW max_connections')
                return int(cur.fetchone()[0])
    except Exception as e:
        logger.warning(f'Could not query pg max_connections ({e}). Defaulting to 25.')
        return 25


class ResourcePlan:
    """Computed resource allocation derived from pg max_connections.

    Allocation logic:
      usable = pg_max - PG_SUPERUSER_RESERVED
      combined: original single-process allocation
      web:      small API/read pools; no monitor slots
      trader:   monitor pool only, with a tiny read reserve
      sync:     fixed SYNC_POOL_SIZE+SYNC_POOL_OVERFLOW slice for the
                blocking sync engine, capped and accounted separately —
                never carved from write overflow (2026-10-16 starvation)
    noncrit:  fixed NONCRITICAL_POOL_MAX slice for the non-critical write
                engine (warmup-rebuild lane, 2026-10-01 incident), funded
                from pg_max headroom — never carved from write overflow

    Write pool covers both monitor and API slots.
    Concurrency maxes are derived from monitor_slots:
      pair_max = floor(sqrt(monitor_slots)) - 1
      bot_max  = floor(monitor_slots / (1 + pair_max))
    """

    __slots__ = (
        'pg_max_connections', 'usable',
        'process_role',
        'monitor_slots', 'api_slots', 'read_slots',
        'write_pool_size', 'write_pool_overflow',
        'read_pool_size', 'read_pool_overflow',
        'sync_pool_size', 'sync_pool_overflow', 'sync_slots',
        'noncritical_pool_size', 'noncritical_pool_overflow', 'noncritical_slots',
        'bot_concurrency_max', 'pair_concurrency_max',
    )

    def __init__(self) -> None:
        pg_max = _get_pg_max_connections()
        usable = max(10, pg_max - PG_SUPERUSER_RESERVED)
        role = os.environ.get('PROCESS_ROLE', 'combined').lower()

        if role == 'web':
            monitor = 0
            read = max(4, math.floor(usable * WEB_READ_SHARE))
            api = max(8, math.floor(usable * WEB_API_SHARE))
        elif role == 'trader':
            monitor = max(12, math.floor(usable * TRADER_MONITOR_SHARE))
            read = max(2, math.floor(usable * TRADER_READ_SHARE))
            api = 0
        else:
            monitor = max(3, math.floor(usable * MONITOR_RESOURCE_SHARE))
            read = max(3, math.floor(usable * READ_POOL_SHARE))
            api = max(3, usable - monitor - read)

        write_total = monitor + api
        read_total = read
        self.pg_max_connections = pg_max
        self.usable = usable
        self.process_role = role
        self.monitor_slots = monitor
        self.api_slots = api
        self.read_slots = read

        self.sync_pool_size = SYNC_POOL_SIZE
        self.sync_pool_overflow = SYNC_POOL_OVERFLOW
        self.sync_slots = SYNC_POOL_SIZE + SYNC_POOL_OVERFLOW

        self.noncritical_pool_size = NONCRITICAL_POOL_MAX
        self.noncritical_pool_overflow = NONCRITICAL_POOL_OVERFLOW
        self.noncritical_slots = NONCRITICAL_POOL_MAX + NONCRITICAL_POOL_OVERFLOW

        # ~2:1 base:overflow split so burst capacity doesn't exhaust the pool.
        # Write burst overflow is load-bearing (2026-10-16 prod starvation
        # when v3.62.20 carved it) — the full pre-carve formula is restored
        # and the sync slice is accounted separately, never carved.
        if write_total == 0:
            self.write_pool_size = 1
            self.write_pool_overflow = 0
        else:
            self.write_pool_size = max(3, math.floor(write_total * 0.67))
            self.write_pool_overflow = max(1, write_total - self.write_pool_size)

        self.read_pool_size = max(2, math.floor(read_total * 0.75))
        self.read_pool_overflow = max(1, read_total - self.read_pool_size)

        if monitor == 0:
            self.pair_concurrency_max = 0
            self.bot_concurrency_max = 0
        else:
            # Concurrency: balance depth (pair parallelism) vs breadth (bot parallelism)
            # sqrt heuristic: pair_max ≈ sqrt(monitor_slots) - 1
            # Round-time math (worst case, all bots due): ceil(B/bot)*ceil(P/pair)*c.
            # Refit 2026-10-16 from post-warmup prod telemetry: 30 bots x ~19
            # slice pairs, c≈120s all-in per pair (straggler-dominated: each
            # wave-slot costs ~one 120s pair timeout), 35 waves ≈ 4215s vs
            # 900s stale budget (5x the 180s check interval). The fleet does
            # not clear within budget — chronic stale warnings agree.
            # The trader is a dedicated process with no API load, so it uses the
            # same pool-derived formula as every other role — no extra clamp.
            # At pg_max=100: 6x3 → 25 waves ≈ 571s, and bot*(1+pair) <= monitor
            # holds by construction of the formula. t2.micro-era floors
            # (max(12, ...), max(1, ...)) are unchanged: low-RAM hosts still
            # degrade to small widths via the RAM sigmoid in constants.py.
            self.pair_concurrency_max = max(1, math.floor(math.sqrt(monitor)) - 1)
            self.bot_concurrency_max = max(1, math.floor(monitor / (1 + self.pair_concurrency_max)))

        logger.info(
            'ResourcePlan(%s): pg_max=%d usable=%d | '
            'write_pool=%d+%d  read_pool=%d+%d | '
            'monitor_slots=%d (bot_max=%d pair_max=%d)  api_slots=%d',
            role, pg_max, usable,
            self.write_pool_size, self.write_pool_overflow,
            self.read_pool_size, self.read_pool_overflow,
            monitor, self.bot_concurrency_max, self.pair_concurrency_max, api,
        )


_plan: ResourcePlan | None = None


def get_resource_plan() -> ResourcePlan:
    """Return the singleton ResourcePlan, computing it on first call."""
    global _plan
    if _plan is None:
        _plan = ResourcePlan()
    return _plan
