#!/usr/bin/env python3
"""
Monitor ZenithGrid warmup progress and alert on stalls/regressions.

Samples stream health telemetry every --interval seconds and exits with a distinct
status when a condition fires:
  0: COMPLETE (ready >= total - --allow-unready for 3 consecutive samples)
  3: ATTENTION (429s > 0, live_gaps > 0 for 10 samples, progress regression, or gaps not draining)
  4: EVALUATION STALLED (completed-evaluations counter unchanged for 10 samples, or backlog growing)
  2: PLATEAU (no new peak for 45 samples)
  5: too many failed samples in a row (10)

Decision logic is a pure function so it can be unit-tested.
Sampling (ssh/subprocess) is behind a small function that tests can mock.
Restarts are marked with "---" lines; only samples since the last restart are judged.
"""
import argparse
import datetime
import json
import re
import subprocess
import sys
import time


def sample_health(host: str) -> dict:
    """
    Fetch zenith:market-stream:health from Redis and evaluation-blocked count from journalctl.

    Returns:
        dict with 'health' (parsed JSON) and 'blocked' (int) or None on failure.
    """
    try:
        blocked = subprocess.run(
            [
                "ssh",
                "-o",
                "ConnectTimeout=10",
                host,
                "if systemctl --user is-active --quiet zenithgrid-trader.service 2>/dev/null; then "
                "journalctl --user -u zenithgrid-trader.service --since '1 min ago' --no-pager; "
                "else sudo journalctl -u zenithgrid-trader.service --since '1 min ago' --no-pager; fi "
                "| grep -c 'evaluation snapshot blocked'",
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        blocked_count = int(blocked.stdout.strip()) if blocked.returncode == 0 else 0
    except Exception:
        return None

    try:
        cmd_output = subprocess.run(
            [
                "ssh",
                "-o",
                "ConnectTimeout=10",
                host,
                "if command -v distrobox >/dev/null 2>&1 "
                "&& distrobox list 2>/dev/null | grep -q 'zenith-box'; then "
                "distrobox enter zenith-box -- redis-cli -p 6379 GET zenith:market-stream:health; "
                "else redis-cli -h 127.0.0.1 -p 6379 GET zenith:market-stream:health; fi",
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if cmd_output.returncode != 0:
            return None
        health = json.loads(cmd_output.stdout.strip())
        return {"health": health, "blocked": blocked_count}
    except Exception:
        return None


def format_sample(health: dict) -> str:
    """Format a parsed health sample into a one-line log entry."""
    if health is None:
        return "sample failed"

    h = health["health"]
    blocked = health["blocked"]
    w = h["warmup"]
    b = h["rest_budget"]
    r = h["repair"]
    e = h["shadow_evaluation"]

    timestamp = datetime.datetime.now(datetime.timezone.utc).strftime("%H:%M")
    capture_pending = e.get("capture_pending", 0)
    pending = e.get("pending", 0)
    parked = w.get("series_parked_exempt", 0)
    return (
        f"{timestamp} pct={w['progress_pct']} ready={w['series_ready']}/{w['series_total']} parked={parked} "
        f"warming={w['series_warming']} gap={w['series_gap']} "
        f"have={w['candles_have']}/{w['candles_needed']} "
        f"rate={w['rate_candles_per_minute']} eta={w['eta_seconds']} "
        f"limits={b['owner_limits']} eff={b['effective_max_requests_per_minute']} "
        f"429s={b['rate_limit_events']} live_gaps={r['active_live_gap_count']} "
        f"complete={w['complete']} eval_done={e['completed']} stale={e['stale']} "
        f"blocked/min={blocked} capture_pending={capture_pending} pending={pending}"
    )


def parse_sample(line: str) -> tuple or None:
    """
    Parse a formatted sample line into a tuple of (time, pct, ready, total, gap, 429s,
    live_gaps, complete_bool, eval_done, capture_pending, pending, parked).

    capture_pending, pending, and parked may be None if the line is in old
    format without these fields.
    Returns None if the line doesn't match (e.g., it's a restart marker or failed sample).
    """
    m = re.search(
        r"^(\d\d:\d\d) pct=([\d.]+) ready=(\d+)/(\d+) .*gap=(\d+)"
        r".*429s=(\d+) live_gaps=(\d+) complete=(\w+) eval_done=(\d+)",
        line,
    )
    if not m:
        return None

    # Extract new fields if present, otherwise None
    capture_pending = None
    pending = None
    cp_match = re.search(r"capture_pending=(\d+)", line)
    if cp_match:
        capture_pending = int(cp_match.group(1))
    # Match "pending=" but not "capture_pending=" (use word boundary or negative lookbehind)
    p_match = re.search(r"\bpending=(\d+)", line)
    if p_match:
        pending = int(p_match.group(1))
    parked = None
    parked_match = re.search(r"\bparked=(\d+)", line)
    if parked_match:
        parked = int(parked_match.group(1))

    return (
        m[1],
        float(m[2]),
        int(m[3]),
        int(m[4]),
        int(m[5]),
        int(m[6]),
        int(m[7]),
        m[8] == "True",
        int(m[9]),
        capture_pending,
        pending,
        parked,
    )


def decide_exit(samples: list) -> int or None:
    """
    Decide whether to exit and with which code, based on accumulated samples.
    Pure function so it can be unit-tested independently.

    Args:
        samples: list of parsed sample tuples (time, pct, ready, total, gap, 429s,
                 live_gaps, complete, eval_done, capture_pending, pending, parked)
                 collected since the last restart.

    Returns:
        exit code (0, 2, 3, 4, 5) or None to continue watching.
    """
    if not samples:
        return None

    last = samples[-1]
    complete_bool = last[7]

    # 0: COMPLETE
    if complete_bool:
        return 0
    if len(samples) >= 3:
        if all(samples[i][2] >= samples[i][3] - 41 for i in range(-3, 0)):
            return 0

    # 4: EVALUATION BACKLOG GROWING
    # Check if any sample has capture_pending >= 40000 (immediate alert)
    # Only check samples that have the new fields (len >= 11)
    if any(len(s) >= 11 and s[9] is not None and s[9] >= 40000 for s in samples):
        return 4

    # Or: capture_pending increasing for 5 samples and > 2000
    if len(samples) >= 5:
        last_5 = samples[-5:]
        capture_pending_values = [s[9] if len(s) >= 11 else None for s in last_5]
        # Check if all values are present (not None from old format)
        if all(v is not None for v in capture_pending_values):
            # Check if all last 5 samples are increasing AND last value > 2000
            if capture_pending_values[-1] > 2000:
                if all(
                    capture_pending_values[i] < capture_pending_values[i + 1]
                    for i in range(len(capture_pending_values) - 1)
                ):
                    return 4

    # 4: EVALUATION STALLED (eval_done unchanged for 10 samples)
    if len(samples) >= 10:
        eval_done_values = {samples[i][8] for i in range(-10, 0)}
        if len(eval_done_values) == 1:
            return 4

    # 3: 429s > 0
    if last[5] > 0:
        return 3

    # 3: live_gaps > 0 for 10 samples
    if len(samples) >= 10:
        if all(samples[i][6] > 0 for i in range(-10, 0)):
            return 3

    # 3: progress below (peak - 10) for 3 samples, but only after gaps settle (<= 100)
    # (restart gaps legitimately fall while draining; judge only post-drain)
    settled_idx = next((i for i, x in enumerate(samples) if x[4] <= 100), None)
    if settled_idx is not None:
        after_settled = samples[settled_idx:]
        if len(after_settled) >= 3:
            peak_after = max(after_settled[i][1] for i in range(len(after_settled)))
            if all(after_settled[i][1] < peak_after - 10 for i in range(-3, 0)):
                return 3

    # 3: gaps > 100 for 20 samples and not decreasing (restart gaps can take
    # ~15-20 min to drain and fluctuate while they do)
    if len(samples) >= 20:
        if all(samples[i][4] > 100 for i in range(-20, 0)):
            if samples[-1][4] >= samples[-20][4]:
                return 3

    # 2: PLATEAU (no new peak for 45 samples)
    if len(samples) >= 45:
        peak_last_15 = max(samples[i][1] for i in range(-15, 0))
        peak_45_to_15 = max(samples[i][1] for i in range(-45, -15))
        if peak_last_15 <= peak_45_to_15:
            return 2

    return None


def run(host: str, interval: int, log_path: str, allow_unready: int = 41) -> int:
    """
    Main loop: sample every interval seconds, log results, check exit conditions.

    Returns:
        exit code (0-5)
    """
    samples = []
    failed_count = 0

    # Write restart marker
    try:
        with open(log_path, "a") as f:
            f.write("---\n")
    except Exception as e:
        print(f"Failed to write restart marker to {log_path}: {e}", file=sys.stderr)
        return 5

    while True:
        try:
            health = sample_health(host)
        except subprocess.TimeoutExpired:
            health = None
        line = format_sample(health)
        print(line, flush=True)

        # Write to log
        try:
            with open(log_path, "a") as f:
                f.write(line + "\n")
        except Exception as e:
            print(f"Failed to write to {log_path}: {e}", file=sys.stderr)
            return 5

        # Parse and decide
        parsed = parse_sample(line)
        if parsed is None:
            failed_count += 1
            if failed_count >= 10:
                return 5
            time.sleep(interval)
            continue

        failed_count = 0
        samples.append(parsed)

        exit_code = decide_exit(samples)
        if exit_code is not None:
            return exit_code

        time.sleep(interval)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--host",
        default="fedora.local",
        help="SSH host to sample (default: fedora.local)",
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=60,
        help="Seconds between samples (default: 60)",
    )
    parser.add_argument(
        "--log",
        required=True,
        help="Path to append log lines to",
    )
    parser.add_argument(
        "--allow-unready",
        type=int,
        default=41,
        help="Unready threshold for COMPLETE (default: 41)",
    )
    args = parser.parse_args()

    exit_code = run(args.host, args.interval, args.log, args.allow_unready)
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
