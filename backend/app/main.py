import asyncio
from app.utils.timeutil import utcnow, utcfromtimestamp
import concurrent.futures
import logging
import time
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from redis.exceptions import RedisError
from starlette.datastructures import MutableHeaders
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

from app.middleware.public_rate_limit import PublicEndpointRateLimiter
from app.middleware.intrusion_detect import IntrusionDetector
from app.middleware.request_id import RequestIdMiddleware
from app.logging_config import configure_logging
from app.config import settings
from app.utils.resource_paths import get_backend_root, get_frontend_dist_path
from app.database import init_db
from app.monitor.multi_bot_monitor import MultiBotMonitor
from app.performance_metrics import record_server_timing
from app.position_routers import perps_router
from app.position_routers import untradable_positions_router
from app.accounts_routers import account_value_router  # Account value history tracking
from app.accounts_routers import account_sharing_router  # Account co-management & invitations
from app.accounts_routers import accounts_query_router  # Multi-account queries (GET)
from app.accounts_routers import accounts_mutation_router  # Multi-account mutations (POST/PUT/DELETE)
from app.accounts_routers import blacklist_liquidation_router  # Blacklist auto-liquidation toggle
from app.routers import ai_cost_router  # AI usage/cost summary (Phase F)
from app.routers import ai_credentials_router  # Per-user AI provider keys
from app.routers import auth_router  # User authentication
from app.routers import coin_icons_router  # Proxied coin icons to avoid CORS
from app.routers import paper_trading_router  # Paper trading account management
from app.routers import seasonality_router  # Seasonality-based bot management
from app.routers import sources_router  # Content source subscriptions
from app.routers import trading_router  # Manual trading operations
from app.accounts_routers import account_router
from app.news_routers import news_router
from app.routers import (
    blacklist_router,
    market_data_router,
    positions_router,
    settings_router,
    strategies_router,
    system_router,
)
from app.routers.order_history import router as order_history_router
from app.routers.templates import router as templates_router
from app.routers import admin_router  # RBAC admin management
from app.routers import prop_guard_router
from app.reports_routers import goals_router  # Reporting goals (CRUD)
from app.reports_routers import schedules_router  # Report schedules (CRUD)
from app.reports_routers import history_router  # Generated reports (history)
from app.routers import reports_generation_router  # Reporting & goals (generation)
from app.routers import transfers_router  # Deposit/withdrawal tracking
from app.routers import friends_router  # Friends & social
from app.routers import game_history_router  # Game history & privacy
from app.routers import tournament_router  # Multiplayer tournaments
from app.routers import display_name_router  # Display name management
from app.routers import donations_router  # Donation tracking and goals
from app.routers import sessions_router  # Session management for multiplayer
from app.routers import chat_router  # Chat (DMs, groups, channels)
from app.routers import webhook_router  # TradingView webhook integration
from app.routers import telegram_router  # Telegram notifications & commands
from app.routers import backtesting_router  # Strategy backtesting
from app.routers import automation_router  # Automation rules
from app.routers import alert_rules_router  # Configurable risk-alert rules
from app.routers.bots import router as bots_router
from app.routers.system_router import (
    build_changelog_cache,
    get_git_version_cached,
    get_latest_git_tag_cached,
    set_trading_pair_monitor,
)
from app.services.monitors.delisted_pair_monitor import trading_pair_monitor
from app.services.monitors.perps_monitor import PerpsMonitor
from app.services.position_coin_audit import (
    start_position_coin_audit_monitor,
    stop_position_coin_audit_monitor,
)
from app.services.monitors.prop_guard_monitor import start_prop_guard_monitor, stop_prop_guard_monitor
from app.services.speculative.speculative_calibration_monitor import (
    start_speculative_calibration_monitor,
    stop_speculative_calibration_monitor,
)
from app.startup_tasks import (
    _wire_event_bus_subscribers,
    run_limit_order_monitor,
    run_missing_order_detector,
    run_order_reconciliation_monitor,
)
from app.static_cache import CachedStaticFiles, HTML_CACHE_CONTROL, resolve_safe_static_path
from app.services.shutdown_manager import shutdown_manager
from app.services.trading_leader import TradingLeaderLease
from app.market_stream.lifecycle import start_market_stream, stop_market_stream
from app.services.brand_service import get_brand
from app.services.websocket_manager import ws_manager

logger = logging.getLogger(__name__)

# P2b logging slice 1: LOG_LEVEL/LOG_FORMAT env knobs (INFO/text defaults).
# Runs at import so laptop, tests, and uvicorn workers all share the setup.
configure_logging()

_brand = get_brand()


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    # startup_event/shutdown_event are defined later in this module; the
    # forward references resolve at startup time, after the module is loaded.
    try:
        await startup_event()
    except BaseException:
        try:
            await shutdown_event()
        except BaseException:
            logger.exception("Application cleanup failed after startup error")
        raise
    try:
        yield
    finally:
        await shutdown_event()


app = FastAPI(
    title=f"{_brand['shortName']} Trading Platform",
    docs_url=None, redoc_url=None, openapi_url=None,
    lifespan=_lifespan,
)

# TTS thread pool — created at module level (no async dependency) so it is
# available in tests without triggering startup_event(). max_workers=2 keeps
# memory bounded on t2.micro; edge_tts itself is already async.
app.state.tts_executor = concurrent.futures.ThreadPoolExecutor(
    max_workers=2, thread_name_prefix="tts-worker"
)

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.get_cors_origins_list(),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "PATCH"],
    allow_headers=["Content-Type", "Authorization"],
)


# Security headers middleware
# Shared with the unhandled-exception handler so 500s get the same headers.
# Note: CSP, HSTS and Permissions-Policy are owned by nginx (tradebot.conf)
# — do NOT set them here. nginx is the only Permissions-Policy setter present
# on every path (static files, the /ws handshake, and API routes served by
# the Rust backend, whose middleware sets no headers); setting it here as
# well duplicated the header on proxied API responses.
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
}


class SecurityHeadersMiddleware:
    """Pure ASGI middleware that attaches security headers on every response.

    Paired with ``unhandled_exception_handler`` so 500s also get headers
    (Starlette's ServerErrorMiddleware sits outside user middleware and would
    otherwise emit a bare 500).
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for key, value in SECURITY_HEADERS.items():
                    headers[key] = value
            await send(message)

        await self.app(scope, receive, send_with_headers)


class ServerTimingMiddleware(BaseHTTPMiddleware):
    """Expose application processing time to browser performance tooling."""

    async def dispatch(self, request: Request, call_next):
        started = time.perf_counter()
        response: Response = await call_next(request)
        duration_ms = (time.perf_counter() - started) * 1000
        response.headers["Server-Timing"] = f"app;dur={duration_ms:.1f}"
        route = request.scope.get("route")
        route_path = getattr(route, "path", "/unmatched")
        record_server_timing(request.method, route_path, duration_ms)
        return response


app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(ServerTimingMiddleware)
app.add_middleware(PublicEndpointRateLimiter)
app.add_middleware(IntrusionDetector)
# Request-id/trace scope sits outside the inspecting middleware so their
# logs carry the trace, but inside GZip (added last) which only compresses.
app.add_middleware(RequestIdMiddleware)
# Outermost middleware (added last) so it compresses the final response body,
# including headers set by everything above. 1KB floor skips compressing
# tiny responses where gzip's own overhead isn't worth it.
app.add_middleware(GZipMiddleware, minimum_size=1000)


# Global exception handler for domain exceptions raised by service layer
from app.exceptions import AppError  # noqa: E402


@app.exception_handler(AppError)
async def app_error_handler(request: Request, exc: AppError):
    headers = dict(SECURITY_HEADERS)
    if hasattr(exc, "retry_after") and exc.retry_after is not None:
        headers["Retry-After"] = str(exc.retry_after)
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.message}, headers=headers)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """Ensure unhandled 500s still carry security headers and a safe body."""
    logging.getLogger(__name__).exception(
        "Unhandled exception on %s %s", request.method, request.url.path,
    )
    return JSONResponse(
        status_code=500,
        content={"detail": "An internal error occurred"},
        headers=dict(SECURITY_HEADERS),
    )


# Multi-bot monitor - monitors all active bots with their strategies
# Each bot gets its exchange client from its associated account in the database
# Monitor loop runs every 10s to check if any bots need processing
price_monitor = MultiBotMonitor(interval_seconds=10)

# Register trading pair monitor with system_router for admin-triggered force-refresh
set_trading_pair_monitor(trading_pair_monitor)

# Perpetual futures position monitor - syncs open perps positions with exchange
perps_monitor = PerpsMonitor(interval_seconds=60)

# Background task handles — main loop tasks
# (secondary loop tasks are managed by stop_secondary_loop())
limit_order_monitor_task = None
order_reconciliation_monitor_task = None
missing_order_detector_task = None
loop_lag_sampler_task = None
loop_stall_watchdog_task = None
loop_cpu_sampler_task = None
gc_tuning_task = None
# Once-a-minute public-request health line (T-prod-stall-fix-v3, additive
# logging only). Managed via start/stop helpers below so tests can drive
# the lifecycle without booting the app.
public_request_health_task = None


def start_public_request_health_probe() -> "asyncio.Task":
    """Start the minute health line on this loop; idempotent while running."""
    global public_request_health_task
    from app.coinbase_api.public_request_health import public_request_health_probe

    if public_request_health_task is None or public_request_health_task.done():
        public_request_health_task = asyncio.create_task(public_request_health_probe())
    return public_request_health_task


def _start_health_probes() -> None:
    """Start the loop-health samplers on the main loop (Tier 1).

    Extracted from startup_event to honor the function-size cap. The
    public-request probe is additive logging only (T-prod-stall-fix-v3).
    """
    global loop_lag_sampler_task, loop_stall_watchdog_task, loop_cpu_sampler_task, gc_tuning_task
    from app.services.loop_health import lag_sampler
    loop_lag_sampler_task = asyncio.create_task(lag_sampler.run())
    if settings.loop_stall_watchdog_enabled:
        from app.services.loop_health import stall_watchdog
        loop_stall_watchdog_task = asyncio.create_task(stall_watchdog.run())
    if settings.loop_cpu_sampler_enabled:
        from app.services.loop_health import cpu_sampler
        loop_cpu_sampler_task = asyncio.create_task(cpu_sampler.run())
    if settings.gc_tuning_enabled:
        from app.services.gc_tuning import gc_tuner
        gc_tuning_task = asyncio.create_task(gc_tuner.run())
    start_public_request_health_probe()


def override_get_price_monitor():
    return price_monitor


# Routers that only make sense with more than one real user on the instance
# (friends, chat, games, account sharing) -- excluded from the compiled
# binary distribution's single-person local trading tool via
# single_user_mode. See docs/PRPs/executable-licensing.md's "Product Scope
# Decision" section.
MULTI_USER_ONLY_ROUTERS = [
    (account_sharing_router.router, "account_sharing_router"),
    (friends_router.router, "friends_router"),
    (friends_router.search_router, "friends_router.search_router"),
    (game_history_router.router, "game_history_router"),
    (tournament_router.router, "tournament_router"),
    (sessions_router.router, "sessions_router"),
    (chat_router.router, "chat_router"),
]


def register_multi_user_only_routers(fastapi_app: FastAPI, single_user_mode: bool) -> None:
    if single_user_mode:
        return
    for router, _name in MULTI_USER_ONLY_ROUTERS:
        fastapi_app.include_router(router)


# Include all routers
app.include_router(auth_router.router)  # Authentication (login, register, etc.)
app.include_router(bots_router)  # Existing routers
app.include_router(order_history_router)
app.include_router(templates_router)
app.include_router(positions_router.router)  # New routers
app.include_router(untradable_positions_router.router)  # Python-only path outside Rust positions routes
app.include_router(account_router.router)
app.include_router(accounts_query_router.router)  # Multi-account queries (GET)
app.include_router(accounts_mutation_router.router)  # Multi-account mutations (POST/PUT/DELETE)
app.include_router(blacklist_liquidation_router.router)  # Blacklist auto-liquidation toggle
app.include_router(market_data_router.router)
app.include_router(settings_router.router)
app.include_router(system_router.router)
app.include_router(strategies_router.router)  # Trading strategy definitions
app.include_router(blacklist_router.router)
app.include_router(news_router.router)  # Crypto news with 24h caching
app.include_router(sources_router.router)  # Content source subscriptions
app.include_router(ai_credentials_router.router)  # Per-user AI provider keys
app.include_router(ai_cost_router.router)  # AI usage/cost summary (Phase F)
app.include_router(coin_icons_router.router)  # Proxied coin icons to avoid CORS
app.include_router(paper_trading_router.router)  # Paper trading account management
app.include_router(account_value_router.router)  # Account value history tracking
app.include_router(trading_router.router)  # Manual trading operations
app.include_router(seasonality_router.router)  # Seasonality-based bot management
app.include_router(perps_router.router)  # Perpetual futures (INTX) management

app.include_router(admin_router.router)  # RBAC admin management
app.include_router(prop_guard_router.router)  # PropGuard safety monitoring
# Order matters: generation router has specific string routes like
# /expense-categories that must match before reports_crud_router's
# /{report_id} int-catchall (see TestReportsRouteOrdering).
app.include_router(reports_generation_router.router)  # Reporting & goals (generation)
app.include_router(goals_router.router)  # Reporting goals (CRUD)
app.include_router(schedules_router.router)  # Report schedules (CRUD)
app.include_router(history_router.router)  # Generated reports (history)
app.include_router(transfers_router.router)  # Deposit/withdrawal tracking
app.include_router(display_name_router.router)  # Display name management
app.include_router(donations_router.router)  # Donation tracking and goals
register_multi_user_only_routers(app, settings.single_user_mode)
app.include_router(webhook_router.router)  # TradingView webhooks (no JWT auth)
app.include_router(telegram_router.router)  # Telegram notifications & commands
app.include_router(backtesting_router.router)  # Strategy backtesting
app.include_router(automation_router.router)  # Automation rules
app.include_router(alert_rules_router.router)  # Configurable risk-alert rules

# Mount static files for cached news images
# Images are stored in backend/static/news_images/ and served at /static/news_images/
static_dir = get_backend_root() / "static"
static_dir.mkdir(exist_ok=True)
app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")


# Startup/Shutdown handlers — wired via the _lifespan context above
# (@app.on_event is deprecated in FastAPI)
async def startup_event():
    global limit_order_monitor_task, order_reconciliation_monitor_task
    global missing_order_detector_task

    logger.info("========================================")
    logger.info("FastAPI startup event triggered")
    from app.services import tts_fallback  # noqa: PLC0415
    if not tts_fallback.fallback_available():
        logger.warning(
            "TTS fallback model files missing in %s — if edge-tts is blocked, read-aloud "
            "returns 503. Run scripts/fetch_tts_fallback_model.py", tts_fallback.model_dir(),
        )

    # Security: Refuse to start with default JWT secret
    if settings.jwt_secret_key == "jwt-secret-key-change-in-production" or not settings.jwt_secret_key:
        logger.critical("SECURITY: JWT_SECRET_KEY is not set or still has default value!")
        logger.critical("SECURITY: Run setup.py to generate a secure JWT secret, or set JWT_SECRET_KEY in .env")
        raise RuntimeError("JWT_SECRET_KEY must be set to a secure value before starting the application")

    # Warn if email/URL config is empty (non-fatal — only needed for email features)
    email_provider = (settings.email_provider or "").lower()
    if email_provider == "none":
        logger.warning("EMAIL_PROVIDER=none — email features (verification, MFA, reports) are disabled")
    elif email_provider == "smtp":
        if not settings.smtp_host or not settings.email_from_email:
            logger.warning("SMTP email is selected but SMTP_HOST or EMAIL_FROM_EMAIL is missing")
    elif not (settings.ses_sender_email or settings.email_from_email):
        logger.warning("SES_SENDER_EMAIL is not set — email features (verification, MFA) will not work")
    if not settings.frontend_url:
        logger.warning("FRONTEND_URL is not set — email links will be broken")

    # VACUUM before init_db() — needs exclusive access (SQLite only)
    if not settings.is_postgres:
        try:
            import sqlite3
            db_path = settings.database_url.replace("sqlite+aiosqlite:///", "")
            conn = sqlite3.connect(db_path, isolation_level=None)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("VACUUM")
            conn.close()
            logger.info("Database VACUUM completed successfully")
        except Exception as e:
            logger.warning(f"Database VACUUM failed (non-fatal): {e}")

    # ── Redis ─────────────────────────────────────────────────────────────────
    from app.redis_client import init_redis
    await init_redis()

    # Opt the main loop into the shared pool (closed in shutdown_event).
    from app.coinbase_api.public_market_data import register_public_market_data_loop
    register_public_market_data_loop()

    # Swap ServiceRegistry to Redis-backed implementations
    import app.registry as _reg
    from app.auth_routers.rate_limit_backend import RedisRateLimitBackend
    from app.services.broadcast_backend import RedisBroadcast
    from app.services.credentials_provider import credentials_provider as _creds
    from app.event_bus import event_bus as _eb
    from app.registry import ServiceRegistry
    _redis_rl = RedisRateLimitBackend()
    _redis_bc = RedisBroadcast()
    _reg._default_registry = ServiceRegistry(
        event_bus=_eb,
        broadcast=_redis_bc,
        rate_limiter=_redis_rl,
        credentials=_creds,
    )
    # Also swap the module-level singleton so rate_limiters.py picks up Redis
    import app.auth_routers.rate_limit_backend as _rlb_module
    _rlb_module.rate_limit_backend = _redis_rl
    # Swap the proxy's delegate IN PLACE (not a rebind) so every module that
    # imported the proxy — including the trader process's buy/sell executors —
    # routes through Redis. A rebind would leave their import-time references on
    # the old in-process backend, silently dropping order-fill events in split mode.
    import app.services.broadcast_backend as _bb_module
    _bb_module.broadcast_backend.set_backend(_redis_bc)
    logger.info("ServiceRegistry + singletons: Redis backends active (RedisBroadcast, RedisRateLimitBackend)")

    # Start Redis pub/sub subscriber task for WebSocket fan-out
    import asyncio as _asyncio
    from app.services.broadcast_backend import route_redis_message
    from app.services.websocket_manager import ws_manager as _ws_manager
    from app.redis_client import get_redis as _get_redis

    async def _redis_subscriber():
        redis = await _get_redis()
        pubsub = redis.pubsub()
        await pubsub.psubscribe("ws:*")
        logger.info("Redis pub/sub subscriber started — listening on ws:*")
        try:
            async for msg in pubsub.listen():
                if msg["type"] not in ("pmessage", "message"):
                    continue
                channel = msg.get("channel") or msg.get("pattern", "")
                await route_redis_message(channel, msg["data"], _ws_manager)
        finally:
            # Release the dedicated pub/sub connection on shutdown so it isn't
            # left dangling when the task is cancelled.
            await pubsub.aclose()

    _sub_task = _asyncio.create_task(_redis_subscriber())
    app.state.redis_subscriber_task = _sub_task

    logger.info("Initializing database...")
    await init_db()
    logger.info("Database initialized successfully")

    app.state.trading_started = False
    app.state.scheduler_started = False
    app.state.trading_leader_lease = None
    app.state.market_stream_supervisor = None
    previous_invalidation_publisher = getattr(app.state, "stream_subscription_invalidation_publisher", None)
    if previous_invalidation_publisher is not None:
        previous_invalidation_publisher.close()
    app.state.stream_subscription_invalidation_publisher = None

    if settings.stream_market_data_enabled:
        from app.market_stream.invalidation import StreamSubscriptionInvalidationPublisher
        invalidation_redis = await _get_redis()
        invalidation_publisher = StreamSubscriptionInvalidationPublisher(invalidation_redis)
        invalidation_publisher.install()
        app.state.stream_subscription_invalidation_publisher = invalidation_publisher

    if settings.process_role == "web":
        logger.info("PROCESS_ROLE=web — trading monitors and trading scheduler jobs are disabled")
        logger.info("Building changelog cache...")
        build_changelog_cache()
        get_git_version_cached()
        get_latest_git_tag_cached()
        from app.monitor.scheduler import scheduler, register_jobs
        register_jobs(utcnow(), scheduler=scheduler, process_role=settings.process_role)
        scheduler.start()
        app.state.scheduler_started = True
        _wire_event_bus_subscribers()
        logger.info("Web-only startup complete — content scheduler active")
        return

    trading_redis = await _get_redis()
    sync_trading_redis = TradingLeaderLease.create_sync_client(settings.redis_url)
    trading_leader_lease = TradingLeaderLease(trading_redis, sync_redis=sync_trading_redis)
    await trading_leader_lease.acquire()
    app.state.trading_leader_lease = trading_leader_lease
    app.state.trading_started = True
    logger.info("PROCESS_ROLE=%s — exclusive trading leadership active", settings.process_role)

    try:
        await start_market_stream(app, settings, trading_redis, rest_monitor=price_monitor)
    except BaseException:
        await trading_leader_lease.release()
        app.state.trading_leader_lease = None
        app.state.trading_started = False
        invalidation_publisher = getattr(app.state, "stream_subscription_invalidation_publisher", None)
        if invalidation_publisher is not None:
            invalidation_publisher.close()
            app.state.stream_subscription_invalidation_publisher = None
        raise

    # ── TIER 1: Start on main event loop (real-time trading) ─────────────────
    logger.info("Starting Tier 1 monitors (main event loop)...")

    logger.info("Starting multi-bot monitor...")
    await price_monitor.start_async()
    logger.info("Multi-bot monitor started - bot monitoring active")

    _start_health_probes()

    logger.info("Starting limit order monitor...")
    limit_order_monitor_task = asyncio.create_task(run_limit_order_monitor())
    logger.info("Limit order monitor started - checking every 10 seconds")

    logger.info("Starting order reconciliation monitor...")
    order_reconciliation_monitor_task = asyncio.create_task(run_order_reconciliation_monitor())
    logger.info("Order reconciliation monitor started - auto-fixing orphaned positions every 60 seconds")

    logger.info("Starting missing order detector...")
    missing_order_detector_task = asyncio.create_task(run_missing_order_detector())
    logger.info("Missing order detector started - checking for unrecorded orders every 5 minutes")

    logger.info("Starting perps position monitor...")
    await perps_monitor.start()
    logger.info("Perps monitor started - syncing futures positions every 60s")

    logger.info("Starting PropGuard safety monitor...")
    await start_prop_guard_monitor()
    logger.info("PropGuard monitor started - checking prop firm drawdowns every 30s")

    logger.info("Starting speculative calibration alert monitor...")
    await start_speculative_calibration_monitor()
    logger.info("Speculative calibration monitor started - daily per-user check with 30-day cooldown")

    logger.info("Starting position coin coverage audit monitor...")
    await start_position_coin_audit_monitor()
    logger.info("Position coin audit monitor started - hourly real-account sellability check")

    logger.info("Building changelog cache...")
    build_changelog_cache()
    # Absorb local git subprocesses during startup so the first browser request
    # receives the same fast path as every subsequent hard refresh.
    get_git_version_cached()
    get_latest_git_tag_cached()
    logger.info("Changelog cache built")

    logger.info("Tier 1 monitors started")

    # ── APScheduler: Tier 2 & 3 background jobs ───────────────────────────────
    from app.monitor.scheduler import scheduler, register_jobs
    startup_time = utcnow()
    register_jobs(startup_time, process_role=settings.process_role)
    scheduler.start()
    app.state.scheduler_started = True
    logger.info(f"APScheduler started — {len(scheduler.get_jobs())} jobs registered")

    logger.info("TTS thread pool ready (max_workers=2)")

    # ── Event bus: wire subscribers ───────────────────────────────────────────
    _wire_event_bus_subscribers()

    logger.info("Startup complete!")
    logger.info("========================================")


async def _cancel_task(task: Optional[asyncio.Task]) -> None:
    """Cancel a background task and await its completion.

    Cancelling a task that is blocked inside a Redis read — notably the pub/sub
    subscriber parked in ``pubsub.listen()`` — does not surface as a plain
    CancelledError: redis-py wraps the cancellation and re-raises it as a
    ``RedisError`` (usually TimeoutError/ConnectionError). Without tolerating
    that here, the exception escaped ``shutdown_event`` and the lifespan logged
    "Application shutdown failed. Exiting." Treat it as a clean stop — we are
    tearing the task down on purpose.
    """
    if task is None:
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    except RedisError as exc:
        logger.debug(
            "Task raised %s during cancellation (expected for Redis-blocked tasks)",
            type(exc).__name__,
        )


async def stop_public_request_health_probe() -> None:
    """Cancel the minute health line task (shutdown path) and clear it."""
    global public_request_health_task
    await _cancel_task(public_request_health_task)
    public_request_health_task = None


async def shutdown_event():
    logger.info("🛑 Shutting down - waiting for in-flight orders...")

    trading_started = getattr(app.state, "trading_started", False)

    # Wait for any in-flight orders to complete (up to 60 seconds)
    if trading_started:
        shutdown_result = await shutdown_manager.prepare_shutdown(timeout=60.0)
        if shutdown_result["ready"]:
            logger.info(f"✅ {shutdown_result['message']}")
        else:
            logger.warning(f"⚠️ {shutdown_result['message']}")

    # ── Stop APScheduler (Tier 2/3 jobs) ─────────────────────────────────────
    if getattr(app.state, "scheduler_started", False):
        logger.info("🛑 Stopping APScheduler...")
        from app.monitor.scheduler import scheduler
        scheduler.shutdown(wait=False)
        app.state.scheduler_started = False
        logger.info("🛑 APScheduler stopped")

    # ── Stop main loop monitors ───────────────────────────────────────────────
    logger.info("🛑 Stopping main loop monitors...")

    if trading_started:
        for monitor in [price_monitor, perps_monitor]:
            if monitor:
                await monitor.stop()

        logger.info("🛑 Stopping PropGuard monitor...")
        await stop_prop_guard_monitor()

        logger.info("🛑 Stopping speculative calibration monitor...")
        await stop_speculative_calibration_monitor()

        logger.info("🛑 Stopping position coin audit monitor...")
        await stop_position_coin_audit_monitor()

        # Cancel main loop asyncio tasks
        for task in [
            limit_order_monitor_task, order_reconciliation_monitor_task,
            missing_order_detector_task, loop_lag_sampler_task,
            loop_stall_watchdog_task, loop_cpu_sampler_task, gc_tuning_task,
        ]:
            await _cancel_task(task)

        # Stop the once-a-minute public-request health line (additive logging).
        await stop_public_request_health_probe()

    # Close all cached exchange clients (releases httpx connections etc.)
    from app.services.exchange_service import clear_exchange_client_cache
    clear_exchange_client_cache()

    # Close the shared market-metrics aiohttp session (else it outlives the
    # process and warns "Unclosed client session" at interpreter teardown).
    from app.services.market_metrics_service import close_shared_session
    await close_shared_session()

    # The stream is leader-owned and publishes through Redis, so stop it before
    # releasing the trading fence or closing the shared Redis pool.
    await stop_market_stream(app)

    from app.coinbase_api.public_market_data import close_public_market_data_clients
    await close_public_market_data_clients()

    invalidation_publisher = getattr(app.state, "stream_subscription_invalidation_publisher", None)
    if invalidation_publisher is not None:
        invalidation_publisher.close()
        app.state.stream_subscription_invalidation_publisher = None

    trading_leader_lease = getattr(app.state, "trading_leader_lease", None)
    if trading_leader_lease is not None:
        await trading_leader_lease.release()
        app.state.trading_leader_lease = None
        app.state.trading_started = False

    # Shut down TTS thread pool — wait for any in-flight file I/O to complete
    if hasattr(app.state, "tts_executor"):
        app.state.tts_executor.shutdown(wait=True)
        logger.info("TTS thread pool shut down")

    # ── Redis cleanup ─────────────────────────────────────────────────────────
    if hasattr(app.state, "redis_subscriber_task"):
        await _cancel_task(app.state.redis_subscriber_task)
        logger.info("Redis pub/sub subscriber task cancelled")

    from app.redis_client import close_redis
    await close_redis()

    logger.info("🛑 Monitors stopped - shutdown complete")


# WebSocket for real-time updates (order fill notifications)
@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket, token: str = None):
    # Reject cross-origin handshakes before doing any auth work — same
    # allow-list CORS uses, since a browser always sends Origin on a WS
    # upgrade. Stops a malicious page on another origin from opening a
    # cookie/credential-backed connection via a victim's browser.
    from app.services.websocket_manager import is_allowed_ws_origin

    origin = websocket.headers.get("origin")
    if not is_allowed_ws_origin(origin, settings.get_cors_origins_list()):
        logger.warning("WebSocket rejected: disallowed Origin %r", origin)
        await websocket.close(code=4003, reason="Origin not allowed")
        return

    # Validate JWT token before accepting WebSocket connection
    if not token:
        await websocket.close(code=4001, reason="Authentication required")
        return

    try:
        from app.database import async_session_maker
        from app.auth.dependencies import (
            check_token_revocation, decode_token, get_user_by_id,
        )

        payload = decode_token(token)
        if payload.get("type") != "access":
            await websocket.close(code=4001, reason="Invalid token type")
            return

        user_id = int(payload.get("sub"))
        async with async_session_maker() as db:
            # Check token revocation (JTI + bulk)
            await check_token_revocation(payload, db)

            user = await get_user_by_id(db, user_id)
            if not user or not user.is_active:
                await websocket.close(code=4001, reason="Invalid user")
                return

            # Check bulk revocation (password change)
            iat = payload.get("iat")
            if user.tokens_valid_after and iat:
                token_issued = utcfromtimestamp(iat)
                if token_issued < user.tokens_valid_after:
                    await websocket.close(code=4001, reason="Session expired")
                    return

            # Extract user permissions for game room RBAC
            from app.auth.dependencies import _get_user_permissions
            user_permissions = _get_user_permissions(user)
            display_name = user.display_name or f"Player {user_id}"
    except Exception:
        # Log the cause (token decode/DB/revocation errors) so auth failures are
        # diagnosable; the token itself is a secret and is deliberately not logged.
        logger.warning("WebSocket authentication failed", exc_info=True)
        await websocket.close(code=4001, reason="Authentication failed")
        return

    from app.services.websocket_manager import MAX_MESSAGE_SIZE, RECEIVE_TIMEOUT_SECONDS
    import json as _json

    connected = await ws_manager.connect(websocket, user_id)
    if not connected:
        return  # rejected — too many connections (4008 already sent)

    # Notify friends and admin that this user came online (only on first connection)
    if ws_manager._count_user_connections(user_id) == 1:
        try:
            from app.services.friend_notifications import (
                broadcast_friend_online, broadcast_user_presence,
            )
            async with async_session_maker() as notify_db:
                await broadcast_friend_online(ws_manager, notify_db, user_id)
                await broadcast_user_presence(ws_manager, notify_db, user_id, True)
        except Exception as e:
            logger.debug(f"Friend online notification failed: {e}")

    try:
        while True:
            # Receive with timeout so idle connections get cleaned up
            try:
                data = await asyncio.wait_for(
                    websocket.receive_text(),
                    timeout=RECEIVE_TIMEOUT_SECONDS,
                )
            except asyncio.TimeoutError:
                await websocket.close(code=4010, reason="Idle timeout")
                break

            # Enforce per-connection message rate limit (independent of the
            # size check below, which only bounds a single message)
            if not ws_manager.check_message_rate(websocket):
                logger.warning(f"WebSocket rate limit exceeded for user {user_id}")
                await websocket.close(code=4029, reason="Rate limit exceeded")
                break

            # Enforce message size limit
            if len(data) > MAX_MESSAGE_SIZE:
                msg_type = "unknown"
                try:
                    msg_type = _json.loads(data).get("type", "unknown")
                except (ValueError, TypeError, AttributeError):
                    pass
                logger.warning(
                    f"WebSocket message too large from user {user_id}: "
                    f"{len(data)} bytes (limit {MAX_MESSAGE_SIZE}), type={msg_type}"
                )
                await websocket.close(code=4009, reason="Message too large")
                break

            try:
                msg = _json.loads(data)
            except _json.JSONDecodeError:
                await websocket.send_json({"type": "error", "error": "Invalid JSON"})
                continue

            msg_type = msg.get("type", "")

            # Route game messages to game room handler
            if msg_type.startswith("game:"):
                from app.services.chat.game_ws_handler import handle_game_message
                await handle_game_message(
                    ws_manager, websocket, user_id, msg,
                    user_permissions, display_name,
                )
            elif msg_type.startswith("chat:"):
                from app.services.chat.chat_ws_handler import handle_chat_message
                await handle_chat_message(
                    ws_manager, websocket, user_id, msg,
                    user_permissions, display_name,
                )
            else:
                await websocket.send_json({"type": "echo", "message": f"Received: {data}"})
    except WebSocketDisconnect:
        pass
    finally:
        # Notify other players of disconnect (abend — not a forfeit/loss)
        from app.services.chat.game_ws_handler import handle_player_disconnect
        await handle_player_disconnect(ws_manager, user_id)

        # Clean up game room on disconnect — but NOT if game is in progress
        # (disconnected players get a reconnect window before being removed)
        from app.services.chat.game_room_manager import game_room_manager
        room_id = game_room_manager.get_user_room(user_id)
        if room_id:
            room = game_room_manager.get_room(room_id)
            if room:
                if room.status == "playing":
                    # Game in progress — player stays in room as "disconnected"
                    # handle_player_disconnect already marked them; they can rejoin
                    pass
                else:
                    # Waiting/finished — remove normally
                    players_before = set(room.players)
                    is_host = user_id == room.host_user_id
                    game_room_manager.leave_room(room_id, user_id)
                    if is_host:
                        from app.services.broadcast_backend import broadcast_backend as _bc
                        await _bc.send_to_room(
                            players_before - {user_id},
                            {"type": "game:room_closed", "roomId": room_id,
                             "reason": "Host disconnected"},
                        )
                    elif room_id in game_room_manager._rooms:
                        from app.services.broadcast_backend import broadcast_backend as _bc
                        await _bc.send_to_room(
                            room.players,
                            {"type": "game:player_left", "roomId": room_id,
                             "playerId": user_id, "players": list(room.players)},
                        )
        # Opportunistically clean up stale rooms on disconnect
        game_room_manager.cleanup_stale_rooms()

        # Notify admin views that user went offline (only if last connection)
        if ws_manager._count_user_connections(user_id) <= 1:
            try:
                from app.services.friend_notifications import broadcast_user_presence
                async with async_session_maker() as notify_db:
                    await broadcast_user_presence(
                        ws_manager, notify_db, user_id, False
                    )
            except Exception:
                logger.warning("offline presence broadcast failed", exc_info=True)

        await ws_manager.disconnect(websocket)


# ---------------------------------------------------------------------------
# Serve production frontend (built with `vite build` → frontend/dist/)
# Must be AFTER all API routes so /api/* and /ws are matched first.
# ---------------------------------------------------------------------------
_frontend_dist = get_frontend_dist_path()
if _frontend_dist.exists():
    # Serve JS/CSS/image assets — content-hashed, so cached as immutable
    app.mount("/assets", CachedStaticFiles(directory=str(_frontend_dist / "assets")), name="frontend-assets")

    # SPA catch-all: any non-API route returns index.html for client-side routing.
    # no-cache: a stale cached index.html points at chunk hashes deleted by the
    # last rebuild — the app then boots from a 404 and shows a blank screen.
    @app.get("/{full_path:path}")
    async def serve_spa(request: Request, full_path: str):
        # Serve actual files from dist/ if they exist (e.g. favicon, manifest).
        # `full_path` is attacker-controlled (a `:path` converter allows `../`
        # segments), so resolve it and refuse anything that escapes dist/.
        file_path = resolve_safe_static_path(_frontend_dist, full_path)
        if file_path and file_path.is_file():
            return FileResponse(str(file_path), headers={"Cache-Control": HTML_CACHE_CONTROL})
        return FileResponse(str(_frontend_dist / "index.html"), headers={"Cache-Control": HTML_CACHE_CONTROL})
else:
    @app.get("/")
    async def dev_root():
        return {
            "message": "ZenithGrid backend is running. Open the frontend app at http://localhost:5173.",
            "app_url": "http://localhost:5173",
            "api_health": "http://localhost:8100/api/health",
        }


def parse_cli_args(argv: list) -> dict:
    """Parse one-shot bootstrap CLI modes for a compiled binary distribution
    (no flags -> serve normally; --init-db / --create-admin -> run that
    action and exit). The installer (installer/web_server.py) shells out to
    these instead of a venv Python, which a binary distribution doesn't have.
    """
    if not argv:
        return {"mode": "serve"}

    flags = {}
    positional = []
    for arg in argv:
        if arg.startswith("--") and "=" in arg:
            key, _, value = arg.partition("=")
            flags[key] = value
        else:
            positional.append(arg)

    if "--init-db" in positional:
        return {"mode": "init-db"}

    if "--fingerprint" in positional:
        return {"mode": "fingerprint"}

    if "--activate-license" in flags:
        return {"mode": "activate-license", "license_key": flags["--activate-license"]}

    if "--create-admin" in positional:
        email = flags.get("--email")
        password = flags.get("--password")
        if not email:
            raise ValueError("--create-admin requires --email=...")
        if not password:
            raise ValueError("--create-admin requires --password=...")
        return {
            "mode": "create-admin",
            "email": email,
            "password": password,
            "display_name": flags.get("--display-name"),
        }

    unknown = positional[0] if positional else next(iter(flags))
    raise ValueError(f"Unknown argument: {unknown}")


if __name__ == "__main__":
    import sys

    import uvicorn

    args = parse_cli_args(sys.argv[1:])

    if args["mode"] == "init-db":
        asyncio.run(init_db())
        print("Database initialized.")
        sys.exit(0)

    if args["mode"] == "fingerprint":
        from app.licensing import HardwareFingerprintError, get_hardware_fingerprint

        try:
            print(get_hardware_fingerprint())
        except HardwareFingerprintError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)
        sys.exit(0)

    if args["mode"] == "activate-license":
        from app.licensing import (
            LicenseActivationError,
            LicenseInvalidError,
            activate_license,
        )

        try:
            result = activate_license(args["license_key"])
        except (LicenseActivationError, LicenseInvalidError) as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)
        print(f"License activated: plan={result['plan_name']}, expires_at={result['expires_at']}")
        sys.exit(0)

    if args["mode"] == "create-admin":
        from app.database import async_session_maker
        from app.services.admin_bootstrap import create_admin_user

        async def _create():
            async with async_session_maker() as db:
                # return_existing: a rerun of the installer wizard with the
                # same admin email (e.g. after a crash) shouldn't hard-fail --
                # mirrors setup.py's git-clone-install rerun behavior.
                user = await create_admin_user(
                    db, args["email"], args["password"], args["display_name"],
                    if_exists="return_existing",
                )
                print(f"Admin user '{user.email}' ready (id={user.id}).")

        asyncio.run(_create())
        sys.exit(0)

    uvicorn.run(app, host="127.0.0.1", port=8100)
