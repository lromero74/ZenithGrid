#!/usr/bin/env python3
"""Live prod parity smoke (runs ON the host after activation, stdlib only).

For every ledger-verified GET route without path parameters, sends the same
request (authenticated as the smoke user when the route needs auth) to Python
(:8100) and Rust (:8200) directly and requires identical status and JSON.
Read-only GETs only. Exit status 1 on any difference.
"""

import argparse
import http.client
import json
import math
import os
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hostauth  # noqa: E402

# Per-route comparison rules that mirror the parity suite's documented
# divergences (fields whose value/order is process-specific in Python).
# Upstream-cache timestamps: each backend fetches upstream independently and
# stamps its own cache, so cached_at/cache_expires_at always differ by ms.
# last_refresh is Python-process-local (its own news updater) and unknowable
# to the Rust process.
# Budget fields on bots routes: Python builds them from a live signed
# exchange client per account; Rust has no exchange client, so live accounts
# read unavailable (paper accounts match, proven by the parity suite).
# Tracked as the Rust signed-exchange-client work, alongside the 8
# python-side accounts routes that need the same client.
_BUDGET_FIELDS = {
    "budget_utilization_percentage",
    "budget_data_available",
    "insufficient_funds",
}
IGNORE = {
    "/api/health": {"started_at"},
    "/api/health/version": {"started_at"},
    "/api/": {"startup_time"},
    "/api/news/": {"cached_at", "cache_expires_at"},
    "/api/news/videos": {"cached_at", "cache_expires_at"},
    "/api/news/cache-stats": {"last_refresh"},
    "/api/bots/": _BUDGET_FIELDS,
    "/api/bots/{bot_id}/stats": _BUDGET_FIELDS,
    # Python memoizes the whole season status in api_cache for
    # SEASON_STATUS_TTL_SECONDS (300 s, v3 season_detector), so its numbers can
    # be up to 5 minutes old, while Rust reads the metrics cache fresh. Live
    # proof (room #14737, v3.64.17 on fedora): confidence agrees (100 vs 100)
    # and the dominance signal appears on both; the remaining difference is
    # signals text and rounding (e.g. "Drawdown 52%" vs "53%"). The mask stays
    # for confidence and signals only; every other field is compared
    # bit-for-bit.
    "/api/seasonality": {"confidence", "signals"},
}
# Per-fetch wall-clock stamp ("time": utcnow().isoformat()) on the live price
# routes: it differs on every fetch. The key is kept (value replaced by a fixed
# placeholder) so a missing or renamed "time" key still fails the key-set check.
FETCH_TIME_STAMPED = {
    "/api/market/btc-usd-price",
    "/api/market/eth-usd-price",
    "/api/ticker/{product_id}",
    "/api/prices/batch",
}
FETCH_TIME_KEY = "time"
UNORDERED = {"/api/auth/me": {"groups", "permissions"}}
# Nested unordered lists, applied per route after UNORDERED: {template:
# ((list_key, item_key), ...)} — each row's item list is sorted by value.
# /api/accounts/{account_id}/bots product_ids order is Postgres heap order
# (SQLAlchemy relationship, no order_by) — 8,572 of 12,720 junction rows
# are out of id order on prod, so the order is undefined and can change on
# VACUUM. Rust returns product_id order deterministically; compare as sets.
# /api/coins: Coinbase's catalog order is not stable between fetches, so the
# same coin groups arrive with markets/product_ids permuted on each side.
# Both engines group in first-seen catalog order, so compare each group's
# markets/product_ids as sorted lists. Coin order and every other field
# stay strict: only these two per-group lists tolerate reordering.
UNORDERED_NESTED = {
    "/api/accounts/{account_id}/bots": (("bots", "product_ids"),),
    "/api/coins": (("coins", "markets"), ("coins", "product_ids")),
}
# Verified GETs that are not safe or not meaningful to replay live.
# Giphy trending/search mirror the upstream API per request: every media and
# analytics URL embeds a per-request token, so two backends can never agree.
SKIP = {
    "/api/chat/giphy/trending",
    "/api/chat/giphy/search",
}

# Where to find real values for path parameters: (list route, id field).
# Values come from the Python API as the smoke user, so they are real rows
# that user can see. Routes whose parameters have no source are reported as
# skipped, never silently passed.
PARAM_SOURCES = {
    "bot_id": ("/api/bots/", "id"),
    "account_id": ("/api/accounts", "id"),  # the real JSON list (trailing slash is the SPA index)
}
MAX_IDS_PER_PARAM = 3
# Routes that must be probed live: a must-probe route that ends up with no
# concrete paths (no live values) is a FAILURE, never a quiet skip.
MUST_PROBE = {"/api/accounts/{account_id}/portfolio"}


def is_failed_skip(route_path, paths):
    return not paths and route_path in MUST_PROBE


# Account coverage needs every kind (each paper account, each real Coinbase
# CEX account, the DEX account), not just the first rows of one list, so
# account_id takes more ids than the bot cap. Hosts carry a handful of
# accounts; if the list ever exceeds the cap, resolve_params prints a NOTE
# naming the dropped ids, so coverage never shrinks silently.
MAX_ACCOUNT_IDS = 10
PARAM_MAX = {"account_id": MAX_ACCOUNT_IDS}


class ParamSourceError(RuntimeError):
    """A path-parameter source is unusable: unreachable, not HTTP 200, not JSON, or empty."""


class BackendUnavailable(RuntimeError):
    """A backend did not answer /api/health within the wait budget."""


def resolve_params(token):
    values = {}
    for name, (path, field) in PARAM_SOURCES.items():
        try:
            # Warm-up: a cold Python cache costs once here, not as a failure of the real read.
            try:
                fetch_retry(8100, path, token, fetcher=fetch, wait=wait_backend)
            except TRANSIENT_ERRORS:
                pass
            status, body = fetch_retry(8100, path, token, fetcher=fetch, wait=wait_backend)
        except TRANSIENT_ERRORS as exc:
            # A persistently unreachable source is a failure, never "no values":
            # that would silently skip every route using the parameter.
            raise ParamSourceError(
                f"param source GET {path} on :8100 unreachable after retry ({exc!r})"
            ) from exc
        if status != 200:
            raise ParamSourceError(f"param source GET {path} on :8100 returned HTTP {status}")
        try:
            rows = json.loads(body)
        except ValueError as exc:
            # e.g. the SPA index.html for a wrong route: loud, never an empty list.
            raise ParamSourceError(f"param source GET {path} returned non-JSON ({exc})") from exc
        if isinstance(rows, dict):
            rows = next((v for v in rows.values() if isinstance(v, list)), [])
        if not isinstance(rows, list) or not rows:
            raise ParamSourceError(f"param source GET {path} returned no rows")
        ids = [
            str(r[field]) for r in rows if isinstance(r, dict) and field in r
        ]
        cap = PARAM_MAX.get(name, MAX_IDS_PER_PARAM)
        if len(ids) > cap:
            # stderr: bench_routes.py imports this and captures stdout as JSON.
            print(
                f"NOTE param {name}: keeping first {cap} of {len(ids)} "
                f"ids (dropped {ids[cap:]})",
                file=sys.stderr,
            )
        values[name] = ids[:cap]
    return values


def concrete_paths(template, values):
    import re

    names = re.findall(r"\{([^}:]+)[^}]*\}", template)
    if not names:
        return [template]
    if any(not values.get(n) for n in names):
        return []
    paths = [template]
    for n in names:
        paths = [re.sub(r"\{" + n + r"[^}]*\}", v, p) for p in paths for v in values[n]]
    return paths


# Per-backend HTTP timeouts. Measured on fedora (rust-0.9.69 smoke): Python GET /api/bots/ takes
# ~30.6 s on a COLD cache and ~0.8 s warm, so the old flat 30 s timeout fired on the first call and
# the retry queued behind the same computation. Rust answers in well under a second.
PY_TIMEOUT_S = 120
RUST_TIMEOUT_S = 60


def fetch(port, path, token):
    timeout = PY_TIMEOUT_S if port == 8100 else RUST_TIMEOUT_S
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    conn.request("GET", path, headers=headers)
    r = conn.getresponse()
    body = r.read()
    conn.close()
    return r.status, body


# socket.timeout / TimeoutError / ConnectionError are OSError subclasses.
TRANSIENT_ERRORS = (OSError, http.client.HTTPException)


def make_backend_waiter(fetcher=None, sleep=time.sleep, clock=time.monotonic, timeout=90.0, interval=2.0):
    """Return wait(port): poll that backend's /api/health until it answers 200.

    Used when a backend restarts mid-smoke (watchdog). Connection refused/reset are
    expected while it is down; anything else propagates. Sleep and clock are injected.
    """
    def wait(port):
        probe = fetcher or (lambda p, pa, t: fetch(p, pa, t))
        start = clock()
        while True:
            try:
                status, _ = probe(port, "/api/health", None)
                if status == 200:
                    waited = clock() - start
                    print(f"WAIT backend :{port} back after {int(waited)}s", file=sys.stderr)
                    return waited
            except ConnectionError:
                pass
            if clock() - start >= timeout:
                raise BackendUnavailable(f"backend :{port} did not answer /api/health within {int(timeout)}s")
            sleep(interval)
    return wait


wait_backend = make_backend_waiter()


def fetch_retry(port, path, token, fetcher=fetch, wait=None):
    """One GET. A transient transport failure is retried once immediately; a refused or
    reset connection first waits for the backend to come back (watchdog restart)."""
    try:
        return fetcher(port, path, token)
    except TRANSIENT_ERRORS as exc:
        if wait is not None and isinstance(exc, ConnectionError):
            wait(port)
        return fetcher(port, path, token)


def normalize(path, body):
    try:
        data = json.loads(body)
    except ValueError:
        return body
    items = data if isinstance(data, list) else [data] if isinstance(data, dict) else []
    for item in items:
        for k in IGNORE.get(path, ()):
            item.pop(k, None)
        if path in FETCH_TIME_STAMPED and isinstance(item.get(FETCH_TIME_KEY), str):
            item[FETCH_TIME_KEY] = "<fetch-time>"
        for k in UNORDERED.get(path, ()):
            if isinstance(item.get(k), list):
                item[k] = sorted(item[k], key=lambda x: json.dumps(x, sort_keys=True))
    if isinstance(data, dict):
        for list_key, item_key in UNORDERED_NESTED.get(path, ()):
            rows = data.get(list_key)
            if not isinstance(rows, list):
                continue
            for row in rows:
                if isinstance(row, dict) and isinstance(row.get(item_key), list):
                    row[item_key] = sorted(
                        row[item_key], key=lambda x: json.dumps(x, sort_keys=True)
                    )
    return data


# The two backends are fetched sequentially, so `now()`-derived floats
# (running days, per-day averages) always differ by microseconds of clock
# skew. A tight relative epsilon absorbs that skew while still flagging any
# material divergence (a real formula bug moves these by orders more).
FLOAT_REL_TOL = 1e-6
FLOAT_ABS_TOL = 1e-9


def _close(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        if a == b:
            return True
        spread = max(abs(a), abs(b))
        if spread == 0:
            return True
        return abs(a - b) <= max(FLOAT_REL_TOL * spread, FLOAT_ABS_TOL)
    if isinstance(a, dict) and isinstance(b, dict):
        return set(a) == set(b) and all(_close(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_close(x, y) for x, y in zip(a, b))
    return a == b


def bodies_equal(path, first, second):
    return _close(normalize(path, first), normalize(path, second))


# Routes whose bodies legitimately move between two sequential fetches
# (live balances/prices). On a DIFF these — and only these — are re-probed
# back-to-back; anything structural still fails. (C-092, C-095.)
VOLATILE = {
    "/api/account/aggregate-value",
    "/api/account/balances",
    # Newly Rust-served live market prices: each backend fetches the exchange
    # moments apart, so price floats drift. /api/ticker/{product_id} and
    # /api/prices/batch are listed by ledger template; the former is only
    # probed when a path-parameter source exists for product_id.
    "/api/market/btc-usd-price",
    "/api/market/eth-usd-price",
    "/api/ticker/{product_id}",
    "/api/prices/batch",
    # GET /api/accounts/{account_id}/portfolio (Rust T-rust-account-reads):
    # every price-derived float (totals, per-holding usd/btc values, prices,
    # percentages, breakdown amounts) is fetched live per request, so the two
    # sequential fetches always drift. No string/time fields exist in the
    # served body (both sides strip the _saved_at cache stamp before
    # serving), so the volatile float tolerance with exact ints, strings,
    # bools and key sets is the whole mask — nothing is carved out.
    # The DEX account hits Rust's verbatim delegate to Python, so its pair
    # is byte-identical by construction (still probed, never assumed).
    "/api/accounts/{account_id}/portfolio",
    # GET /api/account/portfolio (Rust T-rust-account-reads-2): the same
    # price-derived floats (user-level totals, per-holding usd/btc values,
    # prices, percentages, breakdown amounts), fetched live per request, so
    # the two sequential fetches always drift. No string/time fields exist
    # in the served body (both sides strip the _saved_at cache stamp before
    # serving), so the volatile float tolerance with exact ints, strings,
    # bools and key sets is the whole mask — nothing is carved out.
    "/api/account/portfolio",
    # GET /api/accounts/{account_id}/dust-sweep-settings (T-rust-portfolio-live-fixes):
    # usd_value per dust position is priced live per request (~0.4% drift
    # between the two sequential fetches); same volatile-float treatment.
    "/api/accounts/{account_id}/dust-sweep-settings",
}
# Per-route volatile float tolerance (default VOLATILE_FLOAT_REL_TOL keeps
# live reads tight). 3% for dust-sweep and the portfolio routes: Python's
# bulk price map is cached up to 1h while Rust fetches fresh, so sequential
# fetches can differ ~1.6% on price-derived floats (T-rust-live-fixes-2).
# A portfolio entry applies to paper bodies only — a live Coinbase body
# keeps the tight default (see tolerance_for; acct 1 was byte-identical).
VOLATILE_TOL = {
    "/api/accounts/{account_id}/portfolio": 3e-2,
    "/api/account/portfolio": 3e-2,
    "/api/accounts/{account_id}/dust-sweep-settings": 3e-2,
}
REPROBE_ATTEMPTS = 3
# Routes whose Python AND Rust handlers make live Coinbase calls on every
# request (Python: untradable_positions_router -> public_market_data catalog +
# product probes; accounts_query_router.get_account_portfolio and
# account_router.get_portfolio/get_balances -> portfolio_aggregate_service ->
# the exchange client). A Coinbase rate-limit window or a cold cache can make
# the first Python-vs-Rust compare differ for a few seconds, and re-probing
# immediately only adds exchange load, so on a first-compare difference these
# (and only these) routes pause EXCHANGE_RETRY_PAUSE_S and compare once more.
# A difference that survives the pause still fails; every other route fails on
# its first compare (plus the existing back-to-back re-probes), never paused.
EXCHANGE_PROBING = {
    "/api/untradable-positions",
    "/api/accounts/{account_id}/portfolio",
    "/api/account/portfolio",
    "/api/account/balances",
}
EXCHANGE_RETRY_PAUSE_S = 8.0
NOTE_MAX_CHARS = 300
# C-095: market-price-derived floats move ~0.03% between sequential fetches,
# so the volatile float tolerance is wide; ints stay exact (neither value
# route emits int fields today) and an int/float mix is always a divergence.
VOLATILE_FLOAT_REL_TOL = 5e-3

# performance/summary reports each backend's OWN per-process timing stats, so
# values can never match: assert 200 + top-level shape only. (C-095.)
SHAPE_ONLY = {"/api/performance/summary"}

# Value routes whose external latency is gated: rust p50 must stay within
# LATENCY_MAX_RATIO of python p50 over a warm probe. (C-095.)
LATENCY_ROUTES = {
    "/api/account/aggregate-value",
    "/api/account/balances",
}
LATENCY_PROBES = 3
LATENCY_MAX_RATIO = 2.0


def _within(a, b, rel_tol):
    if a == b:
        return True
    spread = max(abs(a), abs(b))
    return spread != 0 and abs(a - b) <= max(rel_tol * spread, FLOAT_ABS_TOL)


def strict_close(a, b, rel_tol=VOLATILE_FLOAT_REL_TOL):
    """Structure + keys + JSON types exactly; floats within tolerance.

    Unlike _close, an int and a float never match even at equal value (the
    backends emitted different JSON types — a real serialization divergence),
    and bools never match numbers. Ints must match exactly; floats get the
    wide volatile tolerance (price-derived fields move live).
    """
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, int) and isinstance(b, int):
        return a == b
    if isinstance(a, float) and isinstance(b, float):
        return _within(a, b, rel_tol)
    if isinstance(a, dict) and isinstance(b, dict):
        return set(a) == set(b) and all(strict_close(a[k], b[k], rel_tol) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(strict_close(x, y, rel_tol) for x, y in zip(a, b))
    return type(a) is type(b) and a == b


# Per-holding price-derived floats on the portfolio routes. A holding's weight is its
# usd_value over the portfolio total: at or above MATERIAL_WEIGHT the route tolerance applies;
# below it (dust) the price may differ by DUST_PRICE_TOL, because its absolute effect is
# under ~0.5% of the portfolio by construction (room #14986: EUL 0.787 stale vs 0.914 live).
PORTFOLIO_ROUTES = {"/api/accounts/{account_id}/portfolio", "/api/account/portfolio"}
HOLDING_PRICE_KEYS = {"current_price_usd", "usd_value", "btc_value", "percentage"}
# A holding's price may differ by more than the route tolerance only when its CONTRIBUTION to the
# portfolio is small: |usd_py - usd_rs| <= HOLDING_CONTRIBUTION_TOL of the total, and the price
# gap itself is at most HOLDING_PRICE_CAP (room #14986 + NO-GO rule change: ROBO 6% weight, 5%
# stale is 0.3% of the total and passes; a 10% holding 14% off is 1.4% and fails).
HOLDING_CONTRIBUTION_TOL = 0.005
HOLDING_PRICE_CAP = 0.25


def _is_holding(value):
    return isinstance(value, dict) and "usd_value" in value and "current_price_usd" in value


def _portfolio_close(a, b, path_tol, total):
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if _is_holding(a) and _is_holding(b):
        if set(a) != set(b):
            return False
        contribution = abs(a["usd_value"] - b["usd_value"]) / total if total > 0 else 1.0
        small = contribution <= HOLDING_CONTRIBUTION_TOL
        for key in a:
            if key in HOLDING_PRICE_KEYS and isinstance(a[key], float) and isinstance(b[key], float):
                if _within(a[key], b[key], path_tol):
                    continue
                gap = abs(a[key] - b[key]) / max(abs(a[key]), abs(b[key])) if max(abs(a[key]), abs(b[key])) else 0.0
                if not (small and gap <= HOLDING_PRICE_CAP):
                    return False
            elif not _portfolio_close(a[key], b[key], path_tol, total):
                return False
        return True
    if isinstance(a, dict) and isinstance(b, dict):
        return set(a) == set(b) and all(_portfolio_close(a[k], b[k], path_tol, total) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_portfolio_close(x, y, path_tol, total) for x, y in zip(a, b))
    return strict_close(a, b, path_tol)


def first_diffs(a, b, limit=5, prefix=""):
    """Up to `limit` differing JSON paths with both values, for the DIFF printout."""
    out = []

    def walk(x, y, path):
        if len(out) >= limit:
            return
        if isinstance(x, dict) and isinstance(y, dict):
            for k in sorted(set(x) | set(y)):
                if k not in x or k not in y:
                    out.append(f"{path}.{k}: only on one side")
                else:
                    walk(x[k], y[k], f"{path}.{k}")
        elif isinstance(x, list) and isinstance(y, list) and len(x) == len(y):
            for i, (p, q) in enumerate(zip(x, y)):
                walk(p, q, f"{path}[{i}]")
        elif x != y:
            out.append(f"{path}: py={x!r} rs={y!r}")
    walk(a, b, prefix or "$")
    return out[:limit]


def portfolio_close(path, first, second):
    """Portfolio bodies: strict structure, per-holding price floats by materiality, the rest as today."""
    normalized_a = normalize(path, first)
    normalized_b = normalize(path, second)
    total = max(
        float(normalized_a.get("total_usd_value") or 0.0),
        float(normalized_b.get("total_usd_value") or 0.0),
    ) if isinstance(normalized_a, dict) and isinstance(normalized_b, dict) else 0.0
    return _portfolio_close(normalized_a, normalized_b, tolerance_for(path, first), total)


def strict_equal(path, first, second):
    return strict_close(normalize(path, first), normalize(path, second))


# Append-only log lists, newest first. The live trader writes rows between the
# two sequential fetches, so a row present on both sides is immutable but the
# page window slides. Pass only when: both are empty or both non-empty; the
# schema matches across all rows; the rows both sides share are byte-identical
# after normalize() AND appear in the same newest-first order; the shared rows
# form one contiguous block on each side (one-sided rows only at the head =
# new rows, or at the tail = rows pushed past the page limit, never between
# shared rows); new rows sit on one side only and pushed-off rows on the other
# only; and tail extras need equal list lengths (a full page slid by as many
# rows as it gained) AND the shared block to cover at least half the page, so
# a side ignoring the limit or returning an unrelated window cannot pass.
# Each is an id-keyed, timestamp-DESC list over a table the code only inserts
# into (signals, ai_bot_logs, indicator_logs, scanner_logs and their union).
LOG_TAIL = {
    "/api/signals",
    "/api/bots/{bot_id}/decision-logs",
    "/api/bots/{bot_id}/logs",
    "/api/bots/{bot_id}/indicator-logs",
    "/api/bots/{bot_id}/scanner-logs",
}

# Bots list: floats that drift between two sequential fetches. Only these
# TOP-LEVEL bot fields get a wider tolerance; every other field keeps exact
# ints/strings/bools/None and the normal float tolerance.
#  - time-derived (now() minus created/started): the fetches are seconds apart
#    (~1e-7 relative on a 10-day age), so 1e-3 absorbs skew yet flags a wrong
#    formula. The per-day averages divide by those ages.
#  - price-derived money fields (open paper positions valued at live prices that
#    move between fetches): 2e-2 relative.
# budget_utilization_percentage is price-derived too (observed 39.75 vs 38.16),
# but normalize() already strips it from /api/bots/ via IGNORE; it is listed so
# the tolerance holds if that carve-out is ever lifted.
LIVE_METRIC = {"/api/bots/"}
LIVE_METRIC_TIME_REL_TOL = 1e-3
LIVE_METRIC_PRICE_REL_TOL = 2e-2
LIVE_METRIC_TIME_FIELDS = {
    "aggregate_running_days",
    "calendar_days",
    "trades_per_day",
    "avg_daily_pnl_btc",
    "avg_daily_pnl_btc_active",
    "avg_daily_pnl_usd",
    "avg_daily_pnl_usd_active",
}
LIVE_METRIC_PRICE_FIELDS = {
    "total_pnl_btc",
    "total_pnl_usd",
    "total_pnl_percentage",
    "budget_utilization_percentage",
}
LIVE_METRIC_FLOAT_REL_TOLS = {
    **{k: LIVE_METRIC_TIME_REL_TOL for k in LIVE_METRIC_TIME_FIELDS},
    **{k: LIVE_METRIC_PRICE_REL_TOL for k in LIVE_METRIC_PRICE_FIELDS},
}


def _json_list(path, raw):
    try:
        data = normalize(path, raw)
    except (ValueError, AttributeError, TypeError):
        return None
    return data if isinstance(data, list) else None


def _row_key(row):
    """Identity of a log row. The unified decision log mixes tables whose ids
    collide, so log_type is part of the identity when present."""
    if not isinstance(row, dict) or "id" not in row:
        return None
    return (row.get("log_type"), row["id"])


def _log_schema(rows):
    """{field: non-null JSON type names}; None when element key sets differ.
    Null is left out: a nullable column is legitimately null on a new row."""
    keys = None
    types = {}
    for row in rows:
        if keys is None:
            keys = set(row)
        elif set(row) != keys:
            return None
        for k, v in row.items():
            seen = types.setdefault(k, set())
            if v is not None:
                seen.add(type(v).__name__)
    return keys, types


def log_tail_equal(path, first, second):
    a, b = _json_list(path, first), _json_list(path, second)
    if a is None or b is None:
        return False
    keys_a, keys_b = [_row_key(r) for r in a], [_row_key(r) for r in b]
    if None in keys_a or None in keys_b or len(set(keys_a)) != len(a) or len(set(keys_b)) != len(b):
        return False
    schema_a, schema_b = _log_schema(a), _log_schema(b)
    if schema_a is None or schema_b is None:
        return False
    if a and b and schema_a != schema_b:
        return False
    if not a and not b:
        return True
    if not a or not b:
        return False
    return _window_slides_consistently(a, b, keys_a, keys_b)


def _window_slides_consistently(a, b, keys_a, keys_b):
    set_a, set_b = set(keys_a), set(keys_b)
    shared_a = [k for k in keys_a if k in set_b]
    shared_b = [k for k in keys_b if k in set_a]
    if not shared_a or shared_a != shared_b:  # no overlap, or order differs
        return False
    # Shared rows must be one contiguous block on each side.
    start_a, start_b = keys_a.index(shared_a[0]), keys_b.index(shared_a[0])
    n = len(shared_a)
    if keys_a[start_a:start_a + n] != shared_a or keys_b[start_b:start_b + n] != shared_a:
        return False
    tail_a, tail_b = len(a) - start_a - n, len(b) - start_b - n
    if (start_a and start_b) or (tail_a and tail_b):  # new rows / pushed-off rows on one side each
        return False
    if (tail_a or tail_b) and (len(a) != len(b) or n * 2 < len(a)):
        return False
    by_a, by_b = dict(zip(keys_a, a)), dict(zip(keys_b, b))
    return all(json.dumps(by_a[k], sort_keys=True) == json.dumps(by_b[k], sort_keys=True) for k in shared_a)


def _metric_row_close(a, b):
    if not (isinstance(a, dict) and isinstance(b, dict)) or set(a) != set(b):
        return False
    for k in a:
        tol = LIVE_METRIC_FLOAT_REL_TOLS.get(k, FLOAT_REL_TOL)
        if not strict_close(a[k], b[k], tol):
            return False
    return True


def live_metric_equal(path, first, second):
    a, b = _json_list(path, first), _json_list(path, second)
    if a is None or b is None or len(a) != len(b):
        return False
    return all(_metric_row_close(x, y) for x, y in zip(a, b))


# Rolling-window evaluation counts. indicator-logs/summary counts the bot's
# IndicatorLog rows of the last `hours` (default 24); the trader inserts rows
# every few seconds, so two fetches moments apart never agree on any count.
# Pass only when: the JSON structure and key sets match at every level, except
# that the by_product map may gain/lose a product between fetches (see below);
# every int count is within count_tolerance() of the other; fields in
# LIVE_COUNTS_EXACT_FIELDS and every non-int value (floats included) are exact
# with identical JSON types.
# scan-telemetry is deliberately NOT here: it is an in-memory per-pass snapshot
# (null when none) with timestamps, not a rolling count.
LIVE_COUNTS = {"/api/bots/{bot_id}/indicator-logs/summary"}
# Tolerance = max(FLOOR, ceil(REL * larger)). Rows arrive every few seconds, so
# a few rows can land in the gap between the two sequential fetches (FLOOR=3);
# a large rolling window also slides at its trailing edge, so 2% scales with
# the count. A bigger absolute floor would make small counts indistinguishable
# from zero, so it stays tiny: 20 vs 0 must fail.
LIVE_COUNTS_FLOOR = 3
LIVE_COUNTS_REL_TOL = 0.02
# by_product: a product may appear/vanish between fetches only when it is brand
# new (or just aged out), i.e. at most max(1, 5% of the larger side's product
# count) one-sided products in total, and each such product's own counts are
# within count_tolerance() of zero (a handful of rows, never hundreds).
LIVE_COUNTS_KEY_DRIFT_FRACTION = 0.05
LIVE_COUNTS_EXACT_FIELDS = {"time_period_hours"}
LIVE_COUNTS_DRIFTING_KEY_MAPS = {"by_product"}


def count_tolerance(a, b):
    return max(LIVE_COUNTS_FLOOR, math.ceil(LIVE_COUNTS_REL_TOL * max(abs(a), abs(b))))


def _ints_within_zero_tolerance(value):
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return abs(value) <= count_tolerance(value, 0)
    if isinstance(value, dict):
        return all(_ints_within_zero_tolerance(v) for v in value.values())
    return False


def _counts_dict_close(a, b, name):
    only = set(a) ^ set(b)
    if only:
        allowed = max(1, int(LIVE_COUNTS_KEY_DRIFT_FRACTION * max(len(a), len(b))))
        if name not in LIVE_COUNTS_DRIFTING_KEY_MAPS or len(only) > allowed:
            return False
        if not all(_ints_within_zero_tolerance((a.get(k) if k in a else b[k])) for k in only):
            return False
    return all(_counts_close(a[k], b[k], k) for k in set(a) & set(b))


def _counts_close(a, b, name):
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, int) and isinstance(b, int):
        if name in LIVE_COUNTS_EXACT_FIELDS:
            return a == b
        return abs(a - b) <= count_tolerance(a, b)
    if isinstance(a, dict) and isinstance(b, dict):
        return _counts_dict_close(a, b, name)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_counts_close(x, y, name) for x, y in zip(a, b))
    return type(a) is type(b) and a == b


def live_counts_equal(path, first, second):
    try:
        a, b = normalize(path, first), normalize(path, second)
    except (ValueError, AttributeError, TypeError):
        return False
    return isinstance(a, dict) and isinstance(b, dict) and _counts_close(a, b, None)


def tolerance_for(template, first):
    """Float tolerance for a volatile comparison. Paper portfolio bodies
    and dust-sweep get the wide 3% tolerance: Python's bulk price map is
    cached up to 1h while Rust fetches fresh, so sequential fetches can
    differ ~1.6% on price-derived floats. A live (non-paper) portfolio
    body keeps the tight default — acct 1 was byte-identical."""
    tol = VOLATILE_TOL.get(template, VOLATILE_FLOAT_REL_TOL)
    if template in ("/api/accounts/{account_id}/portfolio", "/api/account/portfolio"):
        try:
            paper = (
                isinstance(json.loads(first), dict)
                and json.loads(first).get("is_paper_trading") is True
            )
        except ValueError:
            paper = False
        if not paper:
            tol = VOLATILE_FLOAT_REL_TOL
    return tol


def volatile_equal(path, first, second):
    if path in PORTFOLIO_ROUTES:
        return portfolio_close(path, first, second)
    return strict_close(
        normalize(path, first), normalize(path, second), tolerance_for(path, first)
    )


def comparator(template):
    """Body comparator for routes whose bodies move live between fetches
    (re-probed on a DIFF), or None for an ordinary route."""
    if template in VOLATILE:
        return volatile_equal
    if template in LOG_TAIL:
        return log_tail_equal
    if template in LIVE_METRIC:
        return live_metric_equal
    if template in LIVE_COUNTS:
        return live_counts_equal
    return None


def shape_equal(first, second):
    """Top-level JSON shape only: both dicts with identical key sets."""
    try:
        a, b = json.loads(first), json.loads(second)
    except ValueError:
        return False
    return isinstance(a, dict) and isinstance(b, dict) and set(a) == set(b)


def check_latency(template, path, token, fetcher=fetch, time_fn=time.monotonic, wait=None):
    """Warm-probe both backends; (ok, report). Median of LATENCY_PROBES
    fetches per side discards the single cold outlier; rust p50 must stay
    within LATENCY_MAX_RATIO of python p50."""
    samples = {}
    for port in (8100, 8200):
        deltas = []
        for _ in range(LATENCY_PROBES):
            start = time_fn()
            try:
                fetch_retry(port, path, token, fetcher=fetcher, wait=wait)
            except TRANSIENT_ERRORS as exc:  # e.g. a backend restarting mid-smoke
                return False, f"LATENCY GET {path} FAIL backend :{port} unreachable ({exc!r})"
            deltas.append(time_fn() - start)
        samples[port] = statistics.median(deltas)
    py_ms = samples[8100] * 1000.0
    ru_ms = samples[8200] * 1000.0
    ok = ru_ms <= LATENCY_MAX_RATIO * py_ms
    verdict = "OK" if ok else f"OVER {LATENCY_MAX_RATIO}x"
    return ok, (
        f"LATENCY GET {path} {verdict} "
        f"python_p50={py_ms:.0f}ms rust_p50={ru_ms:.0f}ms"
    )


def _differed_note(ps, pb, rs, rb):
    """Compact 'what differed' for the RETRY line: both statuses plus the first differing JSON paths."""
    note = f"first compare differed: python={ps} rust={rs}"
    try:
        lines = first_diffs(json.loads(pb), json.loads(rb), limit=3)
    except (ValueError, TypeError):
        lines = []
    if lines:
        note += "; " + "; ".join(lines)
    return note if len(note) <= NOTE_MAX_CHARS else note[:NOTE_MAX_CHARS] + "..."


def probe(template, path, token, fetcher=fetch, wait=None, sleep=time.sleep, pause_s=EXCHANGE_RETRY_PAUSE_S):
    """Fetch one path from both backends; (same: bool, report: str).

    Shape-only routes assert status + top-level keys once (values are
    per-process and can never match). Volatile, log-tail, live-metric and live-count
    routes compare with their own rule from the first fetch and, on a 200/200
    body DIFF, re-probe back-to-back up to REPROBE_ATTEMPTS total pairs so a
    live-numbers race can settle. Ordinary routes get one back-to-back
    re-probe (a row landing between the two fetches). Status mismatches never
    re-probe; a persistent DIFF logs both (truncated) bodies. Every fetch is
    retried once on a transport error before the route is failed.

    An EXCHANGE_PROBING route whose first compare differs (status or body)
    additionally waits `pause_s` and compares once more before anything else;
    it reports `RETRY identical after pause` when that rescues it, and falls
    through to the normal re-probes and DIFF report when it does not. `sleep`
    and `pause_s` are injectable for tests.
    """
    port = 8100
    try:
        (ps, pb), port = fetch_retry(8100, path, token, fetcher=fetcher, wait=wait), 8200
        rs, rb = fetch_retry(8200, path, token, fetcher=fetcher, wait=wait)
    except TRANSIENT_ERRORS as exc:  # e.g. a backend restarting mid-smoke
        return False, f"FAIL GET {path} backend :{port} unreachable ({exc!r})"
    if template in SHAPE_ONLY:
        if ps == rs and shape_equal(pb, rb):
            return True, f"OK   GET {path} python={ps} rust={rs} (shape only)"
        return False, diff_report(path, ps, pb, rs, rb)
    live = comparator(template)
    same_body = live or bodies_equal
    if ps == rs and same_body(template, pb, rb):
        return True, f"OK   GET {path} python={ps} rust={rs}"
    if template in EXCHANGE_PROBING:
        note = _differed_note(ps, pb, rs, rb)
        sleep(pause_s)
        port = 8100
        try:
            (ps, pb), port = fetch_retry(8100, path, token, fetcher=fetcher, wait=wait), 8200
            rs, rb = fetch_retry(8200, path, token, fetcher=fetcher, wait=wait)
        except TRANSIENT_ERRORS as exc:
            return False, f"FAIL GET {path} backend :{port} unreachable after pause ({exc!r})"
        if ps == rs and same_body(template, pb, rb):
            return True, (
                f"RETRY identical after pause: {path}\n"
                f"OK   GET {path} python={ps} rust={rs} (settled after the {pause_s:g}s pause; {note})"
            )
    if ps == rs == 200:
        # Live routes get REPROBE_ATTEMPTS pairs in all; an ordinary route gets
        # one back-to-back re-probe (a row landing between the two fetches).
        for _ in range(REPROBE_ATTEMPTS - 1 if live else 1):
            try:
                (ps, pb), port = fetch_retry(8100, path, token, fetcher=fetcher, wait=wait), 8200
                rs, rb = fetch_retry(8200, path, token, fetcher=fetcher, wait=wait)
            except TRANSIENT_ERRORS as exc:
                return False, f"FAIL GET {path} backend :{port} unreachable on re-probe ({exc!r})"
            if ps == rs == 200 and same_body(template, pb, rb):
                return True, f"OK   GET {path} python={ps} rust={rs} (re-probe settled)"
        return False, diff_report(path, ps, pb, rs, rb) + " (persistent after re-probe)"
    return False, diff_report(path, ps, pb, rs, rb)


# Bodies can be large (bot lists) and carry the smoke user's own data, so a
# DIFF logs a truncated excerpt of each side — enough to name the divergent
# field, never headers or tokens (those are never passed here).
DIFF_BODY_CHARS = 1000


def _clip(raw):
    try:
        text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
    except Exception:
        text = "<undecodable body>"
    if len(text) <= DIFF_BODY_CHARS:
        return text
    return text[:DIFF_BODY_CHARS] + f"...<truncated {len(text) - DIFF_BODY_CHARS} chars>"


def diff_report(path, python_status, python_body, rust_status, rust_body):
    report = (
        f"DIFF GET {path} python={python_status} rust={rust_status}\n"
        f"  python_body={_clip(python_body)}\n"
        f"  rust_body={_clip(rust_body)}"
    )
    try:
        lines = first_diffs(json.loads(python_body), json.loads(rust_body))
    except (ValueError, TypeError):
        return report
    if lines:
        report += "\n  first diffs:\n" + "\n".join(f"    {line}" for line in lines)
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("ledger")
    ap.add_argument("--user-id", type=int, default=int(os.environ.get("ZENITH_SMOKE_USER_ID", "1")))
    args = ap.parse_args()
    token = hostauth.mint_access_token(args.user_id)
    with open(args.ledger) as fh:
        ledger = json.load(fh)
    routes = [
        r for r in ledger["routes"]
        if r["rust"] and r["covered"] and r["method"] == "GET" and r["path"] not in SKIP
    ]
    try:
        values = resolve_params(token)
    except ParamSourceError as exc:
        print(f"FAIL {exc}")
        sys.exit(1)
    failed = checked = 0
    for r in routes:
        tok = token if r["auth"] else None
        paths = concrete_paths(r["path"], values)
        if is_failed_skip(r["path"], paths):
            print(f"FAIL GET {r['path']}: must-probe route has no live values (refusing to skip)")
            failed += 1
            continue
        if not paths:
            print(f"SKIP GET {r['path']} (no live values for its path parameters)")
        for path in paths:
            same, report = probe(r["path"], path, tok, wait=wait_backend)
            print(report)
            failed += not same
            checked += 1
            if same and r["path"] in LATENCY_ROUTES:
                lat_ok, lat_report = check_latency(r["path"], path, tok, wait=wait_backend)
                print(lat_report)
                failed += not lat_ok
                checked += 1
    print(f"live parity: {checked - failed}/{checked} identical")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
