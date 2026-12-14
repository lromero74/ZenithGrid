"""Route ledger: every Python route, whether Rust serves it, and whether a
parity scenario covers it.

The ledger is generated, never hand-edited:
- Python routes come from introspecting the FastAPI app.
- "rust" comes from probing the Rust server: its fallback marks unrouted
  requests with ``x-zenith-unrouted``.
- "covered" comes from ``@pytest.mark.covers("METHOD /path", ...)`` markers on
  parity tests.

``test_ledger.py`` fails when the committed ``route_ledger.json`` is stale,
when a ported route has no covering scenario, or when a route disappears.
Regenerate after porting: ``pytest parity --write-ledger``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

LEDGER_PATH = Path(__file__).with_name("route_ledger.json")
UNROUTED_HEADER = "x-zenith-unrouted"

# Routes that need a live signed exchange client stay python-side, even if a
# probe suggests otherwise: a shadowed static path can be caught by a
# neighboring capture route (e.g. /api/positions/{position_id} answers for
# /api/positions/page-summary), and the parity sandbox has no network so a
# green run can never prove live behavior for these. Re-porting one requires
# a working Rust exchange client AND removing it from this set.
#
# Routes that need Python-process-local state stay python-side for the same
# reason. GET /api/admin/users and GET /api/friends/online read presence
# from the in-process websocket manager (plus live game-room state), which
# has no Rust counterpart. GET /api/settings reads the in-process settings
# object that POST /api/settings mutates, so a Rust copy would go stale
# after every update. Re-porting requires the state readable from Rust AND
# removing the key from this set.
#
# Routes that generate content from live upstream by definition stay
# python-side too. GET /api/news/article-content scrapes the article URL
# (trafilatura), POST /api/news/tts-sync synthesizes speech (edge-tts),
# and POST /api/news/tts/prepare prefetches it. The parity sandbox blocks
# that network, so green can never prove the miss path — and the Rust
# stubs (503 / 500 / 429 on miss) broke read-aloud in prod on 2026-09-30:
# every uncached article failed instead of scraping/synthesizing.
# Re-porting requires real Rust fetch+generation AND removing the key.
PYTHON_ONLY = {
    # System batch (2026-09-29): routes needing a live signed exchange client
    # stay python-side even when the sandbox answers them deterministically
    # offline (503/empty/zero are coincidental, not the prod contract).
    # Shutdown/pair-monitor routes read in-process singletons (shutdown
    # manager, trading pair monitor) with no Rust counterpart; the portfolio
    # conversion task registry is likewise process-local. PropGuard kill
    # performs a best-effort live liquidation whose result string cannot be
    # reproduced without a client. Re-porting one requires a working Rust
    # exchange client (or shared state) AND removing it from this set.
    "POST /api/account-value/capture",
    "GET /api/account-value/reservations",  # STAY 2026-10-09 (T-cert-account-reads): live balances+budget
    # NOTE (2026-10-01): balances + aggregate-value were re-ported onto the
    # Rust signed exchange client (backend-rs/src/exchange.rs, batch 1 of
    # the signed-client rollout) with parity scenarios in
    # parity/test_exchange_reads.py covering every sandbox-reachable path
    # (auth, 404, keyless 503 / zeroed aggregate, per-account scoping,
    # order-independence). Live-Coinbase success bytes cannot be proven in
    # the sandbox (no outbound network); success shaping is pinned by
    # recorded-response unit tests on both sides instead.
    # (T-rust-account-reads-2 released GET /api/account/portfolio below.)
    "POST /api/account/sell-portfolio-to-base",
    "POST /api/transfers/sync",
    "POST /api/propguard/{account_id}/kill",
    "GET /api/status",
    "GET /api/dashboard",
    "GET /api/system/shutdown-status",
    "POST /api/system/prepare-shutdown",
    "POST /api/system/cancel-shutdown",
    "GET /api/system/pair-monitor/status",
    "POST /api/system/pair-monitor/sync",
    "GET /api/accounts/{account_id}/account-value-summary",  # STAY 2026-10-09 (T-cert-account-reads): live value agg
    "POST /api/accounts/{account_id}/dust-sweep",
    # NOTE (T-rust-signed-reads-a): GET dust-sweep-settings was re-ported onto
    # the Rust signed client (backend-rs/src/routes/dust_sweep.rs) with
    # parity/test_dust_sweep_settings.py covering every sandbox-reachable path.
    # NOTE (2026-09-30): fee-summary was re-ported onto the Rust signed
    # exchange client (backend-rs/src/exchange.rs) with parity scenarios in
    # parity/test_exchange_client.py covering every sandbox-reachable path
    # (auth, 404, keyless-live 503, non-live available:false, per-account
    # scoping, order-independence). The live-Coinbase success bytes cannot
    # be proven in the sandbox (no outbound network); the success shaping
    # (normalize + retry + headers) is pinned by recorded-response unit
    # tests on both sides instead.
    "POST /api/accounts/{account_id}/link-perps-portfolio",
    "GET /api/accounts/{account_id}/rebalance-status",  # STAY 2026-10-09 (T-cert-account-reads): live allocation math
    "GET /api/accounts/{account_id}/speculative-bucket",  # STAY 2026-10-09 (T-cert-account-reads): live prices+budget
    "GET /api/admin/users",
    "GET /api/settings",
    "POST /api/settings",
    "POST /api/test-connection",
    "GET /api/friends/online",
    # POST /api/webhooks/tradingview is live-mutating: it feeds the alert
    # through process_signal(), which can place real orders. That needs a
    # live signed exchange client plus in-process engine/evaluation state,
    # and its token-in-body auth + in-process rate limiter have no Rust
    # counterpart. The sandbox has no network so a green run can never
    # prove paper-safe + signed-client scoping — when in doubt pin.
    "POST /api/webhooks/tradingview",
    "GET /api/news/article-content",
    "POST /api/news/tts-sync",
    "POST /api/news/tts/prepare",
    # Analytics batch (2026-09-29): backtesting needs a live signed
    # exchange client for candles.
    # Seasonality note: the two READ-ONLY seasonality routes LEFT this set
    # with T-rust-seasonality-ro — the Rust backend resolves the same three
    # upstreams from its own metric caches and degrades to Python's
    # fetcher-failure defaults, proven by parity/test_seasonality_ro.py.
    # POST /api/seasonality stays: it writes settings and manages bots.
    # The performance trio LEFT this set on 2026-10-01: each backend reports
    # its OWN process state (own timing rings, own pool, own host counters),
    # so Rust self-report endpoints port them with shape-parity tests.
    "POST /api/backtesting/run",
    "POST /api/backtesting/run-bull-flag-perps",
    "POST /api/backtesting/optimize",
    "POST /api/seasonality",
    # Analytics batch (2026-10-01): LIVE-DANGER writes stay python-side.
    # Monitor start/stop mutate the in-process MultiBotMonitor singleton
    # (same reason the shutdown/pair-monitor routes stay here); market-sell
    # places a live order through the signed exchange client; report
    # preview runs the Python report-generation service (decided
    # python-only for this batch). Re-porting one requires hermetic
    # safety proof (or a working Rust exchange client) AND removing it
    # from this set.
    "POST /api/monitor/start",
    "POST /api/monitor/stop",
    "POST /api/trading/market-sell",
    "POST /api/reports/preview",
    # -- sources/market-data batch (2026-09-29): live exchange, live network,
    # or process/file state with no Rust counterpart. Re-porting any of these
    # requires the missing counterpart AND removing the key from this set.
    # POST /api/sources/add: live robots.txt fetch gates news sources; a Rust
    # copy that skips the fetch would silently allow what robots.txt blocks.
    "POST /api/sources/add",
    # POST /api/sources/check-robots: pure live-network robots.txt probe.
    "POST /api/sources/check-robots",
    # Live Coinbase exchange client (ticker/prices/candles/products/coins/
    # order book); parity blocks network so green proves nothing live.
    # NOTE (T-rust-public-market-a): GET /api/ticker/{product_id},
    # GET /api/prices/batch and GET /api/market/{btc,eth}-usd-price were
    # re-ported (backend-rs/src/routes/market_data.rs): system HMAC creds read
    # the last-trade price, otherwise the public mid-price, same as
    # market_data_router.get_coinbase. parity/test_market_prices.py covers the
    # sandbox-reachable paths; recorded-transport unit tests pin the rest.
    # Certified STAY 2026-10-09 (T-cert-market-prices, muse): synthetic
    # intervals aggregate natively-fetched candles with a shared cache.
    # Pinned by TestGetCandles (native/synthetic, cache-hit, 400s, 500).
    "GET /api/candles",
    "GET /api/orderbook/{product_id}",
    # (GET /api/coin-icons/{symbol} moved to Rust: shared disk icon cache + recorded-transport
    # fetch tests, parity/test_coin_icons.py.)
    # Batch B (2026-10-02): market-stream health/warmup (Valkey read) and
    # product-precision (re-reads product_precision.json per request, so it
    # never goes stale) moved to Rust; shutdown/pair-monitor/monitor routes
    # stay python-side (in-process singletons / network).
    # System batch (2026-10-01): remainder that stays python-side.
    # POST /api/automation/rules/{rule_id}/test evaluates the rule against a
    # live signed exchange client (get_exchange_client_for_account) and may
    # execute its trade action — load-bearing, sandbox cannot prove it.
    "POST /api/automation/rules/{rule_id}/test",
    # POST /api/blacklist/ai-review runs the weekly coin review through a
    # live AI provider (Anthropic/OpenAI); sandbox has no network and Rust
    # has no AI client (same class as the news scrape/tts pins above).
    "POST /api/blacklist/ai-review",
    # WS /ws terminates in the in-process websocket manager (presence,
    # game-room state, live push); backend-rs has no WebSocket counterpart
    # (rust_serves() always reports False for WS).
    "WS /ws",
    # NOTE: GET /{full_path:path} (SPA catch-all) also stays python-side by
    # design — it serves the frontend/dist bundle with safe-path resolution
    # and Rust is API-only — but it is NOT listed here: main.py registers it
    # only when frontend/dist exists, so the key breaks the PYTHON_ONLY-stale
    # check in dist-less checkouts. Re-add the key if registration ever
    # becomes unconditional or Rust grows a static counterpart.
}


# Routes deliberately released from PYTHON_ONLY after certification AND a
# proven port. One line each: reason plus the certifying task id. Pin
# assertions check ACCOUNT_READS minus this set (see
# parity/test_account_reads_pins.py), and the release test there fails if a
# listed route is not rust:true in the committed ledger, so this set
# cannot rot: a flip without a port, or a port without a flip, both fail.
RELEASED_TO_RUST = {
    # T-rust-account-reads-1: bit-exact port (math pinned by Python-verified
    # unit tests, shared cache verbatim, DEX/non-Coinbase delegated) plus
    # fedora live-smoke cover for live-Coinbase success bytes.
    "GET /api/accounts/{account_id}/portfolio",
    # T-rust-account-reads-2: user-level merge of owned live CEX accounts
    # (shared memberships excluded), paper fallback, user-keyed caches;
    # per-account math reuses the T1 port bit-for-bit.
    "GET /api/account/portfolio",
}


# Routes Rust serves ONLY for sandbox parity, never for live traffic: the
# handler mirrors validation/auth/DB-observable behavior, but success needs
# a live signed exchange client Rust does not have yet, so the live outcome
# differs (always-500, or skipped exchange side-effects). The nginx map pins
# these to Python with exact entries (see nginx_rust_map.shadowed_python_
# routes), and test_ledger.py fails if a pin is missing. Rolling out the
# signed client to one of these means removing it here AND live-verifying
# (the fee-summary trajectory in 0.9.16/0.9.17), never just deleting.
# Routes whose Rust port drops a Python side effect nothing else reproduces.
# Pinned to Python until a Rust port reproduces the behavior AND it is
# live-verified; test_unwired_side_effect_routes_stay_pinned fails if one is
# dropped from PYTHON_ROUTED or renders to zg_rust.
#  - reports/generate: Rust only inserts the `pending` row; Python runs the
#    generation task (report_scheduler.generate_report_for_schedule).
#  - email routes: Rust skips the SES send (signup/forgot-password/resend-
#    verification/mfa resend/sharing invite), so the user never gets the mail.
#    NOT pinned (open doubt, see HANDOFF): POST /api/auth/login also skips
#    the email-MFA challenge send.
#
# NOTE (2026-10-12): 14 news metric routes + GET /api/news/metric-history
# unpinned after Rust port (rust-0.9.36) reproduces cache/snapshot refresh
# (verified live: byte-identical responses 2026-10-12, Rust refreshed expired
# block_height cache without Python's help).
UNWIRED_SIDE_EFFECTS = {
    "POST /api/reports/generate",
    "POST /api/auth/signup",
    "POST /api/auth/forgot-password",
    "POST /api/auth/resend-verification",
    "POST /api/auth/mfa/resend-email",
    "POST /api/accounts/{account_id}/sharing/invite",
}

PYTHON_ROUTED = {
    # Perps batch (2026-10-01): products/portfolio resolve-then-500 without
    # a live INTX fetch; close always-500s without a confirmed market fill
    # (success would be invented); modify-tp-sl commits only the DB half
    # (bracket cancel/replace skipped). Positions list is fully DB-ported
    # and stays live-routable, so it is NOT in this set.
    "GET /api/perps/products",
    "GET /api/perps/portfolio",
    "POST /api/perps/positions/{position_id}/close",
    "POST /api/perps/positions/{position_id}/modify-tp-sl",
    # Performance trio (C-042 S1): capacity reports the PYTHON web process's
    # DB pool and host counters. Rust serves an identical shape from its own
    # process state, but routing live traffic there would silently retire
    # Python pool visibility while Python is still the trading engine.
    # Unpin condition: retire when the Python web process is retired.
    "GET /api/performance/capacity",
    # v3.60.0 (2026-10-04): mutations that now carry require_permission
    # (demo lockdown). T-unpin-probe (2026-10-08) ported the checks to Rust
    # for the 20 DB-local routes (alert-rules, blacklist overrides, bot
    # logs/scanner-logs, news voice-subscriptions, sources, telegram,
    # templates, users display-name) and unpinned them; they are gone from
    # this set. What remains below stays pinned: engine/safety-adjacent
    # mutations whose Rust handlers still lack the checks AND whose effects
    # reach beyond local prefs (rebalancer config drives live trading,
    # send-mfa is a panic-sell flow step, propguard reset re-arms a killed
    # account, sessions terminate ends live sessions, transfers move money).
    "PUT /api/bots/rebalancer",
    "POST /api/positions/panic-sell-send-mfa",
    "POST /api/propguard/{account_id}/reset",
    "POST /api/sessions/terminate",
    "POST /api/sessions/terminate-others",
    "POST /api/transfers",
    "DELETE /api/transfers/{transfer_id}",
    # v3.60.0 owner rule: trading-path routes stay on Python (see
    # TRADING_PATH below) until Rust has a live exchange client and the
    # route is certified.
    "POST /api/bots/{bot_id}/cancel-all-positions",
    "POST /api/bots/{bot_id}/force-run",
    "POST /api/bots/{bot_id}/sell-all-positions",
    "POST /api/bots/{bot_id}/start",
    "POST /api/bots/{bot_id}/stop",
    "POST /api/positions/panic-sell",
    "POST /api/positions/resize-all-budgets",
    "POST /api/positions/{position_id}/add-funds",
    "POST /api/positions/{position_id}/cancel",
    "POST /api/positions/{position_id}/cancel-limit-close",
    "POST /api/positions/{position_id}/execution-mode",
    "POST /api/positions/{position_id}/force-close",
    "POST /api/positions/{position_id}/limit-close",
    "POST /api/positions/{position_id}/resize-budget",
    "POST /api/positions/{position_id}/update-limit-close",
    # v3.67.2 added link_group_id, linked_account_ids, and in_sync to
    # linked-entity responses, plus deleted_linked_ids on goal/schedule
    # deletes. Serving the older shape previously hid the linked-goal badge.
    # Rust goal and schedule responses now include link metadata. The report
    # pins stay in place while linked writes still need implementations.
    "GET /api/bots/",
    "POST /api/bots/",
    "GET /api/bots/{bot_id}",
    "PUT /api/bots/{bot_id}",
    "POST /api/bots/{bot_id}/clone",
    "POST /api/bots/{bot_id}/copy-to-account",
    "GET /api/reports/goals",
    "POST /api/reports/goals",
    "PUT /api/reports/goals/{goal_id}",
    "DELETE /api/reports/goals/{goal_id}",
    "GET /api/reports/schedules",
    "POST /api/reports/schedules",
    "PUT /api/reports/schedules/{schedule_id}",
    "DELETE /api/reports/schedules/{schedule_id}",
    # v3.69.0 absolute grace_safety_orders setter: the Rust handler only
    # implements the old add_grace_orders field and silently drops the new
    # absolute value, so every absolute set 400s with "No settings provided".
    # Unpin when Rust implements grace_safety_orders and parity re-verifies.
    "PATCH /api/positions/{position_id}/settings",
    # Task-status polls (2026-12-13): these read an in-process task registry
    # that only the Python process fills. The POSTs that create the tasks
    # (POST /api/positions/panic-sell, POST /api/account/sell-portfolio-to-base,
    # and the panic-sell conversion phase) are Python-side, so Rust's own task
    # store is always empty and every poll of a real task id 404s (PanicSellModal
    # polls panic-sell-status). Unpin condition: when the Rust port owns the
    # creating POSTs AND the live task registry, together, never one alone.
    "GET /api/positions/panic-sell-status/{task_id}",
    "GET /api/account/conversion-status/{task_id}",
}
PYTHON_ROUTED |= UNWIRED_SIDE_EFFECTS

# Owner rule (2026-10-04): any route that places, cancels or modifies a real
# order must be served by Python unless explicitly certified. Every entry here
# must be in PYTHON_ROUTED or PYTHON_ONLY; test_ledger.py fails if one
# renders to zg_rust.
TRADING_PATH = {
    "POST /api/account/sell-portfolio-to-base",
    "POST /api/bots/{bot_id}/cancel-all-positions",
    "POST /api/bots/{bot_id}/force-run",
    "POST /api/bots/{bot_id}/sell-all-positions",
    "POST /api/bots/{bot_id}/start",
    "POST /api/bots/{bot_id}/stop",
    "POST /api/perps/positions/{position_id}/close",
    "POST /api/perps/positions/{position_id}/modify-tp-sl",
    "POST /api/positions/panic-sell",
    "POST /api/positions/resize-all-budgets",
    "POST /api/positions/{position_id}/add-funds",
    "POST /api/positions/{position_id}/cancel",
    "POST /api/positions/{position_id}/cancel-limit-close",
    "POST /api/positions/{position_id}/execution-mode",
    "POST /api/positions/{position_id}/force-close",
    "POST /api/positions/{position_id}/limit-close",
    "POST /api/positions/{position_id}/resize-budget",
    "POST /api/positions/{position_id}/update-limit-close",
}

# Routes that can never be ported at the web layer because they control or
# read the in-process Python TRADER (process singletons: MultiBotMonitor,
# shutdown_manager, _trading_pair_monitor). They retire together with the
# Python trader, so they leave the "routes to port" denominator. They stay
# Python-served (still in PYTHON_ONLY, rust:false, nginx-pinned to Python)
# and stay tracked: each row carries `retires_with: "python-trader"`.
# Adding a rust:true route here is a ledger error (check_retires_with).
RETIRES_WITH_TRADER = {
    # MultiBotMonitor singleton start/stop.
    "POST /api/monitor/start",
    "POST /api/monitor/stop",
    # shutdown_manager singleton (in-process shutdown state).
    "POST /api/system/cancel-shutdown",
    "POST /api/system/prepare-shutdown",
    "GET /api/system/shutdown-status",
    # _trading_pair_monitor singleton.
    "GET /api/system/pair-monitor/status",
    "POST /api/system/pair-monitor/sync",
    # Both embed price_monitor.get_status() (MultiBotMonitor) in the reply.
    "GET /api/dashboard",
    "GET /api/status",
}
RETIRES_WITH_TRADER_LABEL = "python-trader"


def check_retires_with(routes: list[dict]) -> None:
    """Fail loudly if RETIRES_WITH_TRADER is inconsistent with the rows."""
    by_key = {f"{r['method']} {r['path']}": r for r in routes}
    missing = sorted(RETIRES_WITH_TRADER - set(by_key))
    if missing:
        raise ValueError(f"retires_with names routes Python does not have: {missing}")
    served = sorted(k for k in RETIRES_WITH_TRADER if by_key[k]["rust"])
    if served:
        raise ValueError(f"retires_with routes must stay Python-served (rust:false): {served}")


def python_routes(app) -> list[dict]:
    from fastapi.routing import APIRoute, APIWebSocketRoute, iter_route_contexts

    def deps(dependant, out):
        for sub in dependant.dependencies:
            out.add(getattr(sub.call, "__name__", str(sub.call)))
            deps(sub, out)

    # FastAPI >= 0.146 includes routers lazily: iter_route_contexts flattens them, and the
    # context (not .original_route) carries the effective prefixed path and dependencies.
    rows = []
    for ctx in iter_route_contexts(app.routes):
        r = ctx.original_route
        if isinstance(r, APIRoute):
            names: set = set()
            deps(ctx.dependant, names)
            auth = sorted(n for n in names if n.startswith(("get_current", "require")))
            for method in sorted(ctx.methods - {"HEAD"}):
                rows.append({"method": method, "path": ctx.path, "auth": auth})
        elif isinstance(r, APIWebSocketRoute):
            rows.append({"method": "WS", "path": ctx.path, "auth": ["token_query"]})
    return sorted(rows, key=lambda x: (x["path"], x["method"]))


def probe_path(path: str) -> str:
    """Concrete URL for a templated path (`{x}` -> -, `{x:path}` -> x).

    `-` is not a valid coin symbol, so the icon route answers 400 without
    writing into the shared icon cache (a valid `1` left 1.svg behind), while
    still matching its route, which is all the probe asks."""
    path = re.sub(r"\{[^}]+:path\}", "x", path)
    return re.sub(r"\{[^}]+\}", "-", path)


def rust_serves(client, method: str, path: str) -> bool:
    if method == "WS":
        return False  # WebSocket parity is tracked by its own scenario marker.
    r = client.request(method, probe_path(path))
    return r.headers.get(UNROUTED_HEADER) != "1"


# The SPA catch-all is served by nginx in production (static frontend), not
# by either backend; it stays in the ledger as a row so the count is honest,
# but the API denominator excludes it (see summary api_routes/nginx_served).
NGINX_SERVED = {"GET /{full_path:path}"}


def build(app, client, covered: set[str]) -> dict:
    routes = []
    for row in python_routes(app):
        key = f"{row['method']} {row['path']}"
        probed = rust_serves(client, row["method"], row["path"])
        entry = {
            **row,
            "rust": (probed or key in covered and row["method"] == "WS")
            and key not in PYTHON_ONLY
            and key not in PYTHON_ROUTED,
            "covered": key in covered,
            "pinned": key in PYTHON_ROUTED,
        }
        if key in NGINX_SERVED:
            entry["served_by"] = "nginx"
        if key in RETIRES_WITH_TRADER:
            entry["retires_with"] = RETIRES_WITH_TRADER_LABEL
        routes.append(entry)
    check_retires_with(routes)
    ported = sum(1 for r in routes if r["rust"])
    verified = sum(1 for r in routes if r["rust"] and r["covered"])
    nginx_served = sum(1 for r in routes if r.get("served_by") == "nginx")
    retiring = sum(1 for r in routes if r.get("retires_with") == RETIRES_WITH_TRADER_LABEL)
    # portable_remaining = rust:false rows that are neither retires_with
    # python-trader nor nginx-served (the SPA catch-all is never ported):
    # the honest "routes still to port" count. rust + python-only == routes,
    # and python-only == portable_remaining + retiring + nginx_served.
    portable_remaining = sum(
        1 for r in routes
        if not r["rust"] and not r.get("retires_with") and r.get("served_by") != "nginx"
    )
    return {
        "summary": {
            "routes": len(routes),
            "rust": ported,
            "verified": verified,
            "api_routes": len(routes) - nginx_served,
            "nginx_served": nginx_served,
            "retires_with_python_trader": retiring,
            "portable_remaining": portable_remaining,
        },
        "routes": routes,
    }


def load() -> dict:
    return json.loads(LEDGER_PATH.read_text()) if LEDGER_PATH.exists() else {}


def write(ledger: dict) -> None:
    LEDGER_PATH.write_text(json.dumps(ledger, indent=1) + "\n")
