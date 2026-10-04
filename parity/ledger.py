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
    "GET /api/account-value/reservations",
    # NOTE (2026-10-01): balances + aggregate-value were re-ported onto the
    # Rust signed exchange client (backend-rs/src/exchange.rs, batch 1 of
    # the signed-client rollout) with parity scenarios in
    # parity/test_exchange_reads.py covering every sandbox-reachable path
    # (auth, 404, keyless 503 / zeroed aggregate, per-account scoping,
    # order-independence). Live-Coinbase success bytes cannot be proven in
    # the sandbox (no outbound network); success shaping is pinned by
    # recorded-response unit tests on both sides instead.
    "GET /api/account/portfolio",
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
    "GET /api/positions/page-summary",
    "GET /api/accounts/{account_id}/account-value-summary",
    "POST /api/accounts/{account_id}/dust-sweep",
    "GET /api/accounts/{account_id}/dust-sweep-settings",
    # NOTE (2026-09-30): fee-summary was re-ported onto the Rust signed
    # exchange client (backend-rs/src/exchange.rs) with parity scenarios in
    # parity/test_exchange_client.py covering every sandbox-reachable path
    # (auth, 404, keyless-live 503, non-live available:false, per-account
    # scoping, order-independence). The live-Coinbase success bytes cannot
    # be proven in the sandbox (no outbound network); the success shaping
    # (normalize + retry + headers) is pinned by recorded-response unit
    # tests on both sides instead.
    "POST /api/accounts/{account_id}/link-perps-portfolio",
    "GET /api/accounts/{account_id}/portfolio",
    "GET /api/accounts/{account_id}/rebalance-status",
    "GET /api/accounts/{account_id}/speculative-bucket",
    "GET /api/admin/users",
    "GET /api/settings",
    "POST /api/settings",
    "POST /api/test-connection",
    "GET /api/friends/online",
    "GET /api/news/article-content",
    "POST /api/news/tts-sync",
    "POST /api/news/tts/prepare",
    # Analytics batch (2026-09-29): backtesting needs a live signed
    # exchange client for candles; performance reads in-process Python
    # aggregates/pool state; seasonality needs live Fear & Greed /
    # CoinGecko data plus the shared season cache. None has a Rust
    # counterpart parity could prove.
    "POST /api/backtesting/run",
    "POST /api/backtesting/run-bull-flag-perps",
    "POST /api/backtesting/optimize",
    "POST /api/performance/client",
    "GET /api/performance/summary",
    "GET /api/performance/capacity",
    "GET /api/seasonality",
    "POST /api/seasonality",
    "GET /api/seasonality/check-bot",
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
    "GET /api/ticker/{product_id}",
    "GET /api/prices/batch",
    "GET /api/candles",
    "GET /api/products",
    "GET /api/coins",
    "GET /api/orderbook/{product_id}",
    "GET /api/market/btc-usd-price",
    "GET /api/market/eth-usd-price",
    # GET /api/coin-icons/{symbol}: live CoinCap fetch + on-disk icon cache.
    "GET /api/coin-icons/{symbol}",
    # Redis-published trader state; backend-rs has no Redis client.
    "GET /api/market-stream/health",
    "GET /api/market-stream/warmup",
    # GET /api/product-precision/{product_id}: reads product_precision.json,
    # mutated at runtime by ensure_product_precision(); a Rust copy goes stale
    # after every update (same reason GET/POST /api/settings stay here).
    "GET /api/product-precision/{product_id}",
}


# Routes Rust serves ONLY for sandbox parity, never for live traffic: the
# handler mirrors validation/auth/DB-observable behavior, but success needs
# a live signed exchange client Rust does not have yet, so the live outcome
# differs (always-500, or skipped exchange side-effects). The nginx map pins
# these to Python with exact entries (see nginx_rust_map.shadowed_python_
# routes), and test_ledger.py fails if a pin is missing. Rolling out the
# signed client to one of these means removing it here AND live-verifying
# (the fee-summary trajectory in 0.9.16/0.9.17), never just deleting.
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
    # v3.60.0 (2026-10-04): mutations that now carry require_permission
    # (demo lockdown); Rust lacks the checks. Remove once ported.
    "POST /api/alert-rules",
    "DELETE /api/alert-rules/{rule_id}",
    "PATCH /api/alert-rules/{rule_id}",
    "DELETE /api/blacklist/overrides/{symbol}",
    "PUT /api/blacklist/overrides/{symbol}",
    "PUT /api/bots/rebalancer",
    "POST /api/bots/{bot_id}/logs",
    "DELETE /api/bots/{bot_id}/scanner-logs",
    "POST /api/bots/{bot_id}/scanner-logs",
    "PUT /api/news/tts/voice-subscriptions",
    "POST /api/positions/panic-sell-send-mfa",
    "POST /api/propguard/{account_id}/reset",
    "POST /api/sessions/terminate",
    "POST /api/sessions/terminate-others",
    "DELETE /api/sources/{source_id}",
    "PUT /api/sources/{source_id}/settings",
    "POST /api/sources/{source_id}/subscribe",
    "POST /api/sources/{source_id}/unsubscribe",
    "DELETE /api/telegram/settings",
    "PUT /api/telegram/settings",
    "POST /api/telegram/test",
    "POST /api/templates",
    "DELETE /api/templates/{template_id}",
    "PUT /api/templates/{template_id}",
    "POST /api/transfers",
    "DELETE /api/transfers/{transfer_id}",
    "PUT /api/users/display-name",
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
}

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


def python_routes(app) -> list[dict]:
    from fastapi.routing import APIRoute, APIWebSocketRoute

    def deps(dependant, out):
        for sub in dependant.dependencies:
            out.add(getattr(sub.call, "__name__", str(sub.call)))
            deps(sub, out)

    rows = []
    for r in app.routes:
        if isinstance(r, APIRoute):
            names: set = set()
            deps(r.dependant, names)
            auth = sorted(n for n in names if n.startswith(("get_current", "require")))
            for method in sorted(r.methods - {"HEAD"}):
                rows.append({"method": method, "path": r.path, "auth": auth})
        elif isinstance(r, APIWebSocketRoute):
            rows.append({"method": "WS", "path": r.path, "auth": ["token_query"]})
    return sorted(rows, key=lambda x: (x["path"], x["method"]))


def probe_path(path: str) -> str:
    """Concrete URL for a templated path (`{x}` -> 1, `{x:path}` -> x)."""
    path = re.sub(r"\{[^}]+:path\}", "x", path)
    return re.sub(r"\{[^}]+\}", "1", path)


def rust_serves(client, method: str, path: str) -> bool:
    if method == "WS":
        return False  # WebSocket parity is tracked by its own scenario marker.
    r = client.request(method, probe_path(path))
    return r.headers.get(UNROUTED_HEADER) != "1"


def build(app, client, covered: set[str]) -> dict:
    routes = []
    for row in python_routes(app):
        key = f"{row['method']} {row['path']}"
        probed = rust_serves(client, row["method"], row["path"])
        routes.append({
            **row,
            "rust": (probed or key in covered and row["method"] == "WS")
            and key not in PYTHON_ONLY
            and key not in PYTHON_ROUTED,
            "covered": key in covered,
            "pinned": key in PYTHON_ROUTED,
        })
    ported = sum(1 for r in routes if r["rust"])
    verified = sum(1 for r in routes if r["rust"] and r["covered"])
    return {
        "summary": {"routes": len(routes), "rust": ported, "verified": verified},
        "routes": routes,
    }


def load() -> dict:
    return json.loads(LEDGER_PATH.read_text()) if LEDGER_PATH.exists() else {}


def write(ledger: dict) -> None:
    LEDGER_PATH.write_text(json.dumps(ledger, indent=1) + "\n")
