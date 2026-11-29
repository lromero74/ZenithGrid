#!/usr/bin/env python3
"""ZenithGrid trader slowdown watchdog (non-AI). Runs every 5 min from a systemd user timer on fedora.

Restarts the trader only when it is provably starved for a sustained period, with safety rails,
and logs every check + action as JSON lines so nothing is assumed fixed:
  ~/zenith-watchdog/watchdog.log   (also echoed to the journal)

Bad check = trader health unreachable, OR >= STALE_FRACTION of bots report stale cycles,
OR the event-loop lag sampler reports a sustained lag.
Restart only if: BAD_CHECKS_TO_ACT consecutive bad checks, no pending orders, >= COOLDOWN since
the last watchdog restart, and < MAX_RESTARTS_PER_DAY today. Otherwise it logs why it held off;
hitting the daily cap logs CRITICAL and stops restarting (a human must look).
"""
import datetime as dt
import fcntl
import json
import os
import subprocess
import time
import urllib.request

HEALTH_URL = "http://127.0.0.1:8101/api/health"
STALE_FRACTION = 0.5
BAD_CHECKS_TO_ACT = 3
COOLDOWN_SECONDS = 2 * 3600
MAX_RESTARTS_PER_DAY = 3
WARMUP_GRACE_SECONDS = 90 * 60
MIN_BOTS_REPORTING = 8
HOME = os.path.expanduser("~")
DIR = os.path.join(HOME, "zenith-watchdog")
STATE = os.path.join(DIR, "state.json")
LOG = os.path.join(DIR, "watchdog.log")
PSQL = ["distrobox", "enter", "zenith-box", "--", "/usr/pgsql-16/bin/psql", "-h", "/tmp", "-p", "5433",
        "-U", "louis", "-d", "zenithgrid", "-Atc"]


def log(event, **kw):
    rec = {"ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "event": event, **kw}
    line = json.dumps(rec, sort_keys=True)
    print(line, flush=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")


def load_state():
    try:
        with open(STATE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"bad_streak": 0, "last_restart": 0, "restarts": {}}


def save_state(s):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(s, f)
    os.replace(tmp, STATE)


def health():
    try:
        with urllib.request.urlopen(HEALTH_URL, timeout=15) as r:
            return json.load(r)
    except Exception as e:  # unreachable counts as bad
        return {"_error": f"{type(e).__name__}: {e}"}


def assess(h):
    if "_error" in h:
        return True, {"reason": "health_unreachable", "error": h["_error"]}
    cycles = h.get("bot_cycles") or {}
    vals = list(cycles.values()) if isinstance(cycles, dict) else list(cycles)
    total = len(vals)
    stale = sum(1 for v in vals if isinstance(v, dict) and v.get("stale"))
    lag = h.get("event_loop_lag") or {}
    frac = (stale / total) if total else 0.0
    m = {"bots": total, "stale": stale, "stale_frac": round(frac, 2), "lag_max_s": lag.get("max_s"),
         "lag_sustained": bool(lag.get("sustained")), "version": h.get("version"), "started_at": h.get("started_at")}
    # Never judge during warmup (first cycles after a restart are legitimately slow) or on too few bots:
    # a 2026-10-04 false restart came from 3 of 6 bots "stale" 20 minutes after a deploy.
    uptime = None
    try:
        started = dt.datetime.fromisoformat(str(h.get("started_at")).replace("Z", "+00:00"))
        if started.tzinfo is None:
            started = started.replace(tzinfo=dt.timezone.utc)
        uptime = (dt.datetime.now(dt.timezone.utc) - started).total_seconds()
    except (TypeError, ValueError):
        pass
    m["uptime_s"] = int(uptime) if uptime is not None else None
    if uptime is not None and uptime < WARMUP_GRACE_SECONDS:
        m["reason"] = "warmup_grace"
        return False, m
    if total < MIN_BOTS_REPORTING and not m["lag_sustained"]:
        m["reason"] = "too_few_bots_reporting"
        return False, m
    bad = (total > 0 and frac >= STALE_FRACTION) or m["lag_sustained"]
    m["reason"] = ("stale_cycles" if total and frac >= STALE_FRACTION else "") + (
        "+sustained_lag" if m["lag_sustained"] else "")
    return bad, m


def pending_orders():
    try:
        out = subprocess.run(PSQL + ["select count(*) from trading.pending_orders where status in "
                                     "('pending','open');"], capture_output=True, text=True, timeout=60)
        return int(out.stdout.strip().splitlines()[-1])
    except Exception as e:
        log("pending_check_failed", error=str(e))
        return None


PROFILE_EVERY_SECONDS = 3600
PYSPY = os.path.join(HOME, ".local/bin/py-spy")


def profile(label):
    """15s read-only py-spy sample of the trader; logs top inclusive app frames (evidence for root cause)."""
    try:
        pid = subprocess.run(["distrobox", "enter", "zenith-box", "--", "pgrep", "-f",
                              "uvicorn app.main:app --host 127.0.0.1 --port 8101"],
                             capture_output=True, text=True, timeout=60).stdout.split()[0]
        out = os.path.join(DIR, f"prof-{int(time.time())}-{label}.txt")
        subprocess.run(["distrobox", "enter", "zenith-box", "--", PYSPY, "record", "-p", pid, "-d", "15",
                        "-r", "50", "-f", "raw", "-o", out, "--nonblocking"],
                       capture_output=True, text=True, timeout=180)
        incl, tot = {}, 0
        for line in open(out):
            stack, _, n = line.rstrip().rpartition(" ")
            if not n.isdigit():
                continue
            tot += int(n)
            for f in {x.rsplit(":", 1)[0] for x in stack.split(";") if "app/" in x}:
                incl[f] = incl.get(f, 0) + int(n)
        top = sorted(incl.items(), key=lambda kv: -kv[1])[:8]
        log("profile", label=label, samples=tot, busy_pct=round(tot * 100 / 750, 1), file=out,
            top=[f"{v * 100 // max(tot, 1)}% {k[:90]}" for k, v in top])
    except Exception as e:
        log("profile_failed", label=label, error=str(e))


def main():
    os.makedirs(DIR, exist_ok=True)
    # Mutual exclusion: the restart path can outlive the 5-minute timer, and two overlapping runs
    # could both pass the rails and double-restart. The lock lives as long as this fd (released on exit).
    lock_fd = os.open(os.path.join(DIR, "state.lock"), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(lock_fd)
        log("skipped", note="another run in progress")
        return 0
    try:
        return _run()
    finally:
        os.close(lock_fd)


def _run():
    s = load_state()
    if time.time() - s.get("last_profile", 0) >= PROFILE_EVERY_SECONDS:
        profile("hourly")
        s["last_profile"] = time.time()
    bad, m = assess(health())
    s["bad_streak"] = s.get("bad_streak", 0) + 1 if bad else 0
    log("check", bad=bad, bad_streak=s["bad_streak"], **m)
    if s["bad_streak"] >= BAD_CHECKS_TO_ACT:
        today = dt.date.today().isoformat()
        n_today = s.get("restarts", {}).get(today, 0)
        since_last = time.time() - s.get("last_restart", 0)
        po = pending_orders()
        if n_today >= MAX_RESTARTS_PER_DAY:
            log("CRITICAL_daily_cap_reached", restarts_today=n_today,
                note="not restarting; human attention needed", **m)
        elif since_last < COOLDOWN_SECONDS:
            log("hold_cooldown", seconds_since_last_restart=int(since_last), **m)
        elif po is None or po > 0:
            log("hold_pending_orders", pending_orders=po, **m)
        else:
            profile("pre_restart")
            log("restarting_trader", restarts_today=n_today + 1, **m)
            r = subprocess.run(["python3", os.path.join(HOME, "ZenithGrid/deployment/zgctl.py"), "restart",
                                "trader", "--yes"], capture_output=True, text=True, timeout=900,
                               cwd=os.path.join(HOME, "ZenithGrid"))
            ok = r.returncode == 0
            s["last_restart"] = time.time()
            s.setdefault("restarts", {})[today] = n_today + 1
            s["bad_streak"] = 0
            log("restart_result", ok=ok, rc=r.returncode, tail=(r.stdout + r.stderr)[-400:])
    save_state(s)
    return 0


if __name__ == "__main__":
    main()
