#!/usr/bin/env python3
"""Per-deploy performance comparison: Python (:8100) vs Rust (:8200).

Runs ON the prod host after activation (stdlib only). For every route that is
verified in the shipped ledger and safe to repeat (GET, no path params;
authenticated as the smoke user when the route needs auth), it sends the same bounded load to both
backends directly (bypassing nginx) and reports latency percentiles,
throughput, and process RSS. Load is deliberately modest (default 400
requests at concurrency 8 per route per backend) so trading is unaffected.

Output: one JSON document on stdout.
"""

import argparse
import http.client
import json
import os
import statistics
import subprocess
import sys
import threading
import time


def rss_kb(port: int):
    """Resident memory of the process listening on ``port`` (KiB) or None."""
    try:
        out = subprocess.run(["ss", "-ltnpH", f"sport = :{port}"], capture_output=True, text=True).stdout
        pid = out.split("pid=")[1].split(",")[0]
        for line in open(f"/proc/{pid}/status"):
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    except Exception:
        return None
    return None


def bench(port: int, path: str, total: int, concurrency: int, warmup: int, token=None) -> dict:
    lat = []
    errors = 0
    lock = threading.Lock()
    per_worker = total // concurrency

    def worker(n):
        nonlocal errors
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        local = []
        for _ in range(n):
            t = time.perf_counter()
            try:
                conn.request("GET", path, headers={"Authorization": f"Bearer {token}"} if token else {})
                r = conn.getresponse()
                r.read()
                ok = r.status < 500
            except Exception:
                ok = False
                conn.close()
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            dt = (time.perf_counter() - t) * 1000
            with lock:
                if ok:
                    local.append(dt)
                else:
                    errors += 1
        conn.close()
        with lock:
            lat.extend(local)

    worker(warmup)
    lat.clear()
    errors = 0
    threads = [threading.Thread(target=worker, args=(per_worker,)) for _ in range(concurrency)]
    t0 = time.perf_counter()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wall = time.perf_counter() - t0
    lat.sort()

    def pct(p):
        return round(lat[min(len(lat) - 1, int(len(lat) * p))], 3) if lat else None

    return {
        "requests": len(lat), "errors": errors,
        "p50_ms": pct(0.50), "p95_ms": pct(0.95), "p99_ms": pct(0.99),
        "mean_ms": round(statistics.fmean(lat), 3) if lat else None,
        "rps": round(len(lat) / wall, 1) if wall else None,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("ledger")
    ap.add_argument("--tag", required=True)
    ap.add_argument("--requests", type=int, default=400)
    ap.add_argument("--concurrency", type=int, default=8)
    ap.add_argument("--warmup", type=int, default=20)
    args = ap.parse_args()
    ledger = json.load(open(args.ledger))
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import hostauth

    token = hostauth.mint_access_token(int(os.environ.get("ZENITH_SMOKE_USER_ID", "1")), ttl_seconds=900)
    import live_parity

    values = live_parity.resolve_params(token)
    routes = [
        r for r in ledger["routes"]
        if r["rust"] and r["covered"] and r["method"] == "GET" and r["path"] not in live_parity.SKIP
    ]
    result = {
        "tag": args.tag,
        "measured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "ledger": ledger["summary"],
        "load": {"requests": args.requests, "concurrency": args.concurrency},
        "routes": {},
    }
    for r in routes:
        tok = token if r["auth"] else None
        paths = live_parity.concrete_paths(r["path"], values)
        if not paths:
            continue
        # One representative concrete path per templated route.
        result["routes"][r["path"]] = {
            "python": bench(8100, paths[0], args.requests, args.concurrency, args.warmup, tok),
            "rust": bench(8200, paths[0], args.requests, args.concurrency, args.warmup, tok),
        }
    result["rss_kb"] = {"python_web": rss_kb(8100), "rust": rss_kb(8200)}
    json.dump(result, sys.stdout, indent=1)
    print()


if __name__ == "__main__":
    main()
