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
import os
import sys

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
}
UNORDERED = {"/api/auth/me": {"groups", "permissions"}}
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
PARAM_SOURCES = {"bot_id": ("/api/bots/", "id")}
MAX_IDS_PER_PARAM = 3


def resolve_params(token):
    values = {}
    for name, (path, field) in PARAM_SOURCES.items():
        status, body = fetch(8100, path, token)
        try:
            rows = json.loads(body) if status == 200 else []
        except ValueError:
            rows = []
        if isinstance(rows, dict):
            rows = next((v for v in rows.values() if isinstance(v, list)), [])
        values[name] = [str(r[field]) for r in rows if isinstance(r, dict) and field in r][:MAX_IDS_PER_PARAM]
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


def fetch(port, path, token):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    conn.request("GET", path, headers=headers)
    r = conn.getresponse()
    body = r.read()
    conn.close()
    return r.status, body


def normalize(path, body):
    try:
        data = json.loads(body)
    except ValueError:
        return body
    items = data if isinstance(data, list) else [data] if isinstance(data, dict) else []
    for item in items:
        for k in IGNORE.get(path, ()):
            item.pop(k, None)
        for k in UNORDERED.get(path, ()):
            if isinstance(item.get(k), list):
                item[k] = sorted(item[k], key=lambda x: json.dumps(x, sort_keys=True))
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
# (live balances/prices/counters). On a DIFF these — and only these — are
# re-probed back-to-back; anything structural still fails. (C-092.)
VOLATILE = {
    "/api/account/aggregate-value",
    "/api/account/balances",
    "/api/performance/summary",
}
REPROBE_ATTEMPTS = 3


def strict_close(a, b):
    """Structure + keys + JSON types exactly; numerics within tolerance.

    Unlike _close, an int and a float never match even at equal value (the
    backends emitted different JSON types — a real serialization divergence),
    and bools never match numbers. Ints and floats each get the same relative
    tolerance (counters move live too); everything else must be identical.
    """
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, int) and isinstance(b, int):
        if a == b:
            return True
        spread = max(abs(a), abs(b))
        return spread != 0 and abs(a - b) <= max(FLOAT_REL_TOL * spread, FLOAT_ABS_TOL)
    if isinstance(a, float) and isinstance(b, float):
        if a == b:
            return True
        spread = max(abs(a), abs(b))
        return spread != 0 and abs(a - b) <= max(FLOAT_REL_TOL * spread, FLOAT_ABS_TOL)
    if isinstance(a, dict) and isinstance(b, dict):
        return set(a) == set(b) and all(strict_close(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(strict_close(x, y) for x, y in zip(a, b))
    return type(a) is type(b) and a == b


def strict_equal(path, first, second):
    return strict_close(normalize(path, first), normalize(path, second))


def probe(template, path, token, fetcher=fetch):
    """Fetch one path from both backends; (same: bool, report: str).

    Volatile routes compare strict from the first fetch and, on a 200/200
    body DIFF, re-probe back-to-back up to REPROBE_ATTEMPTS total pairs so a
    live-numbers race can settle. Status mismatches and non-volatile routes
    never re-probe; a persistent DIFF logs both (truncated) bodies.
    """
    (ps, pb), (rs, rb) = fetcher(8100, path, token), fetcher(8200, path, token)
    strict = template in VOLATILE
    first_ok = strict_equal(template, pb, rb) if strict else bodies_equal(template, pb, rb)
    if ps == rs and first_ok:
        return True, f"OK   GET {path} python={ps} rust={rs}"
    if strict and ps == rs == 200:
        for _ in range(REPROBE_ATTEMPTS - 1):
            (ps, pb), (rs, rb) = fetcher(8100, path, token), fetcher(8200, path, token)
            if ps == rs == 200 and strict_equal(template, pb, rb):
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
    return (
        f"DIFF GET {path} python={python_status} rust={rust_status}\n"
        f"  python_body={_clip(python_body)}\n"
        f"  rust_body={_clip(rust_body)}"
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("ledger")
    ap.add_argument("--user-id", type=int, default=int(os.environ.get("ZENITH_SMOKE_USER_ID", "1")))
    args = ap.parse_args()
    token = hostauth.mint_access_token(args.user_id)
    routes = [
        r for r in json.load(open(args.ledger))["routes"]
        if r["rust"] and r["covered"] and r["method"] == "GET" and r["path"] not in SKIP
    ]
    values = resolve_params(token)
    failed = checked = 0
    for r in routes:
        tok = token if r["auth"] else None
        paths = concrete_paths(r["path"], values)
        if not paths:
            print(f"SKIP GET {r['path']} (no live values for its path parameters)")
        for path in paths:
            same, report = probe(r["path"], path, tok)
            print(report)
            failed += not same
            checked += 1
    print(f"live parity: {checked - failed}/{checked} identical")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
