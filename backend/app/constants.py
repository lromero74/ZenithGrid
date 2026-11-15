"""
Application Constants

Centralized constants for trading pairs, timeframes, etc.
"""

from typing import Dict

# Last-resort BTC/USD price used only when a closed BTC-pair position stored
# neither a close-time nor open-time BTC price. Single source of truth — every
# BTC-denominated P&L conversion that needs a fallback must use this symbol via
# pnl_service.resolve_btc_usd_price(), never an inline literal that can drift.
FALLBACK_BTC_USD_PRICE: float = 100_000.0

# Prop-firm challenge defaults — used when an account hasn't overridden them.
# Single source of truth (were duplicated across exchange_service + prop_guard_monitor).
PROP_DEFAULT_INITIAL_DEPOSIT: float = 100_000.0
PROP_DEFAULT_DAILY_DRAWDOWN_PCT: float = 4.5
PROP_DEFAULT_TOTAL_DRAWDOWN_PCT: float = 9.0

USD_EQUIVALENT_CURRENCIES = frozenset({
    "USD",
    "USDC",
    "USDT",
    "DAI",
    "GUSD",
    "PAX",
    "BUSD",
    "USDP",
    "PYUSD",
    "USDS",
    "USD1",
})


def get_usd_equivalent_pair_price(product_id: str) -> float | None:
    """Return 1.0 for USD-equivalent stable pairs that do not need a ticker."""
    parts = product_id.upper().split("-", 1)
    if len(parts) != 2:
        return None
    base, quote = parts
    if base in USD_EQUIVALENT_CURRENCIES and quote in USD_EQUIVALENT_CURRENCIES:
        return 1.0
    return None


# Popular Coinbase trading pairs
# Focus on X/BTC pairs as requested
POPULAR_BTC_PAIRS = [
    "ETH-BTC",  # Ethereum
    "SOL-BTC",  # Solana
    "LINK-BTC",  # Chainlink
    "MATIC-BTC",  # Polygon
    "AVAX-BTC",  # Avalanche
    "DOT-BTC",  # Polkadot
    "UNI-BTC",  # Uniswap
    "ATOM-BTC",  # Cosmos
    "LTC-BTC",  # Litecoin
    "XLM-BTC",  # Stellar
]

# Also support major USD pairs
POPULAR_USD_PAIRS = [
    "BTC-USD",  # Bitcoin
    "ETH-USD",  # Ethereum
    "SOL-USD",  # Solana
    "USDC-USD",  # USD Coin
]

# All supported trading pairs
SUPPORTED_TRADING_PAIRS = POPULAR_BTC_PAIRS + POPULAR_USD_PAIRS

# Trading pair metadata for display
TRADING_PAIR_INFO: Dict[str, Dict[str, str]] = {
    "ETH-BTC": {"name": "Ethereum/Bitcoin", "base": "ETH", "quote": "BTC"},
    "SOL-BTC": {"name": "Solana/Bitcoin", "base": "SOL", "quote": "BTC"},
    "LINK-BTC": {"name": "Chainlink/Bitcoin", "base": "LINK", "quote": "BTC"},
    "MATIC-BTC": {"name": "Polygon/Bitcoin", "base": "MATIC", "quote": "BTC"},
    "AVAX-BTC": {"name": "Avalanche/Bitcoin", "base": "AVAX", "quote": "BTC"},
    "DOT-BTC": {"name": "Polkadot/Bitcoin", "base": "DOT", "quote": "BTC"},
    "UNI-BTC": {"name": "Uniswap/Bitcoin", "base": "UNI", "quote": "BTC"},
    "ATOM-BTC": {"name": "Cosmos/Bitcoin", "base": "ATOM", "quote": "BTC"},
    "LTC-BTC": {"name": "Litecoin/Bitcoin", "base": "LTC", "quote": "BTC"},
    "XLM-BTC": {"name": "Stellar/Bitcoin", "base": "XLM", "quote": "BTC"},
    "BTC-USD": {"name": "Bitcoin/USD", "base": "BTC", "quote": "USD"},
    "ETH-USD": {"name": "Ethereum/USD", "base": "ETH", "quote": "USD"},
    "SOL-USD": {"name": "Solana/USD", "base": "SOL", "quote": "USD"},
    "USDC-USD": {"name": "USDC/USD", "base": "USDC", "quote": "USD"},
}

# Valid coin categories for blacklist classification.
# DELIST_RISK is auto-managed by the delist-risk classifier (metrics + AI): coins
# whose Coinbase liquidity/volume signals suggest they're at risk of being
# delisted. It's a first-class category (selectable per bot in allowed_categories);
# a coin tagged DELIST_RISK drops out of the default ["APPROVED"] so bots stop
# opening new positions in it unless a bot explicitly opts in.
DELIST_RISK_CATEGORY = "DELIST_RISK"
VALID_CATEGORIES = ["APPROVED", "BORDERLINE", "QUESTIONABLE", "MEME", "BLACKLISTED", DELIST_RISK_CATEGORY]

# Candle intervals
# Coinbase natively supports: ONE_MINUTE, FIVE_MINUTE, FIFTEEN_MINUTE, THIRTY_MINUTE,
# ONE_HOUR, TWO_HOUR, SIX_HOUR, ONE_DAY
# Additional synthetic intervals are aggregated from base candles:
# - THREE_MINUTE: aggregated from ONE_MINUTE
# - TWO_DAY, THREE_DAY, ONE_WEEK, TWO_WEEK, ONE_MONTH: aggregated from ONE_DAY
CANDLE_INTERVALS = [
    "ONE_MINUTE",
    "THREE_MINUTE",   # Synthetic - aggregated from 1-minute candles
    "FIVE_MINUTE",
    "FIFTEEN_MINUTE",
    "THIRTY_MINUTE",
    "ONE_HOUR",
    "TWO_HOUR",
    "SIX_HOUR",
    "ONE_DAY",
    "TWO_DAY",        # Synthetic - aggregated from 1-day candles
    "THREE_DAY",      # Synthetic - aggregated from 1-day candles
    "ONE_WEEK",       # Synthetic - aggregated from 1-day candles
    "TWO_WEEK",       # Synthetic - aggregated from 1-day candles
    "ONE_MONTH",      # Synthetic - aggregated from 1-day candles (30 days)
]

# Cache TTL (seconds)
BALANCE_CACHE_TTL = 60  # Cache balances for 60 seconds
PRICE_CACHE_TTL = 60  # Cache prices for 60 seconds (budget calc doesn't need real-time prices)
NEGATIVE_CACHE_TTL = 300  # Cache 404 not-found responses for 5 minutes
DEAD_PRODUCT_TTL_SECONDS = 3600  # Skip upstream calls for proven-retired pairs for 1 hour
AGGREGATE_VALUE_CACHE_TTL = 300  # Cache aggregate portfolio values for 5 minutes (was 2 min)
PRODUCT_STATS_CACHE_TTL = 600  # Cache product stats (24h volume, etc.) for 10 minutes
# Skip dust balances below this USD value in aggregate portfolio calculations.
# Keep in sync with the Portfolio UI dust hide threshold ($0.10 as of v3.32.4).
MIN_USD_BALANCE_FOR_AGGREGATE = 0.10
DUST_THRESHOLD_USD = MIN_USD_BALANCE_FOR_AGGREGATE

# Market-buy fee reserve: spend this fraction of available quote on a market buy,
# leaving ~1% headroom for taker fees. Single source for the 0.99 used across the
# auto-buy, rebalance, and USD↔USDC conversion monitors.
BUY_FEE_RESERVE = 0.99

# Candle Cache TTL (seconds) - Per-timeframe optimization
# Cache TTL = candle interval duration (candles don't change until next candle closes)
# This dramatically reduces API calls: 15-min candles only re-fetched every 15 minutes
CANDLE_CACHE_TTL = {
    "ONE_MINUTE": 60,        # 1 minute
    "THREE_MINUTE": 180,     # 3 minutes
    "FIVE_MINUTE": 300,      # 5 minutes
    "FIFTEEN_MINUTE": 900,   # 15 minutes
    "THIRTY_MINUTE": 1800,   # 30 minutes
    "ONE_HOUR": 3600,        # 1 hour
    "TWO_HOUR": 7200,        # 2 hours
    "FOUR_HOUR": 14400,      # 4 hours
    "SIX_HOUR": 21600,       # 6 hours
    "ONE_DAY": 86400,        # 24 hours
    "TWO_DAY": 172800,       # 2 days
    "THREE_DAY": 259200,     # 3 days
    "ONE_WEEK": 604800,      # 7 days
    "TWO_WEEK": 1209600,     # 14 days
    "ONE_MONTH": 2592000,    # 30 days
}
CANDLE_CACHE_DEFAULT_TTL = 300  # 5 minutes default for unknown timeframes
# Brief negative cache for empty candle responses.
# Long enough to suppress repeated dead retries across back-to-back monitor
# cycles, short enough that we retry quickly if liquidity appears.
EMPTY_CANDLE_CACHE_TTL = 20

# Fail-closed for KNOWN-dead pairs: a listed product whose REST candles keep
# failing (400/empty) is excluded from scannable scans after this many
# consecutive failures, re-probed once per cooldown expiry, and cleared by
# any success. N=3 mirrors the existing consecutive-failure conventions
# (staleness needs 3 task timeouts; dead pairs park "after a few rounds"),
# so one transient blip can never exclude a live pair. 24h cooldown: delists
# never come back intraday and empty backfills recover slowly, so one
# fetch/pair/day bounds the waste; a relist clears on the next re-probe.
KNOWN_DEAD_REST_FAILURE_THRESHOLD = 3
KNOWN_DEAD_PAIR_COOLDOWN_SECONDS = 86400  # 24 hours
# A hard-dead pair with an OPEN position re-probes this often (not 24h) so a
# relist or mistaken mark recovers quickly and exits are never starved.
KNOWN_DEAD_HELD_REPROBE_SECONDS = 900  # 15 minutes

# Throttling for low-resource environments (t2.micro)
# These delays are critical for allowing HTTP API requests to be processed
# during bot monitoring (single uvicorn worker shares event loop with monitor)
PAIR_PROCESSING_DELAY_SECONDS_MAX = 1.5  # tight RAM / event-loop fairness
PAIR_PROCESSING_DELAY_SECONDS_MIN = 0.1  # headroom: keep a small yield only
# Backward-compat alias (max delay); prefer compute_pair_processing_delay().
PAIR_PROCESSING_DELAY_SECONDS = PAIR_PROCESSING_DELAY_SECONDS_MAX
BOT_PROCESSING_DELAY_SECONDS = 2.0  # Delay between processing each bot (was 1.0)
API_YIELD_INTERVAL = 0.1  # Yield to event loop every N seconds during heavy processing

# Fairness cap for wide scanner bots. Open-position pairs are always included
# outside this cap; the cap applies only to new-entry scan pairs.
BOT_PAIR_SLICE_MAX = 6

# Concurrent exchange get_order polls for limit-close / safety-order monitors.
# Caps fan-out per account so rate limits stay safe; set to 1 for serial fallback.
ORDER_STATUS_POLL_CONCURRENCY = 8

# Maximum time (seconds) to wait for a single pair-processing task.
# A hung pair (e.g. slow exchange API) would otherwise hold its DB session
# open forever, eventually exhausting the connection pool and freezing
# the entire monitor loop.  The LLM call inside has its own 90s timeout;
# this 120s budget covers the pair task as a whole (candles + indicators
# + LLM + trade execution).
PAIR_TASK_TIMEOUT_SECONDS = 120

# Per-cycle phase budgets (seconds). Open-position exits/safety orders run FIRST in
# their own phase; the scan for new base orders runs after under a separate budget so
# a slow or timing-out scan can never starve exits.
EXIT_PHASE_TIMEOUT_SECONDS = 600

# Max entries in the per-process prior-closed-candle indicator cache (LRU).
PREV_CANDLE_CACHE_MAX_ENTRIES = 4096

# Starvation alarm: event-loop lag sampler + per-bot cycle staleness.
LOOP_LAG_SAMPLE_INTERVAL_SECONDS = 1.0
LOOP_LAG_WARN_SECONDS = 1.0            # lag above this counts as an "over" sample
LOOP_LAG_SUSTAINED_SAMPLES = 5         # consecutive over samples before WARNING / sustained=true
# Loop stall watchdog: a daemon thread samples the loop thread's stack while it is blocked.
LOOP_STALL_CHECK_INTERVAL_SECONDS = 0.25     # watchdog thread wake / re-sample cadence
LOOP_STALL_HEARTBEAT_INTERVAL_SECONDS = 0.1  # loop-side heartbeat tick
LOOP_STALL_THRESHOLD_SECONDS = 0.75          # heartbeat older than this == stalled loop
LOOP_STALL_LOG_MIN_INTERVAL_SECONDS = 10.0   # at most one stall WARNING per this window
LOOP_STALL_LOG_ONGOING_AFTER_SECONDS = 5.0   # log a still-running stall after this long
LOOP_STALL_LOG_APP_FRAMES = 4                # app/ frames in the WARNING line (leaf-most + 3 callers)
LOOP_STALL_LOG_LEAF_FRAMES = 4               # innermost (library) frames in the WARNING line
LOOP_STALL_MAX_STACK_FRAMES = 250            # frames captured per sample, innermost first
LOOP_STALL_MAX_DISTINCT_STACKS = 50          # distinct stacks kept per stall (bounded memory)
LOOP_STALL_MAX_DISTINCT_FRAMES = 200         # cap on aggregated frame keys (bounded memory)
GC_PAUSE_WARN_SECONDS = 0.3                  # a single gc collection slower than this is logged (rate limited)
GC_PAUSE_INTERVAL_MIN_SECONDS = 0.05         # collections at least this long are kept to measure stall overlap
GC_PAUSE_MAX_INTERVALS = 256                 # bounded history of long collections
GC_FREEZE_COLLECT_WARN_SECONDS = 3.0         # a freeze-cycle full collect slower than this logs a WARNING
LOOP_STALL_TOP_FRAMES = 10                   # frames reported in /api/health
# Always-on low-rate CPU sampler of the loop thread (busy-time attribution, not just stalls).
LOOP_CPU_SAMPLE_HZ = 100                     # stack samples per second of process USER CPU time
LOOP_CPU_TICK_SECONDS = 1.0                  # loop-side thread-CPU-clock tick cadence
LOOP_CPU_MAX_DISTINCT_KEYS = 300             # cap per attribution table (min-eviction)
LOOP_CPU_TOP_N = 12                          # entries per top list in /api/health
LOOP_CPU_BUCKET_SECONDS = 60.0               # rolling window bucket width
LOOP_CPU_WINDOW_BUCKETS = 15                 # buckets in the rolling window (15 min)
LOOP_CPU_LOG_INTERVAL_SECONDS = 600.0        # one INFO summary line per this interval
LOOP_CPU_LOG_TOP_N = 5                       # inclusive app functions in the INFO line
BOT_CYCLE_STALE_INTERVAL_MULTIPLIER = 5   # stale when last cycle older than N x check interval
BOT_CYCLE_STALE_WARN_THROTTLE_SECONDS = 300
NEW_PAIR_SCAN_TIMEOUT_SECONDS = 600

# Bot-task wall-clock budget pieces. The flat 300s bot timeout falsely
# cancelled wide bots at low pair concurrency (a legitimate cycle can be
# many 120s pair waves); compute_bot_task_timeout() sizes the budget from
# the bot's real slice-bounded workload instead.
BOT_TASK_SETUP_TIMEOUT_SECONDS = 120  # bot fetch, exchange client, pre-pair DB work
BOT_TASK_TIMEOUT_MIN_SECONDS = 300    # never below the historical flat budget
BOT_TASK_TIMEOUT_MAX_SECONDS = 1800   # hard ceiling — hang guard of last resort


def compute_bot_task_timeout(
    pair_count: int,
    max_concurrent_deals: int,
    pair_concurrency: int,
    open_position_pair_count: int | None = None,
) -> int:
    """Wall-clock budget (seconds) for one bot monitoring cycle.

    Pairs actually processed per cycle are bounded by the fair slice:
    open-position pairs + BOT_PAIR_SLICE_MAX new. In normal operation the
    open-position count is ≤ max_concurrent_deals, but live config can be
    lowered below existing positions, so callers that know the live open-pair
    count should pass it.
    The pair semaphore is per-bot, so waves contend only with this bot's own
    pairs. Each wave worst-cases at PAIR_TASK_TIMEOUT_SECONDS plus the max
    inter-pair delay.
    """
    import math

    open_pair_bound = max(0, max_concurrent_deals)
    if open_position_pair_count is not None:
        open_pair_bound = max(open_pair_bound, max(0, open_position_pair_count))
    pairs_bound = min(max(0, pair_count), open_pair_bound + BOT_PAIR_SLICE_MAX)
    waves = math.ceil(max(1, pairs_bound) / max(1, pair_concurrency))
    budget = (
        BOT_TASK_SETUP_TIMEOUT_SECONDS
        + waves * (PAIR_TASK_TIMEOUT_SECONDS + PAIR_PROCESSING_DELAY_SECONDS_MAX)
        + 60
    )
    return max(BOT_TASK_TIMEOUT_MIN_SECONDS, min(int(budget), BOT_TASK_TIMEOUT_MAX_SECONDS))


def _resource_headroom_t() -> float:
    """Return free-resource factor t in (0, 1) from available RAM sigmoid.

    Same curve as compute_dynamic_concurrency: low free RAM → small t,
    high free RAM → t near 1. Returns 0.0 if psutil is unavailable (safe).
    """
    import math

    try:
        import psutil
        mem = psutil.virtual_memory()
        available_mb = mem.available / (1024 * 1024)
        total_mb = mem.total / (1024 * 1024)
    except Exception:
        return 0.0

    if total_mb <= 0:
        return 0.0
    # Midpoint at 20% of total RAM — scales naturally with hardware size
    x0 = total_mb * 0.20
    k = 10.0 / total_mb  # one "unit" = 10% of total RAM
    return 1.0 / (1.0 + math.exp(-k * (available_mb - x0)))


def compute_pair_processing_delay() -> float:
    """Seconds to sleep between pair tasks, scaled to free RAM.

    High headroom → closer to PAIR_PROCESSING_DELAY_SECONDS_MIN so multi-pair
    bots finish cycles faster. Low headroom → MAX so the API/event loop stays
    responsive (original t2.micro-era behavior).
    """
    t = _resource_headroom_t()
    span = PAIR_PROCESSING_DELAY_SECONDS_MAX - PAIR_PROCESSING_DELAY_SECONDS_MIN
    return PAIR_PROCESSING_DELAY_SECONDS_MAX - t * span


def compute_dynamic_concurrency() -> tuple[int, int]:
    """Return (bot_concurrency, pair_concurrency) scaled to available RAM.

    Carrying capacities (the sigmoid's plateau) are derived from the DB pool
    budget via server_resources.ResourcePlan, so they automatically scale
    when hardware is upgraded. The sigmoid maps current available RAM to a
    value in [0, 1] and then scales to [1, max]:

      t = sigmoid(k * (available_mb - midpoint))

    Sigmoid shape (relative to total RAM):
      ≤10% free  →  t ≈ 0.13  →  near-minimum concurrency
       20% free  →  t ≈ 0.50  →  half capacity
       40% free  →  t ≈ 0.84  →  near-maximum concurrency
       60%+ free →  t ≈ 0.93+ →  plateau at carrying capacity

    The midpoint scales with total RAM so the curve stays meaningful on
    both a t2.micro (1 GB) and a larger server (8+ GB).
    """
    from app.server_resources import get_resource_plan
    plan = get_resource_plan()
    t = _resource_headroom_t()
    if t <= 0.0:
        return 1, 1  # psutil failure / unknown: safe minimum

    bot = max(1, round(1 + t * (plan.bot_concurrency_max - 1)))
    pair = max(1, round(t * plan.pair_concurrency_max))
    return bot, pair
