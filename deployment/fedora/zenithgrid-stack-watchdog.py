#!/usr/bin/env python3
"""ZenithGrid postgres+redis stack watchdog (oneshot, timer-driven).

Gap (prod incident 2026-10-15): zenithgrid-postgres and zenithgrid-redis were
cleanly STOPPED and stayed down 12h. Restart=on-failure never fires on a clean
stop, and the trader watchdog never checks data services, so nothing noticed.

This watchdog STARTs (never stops or restarts) whatever is inactive, postgres
before redis. Probes run via `distrobox enter zenith-box` (psql and
valkey-cli exist only inside the container): psql -h /tmp -p 5433
-U louis -d zenithgrid -Atc "SELECT 1" for postgres, valkey-cli
-h 127.0.0.1 -p 6379 ping for redis, plus `systemctl --user is-active`
unit states. JSON log lines go to stdout. A daily start cap plus a cooldown between
starts avoids start-loop hammering. Exit code is always 0 so the timer stays
green; failures are reported in the JSON lines, not the exit status.
"""

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone

PG_UNIT = "zenithgrid-postgres.service"
REDIS_UNIT = "zenithgrid-redis.service"

PG_HOST = "/tmp"
PG_PORT = 5433
REDIS_PORT = 6379

# Hammering guards: at most this many starts per UTC day, and at least this
# many seconds between starts.
MAX_STARTS_PER_DAY = 20
COOLDOWN_SEC = 300

STATE_DIR = os.path.join(os.path.expanduser("~"), ".local", "share", "zenithgrid-stack-watchdog")
STATE_FILE = os.path.join(STATE_DIR, "state.json")


def log(event, **fields):
    fields.setdefault("ts", datetime.now(timezone.utc).isoformat())
    fields.setdefault("event", event)
    print(json.dumps(fields), flush=True)


def decide(pg_unit_active, pg_probe_ok, redis_unit_active, redis_probe_ok):
    """Pure decision: which units to START, postgres first. Never stops."""
    starts = []
    if not pg_unit_active or not pg_probe_ok:
        starts.append(PG_UNIT)
    if not redis_unit_active or not redis_probe_ok:
        starts.append(REDIS_UNIT)
    return starts


def filter_by_limits(desired, now, state):
    """Apply daily cap + cooldown. Returns the allowed subset of desired."""
    if not desired:
        return []
    day_start = now - (now % 86400)
    recent = [t for t in state.get("starts", []) if t >= day_start]
    if len(recent) >= MAX_STARTS_PER_DAY:
        log("cap_reached", starts_today=len(recent), skipped=desired)
        return []
    if now - state.get("last_start", 0) < COOLDOWN_SEC:
        log("cooldown", last_start=state.get("last_start", 0), skipped=desired)
        return []
    return desired


def load_state():
    try:
        with open(STATE_FILE) as f:
            state = json.load(f)
        if isinstance(state, dict):
            return {"starts": state.get("starts", []), "last_start": state.get("last_start", 0)}
    except (OSError, ValueError):
        pass
    return {"starts": [], "last_start": 0}


def save_state(state):
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(STATE_FILE, "w") as f:
            json.dump(state, f)
    except OSError as exc:
        log("state_save_failed", error=str(exc))


def unit_active(unit):
    try:
        out = subprocess.run(
            ["systemctl", "--user", "is-active", unit],
            capture_output=True, text=True, timeout=15,
        )
        return out.stdout.strip() == "active"
    except (OSError, subprocess.SubprocessError):
        return False


DISTROBOX_PREFIX = ["distrobox", "enter", "zenith-box", "--"]

PG_BIN = "/usr/pgsql-16/bin/psql"
PG_USER = "louis"
PG_DB = "zenithgrid"

REDIS_BIN = "/usr/bin/valkey-cli"
REDIS_HOST = "127.0.0.1"


def build_pg_cmd(host=PG_HOST, port=PG_PORT):
    """psql lives only inside zenith-box; probe via distrobox enter."""
    return DISTROBOX_PREFIX + [
        PG_BIN, "-h", host, "-p", str(port),
        "-U", PG_USER, "-d", PG_DB, "-Atc", "SELECT 1",
    ]


def build_redis_cmd(port=REDIS_PORT):
    """valkey-cli lives only inside zenith-box; probe via distrobox enter."""
    return DISTROBOX_PREFIX + [
        REDIS_BIN, "-h", REDIS_HOST, "-p", str(port), "ping",
    ]


def probe_postgres(host=PG_HOST, port=PG_PORT):
    try:
        out = subprocess.run(
            build_pg_cmd(host, port),
            capture_output=True, text=True, timeout=15,
        )
        return out.returncode == 0 and out.stdout.strip() == "1"
    except (OSError, subprocess.SubprocessError):
        return False


def probe_redis(port=REDIS_PORT):
    try:
        out = subprocess.run(
            build_redis_cmd(port),
            capture_output=True, text=True, timeout=15,
        )
        return out.returncode == 0 and out.stdout.strip().upper() == "PONG"
    except (OSError, subprocess.SubprocessError):
        return False


def start_unit(unit):
    try:
        out = subprocess.run(
            ["systemctl", "--user", "start", unit],
            capture_output=True, text=True, timeout=120,
        )
        ok = out.returncode == 0
        log("start", unit=unit, ok=ok, stderr=out.stderr.strip()[-500:] if not ok else "")
        return ok
    except (OSError, subprocess.SubprocessError) as exc:
        log("start", unit=unit, ok=False, error=str(exc))
        return False


def main():
    try:
        pg_active = unit_active(PG_UNIT)
        pg_ok = probe_postgres()
        redis_active = unit_active(REDIS_UNIT)
        redis_ok = probe_redis()
        log("check", pg_unit_active=pg_active, pg_probe_ok=pg_ok,
            redis_unit_active=redis_active, redis_probe_ok=redis_ok)
        desired = decide(pg_active, pg_ok, redis_active, redis_ok)
        if not desired:
            log("healthy")
            return 0
        now = time.time()
        state = load_state()
        allowed = filter_by_limits(desired, now, state)
        for unit in allowed:
            if start_unit(unit):
                state["starts"].append(time.time())
                state["last_start"] = state["starts"][-1]
        save_state(state)
        if len(allowed) < len(desired):
            log("deferred", started=allowed, skipped=[u for u in desired if u not in allowed])
        return 0
    except Exception as exc:  # timer must stay green; report, don't fail
        log("watchdog_error", error=str(exc))
        return 0


if __name__ == "__main__":
    sys.exit(main())
