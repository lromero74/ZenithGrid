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
IGNORE = {
    "/api/health": {"started_at"},
    "/api/health/version": {"started_at"},
    "/api/": {"startup_time"},
}
UNORDERED = {"/api/auth/me": {"groups", "permissions"}}
# Verified GETs that are not safe or not meaningful to replay live.
SKIP: set = set()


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
    if isinstance(data, dict):
        for k in IGNORE.get(path, ()):
            data.pop(k, None)
        for k in UNORDERED.get(path, ()):
            if isinstance(data.get(k), list):
                data[k] = sorted(data[k], key=lambda x: json.dumps(x, sort_keys=True))
    return data


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("ledger")
    ap.add_argument("--user-id", type=int, default=int(os.environ.get("ZENITH_SMOKE_USER_ID", "1")))
    args = ap.parse_args()
    token = hostauth.mint_access_token(args.user_id)
    routes = [
        r for r in json.load(open(args.ledger))["routes"]
        if r["rust"] and r["covered"] and r["method"] == "GET" and "{" not in r["path"]
        and r["path"] not in SKIP
    ]
    failed = 0
    for r in routes:
        tok = token if r["auth"] else None
        (ps, pb), (rs, rb) = fetch(8100, r["path"], tok), fetch(8200, r["path"], tok)
        same = ps == rs and normalize(r["path"], pb) == normalize(r["path"], rb)
        print(f"{'OK  ' if same else 'DIFF'} GET {r['path']} python={ps} rust={rs}")
        failed += not same
    print(f"live parity: {len(routes) - failed}/{len(routes)} identical")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
