"""Launch a freshly built binary, verify it serves, then shut it down.

Replaces the old bash verify blocks (background subshell + grep polling +
kill/pkill cleanup), whose Unix job-control assumptions break on Windows:
Git Bash `kill` may only take down the subshell while the native .exe child
survives with its working directory locked, so the later `rm -rf` fails with
"Device or resource busy". subprocess gives us real cross-platform process
handles instead, and directory cleanup is best-effort (a leftover temp dir
never fails a build whose verification already passed).

Usage (installer):
  python verify-binary.py --binary BIN --cwd-new-tmp --args --no-browser
      --url-pattern 'http://127\\.0\\.0\\.1:[0-9]+/\\?token=[A-Za-z0-9_-]+'
      --expect-content ZenithGrid

Usage (app server):
  python verify-binary.py --binary BIN --cwd DIR
      --poll-url http://127.0.0.1:8100/api/health --expect-content '"status":"ok"'
      --also-get http://127.0.0.1:8100/ --also-expect '<div id="root"'

Exit codes: 0 verified; 1 verification failed (log tail printed, workdir
kept for inspection); 2 bad usage.
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request


def _no_proxy_opener():
    # Localhost must never go through a proxy: CI runners may set
    # HTTP(S)_PROXY globally, and a proxy refusing localhost tunnels looks
    # exactly like a dead server ("connection closed without response").
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


_OPENER = _no_proxy_opener()


def _get(url, timeout=10):
    with _OPENER.open(url, timeout=timeout) as r:
        return r.status, r.read().decode("utf-8", "replace")


def _tail(path, n=60):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return "\n".join(f.read().splitlines()[-n:])
    except Exception as e:
        return f"(could not read log: {e})"


def _terminate(proc, name, timeout=15):
    """Terminate, escalate, then give up (caller decides). Returns True if
    the process is gone."""
    try:
        proc.terminate()
    except Exception:
        pass
    try:
        proc.wait(timeout=timeout)
        return True
    except Exception:
        pass
    try:
        proc.kill()
    except Exception:
        pass
    try:
        proc.wait(timeout=10)
        return True
    except Exception:
        print(f"warning: {name} (pid {proc.pid}) would not die; leaving it running",
              flush=True)
        return False


def _rmtree_best_effort(path, tries=5):
    for _ in range(tries):
        try:
            shutil.rmtree(path)
            return True
        except Exception:
            time.sleep(1)
    return os.path.isdir(path) is False


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--binary", required=True)
    ap.add_argument("--cwd", default=None,
                    help="working directory to launch in (created if --cwd-new-tmp)")
    ap.add_argument("--cwd-new-tmp", action="store_true",
                    help="create a fresh temp working directory")
    ap.add_argument("--args", nargs=argparse.REMAINDER, default=[],
                    help="arguments for the binary (after -- )")
    ap.add_argument("--env", action="append", default=[],
                    help="extra KEY=VALUE env vars (repeatable)")
    ap.add_argument("--url-pattern", default=None,
                    help="regex to find in stdout log; first match is fetched")
    ap.add_argument("--poll-url", default=None,
                    help="poll this URL until HTTP 200 instead of scanning the log")
    ap.add_argument("--expect-content", default=None,
                    help="required substring of the fetched page")
    ap.add_argument("--also-get", default=None,
                    help="second URL to fetch after the first check passes")
    ap.add_argument("--also-expect", default=None,
                    help="required substring of the second URL's body")
    ap.add_argument("--timeout", type=int, default=60)
    args = ap.parse_args(argv)

    if bool(args.url_pattern) == bool(args.poll_url):
        print("error: exactly one of --url-pattern or --poll-url is required",
              file=sys.stderr)
        return 2
    if args.cwd_new_tmp:
        workdir = tempfile.mkdtemp(prefix="zenithgrid-verify-")
    elif args.cwd:
        workdir = args.cwd
        os.makedirs(workdir, exist_ok=True)
    else:
        print("error: one of --cwd or --cwd-new-tmp is required", file=sys.stderr)
        return 2

    log_path = os.path.join(workdir, "verify-run.log")
    env = dict(os.environ)
    for item in args.env:
        if "=" in item:
            k, v = item.split("=", 1)
            env[k] = v

    cmd = [args.binary] + [a for a in args.args if a != "--"]
    logf = open(log_path, "w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(cmd, cwd=workdir, stdout=logf, stderr=subprocess.STDOUT,
                            env=env)
    target_url = None

    def fetch_until_ok(url, budget):
        """GET with retries until HTTP 200 or the budget runs out. A fresh
        server often prints its URL before it is ready to accept connections
        (especially on Windows), so a single fetch proves nothing."""
        deadline = time.monotonic() + budget
        last_err = "timed out waiting"
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                code = proc.returncode
                return None, f"binary exited (code {code}) while waiting for {url}"
            try:
                return _get(url, timeout=5), None
            except Exception as e:  # noqa: BLE001 - any fetch failure, retry
                last_err = e
                time.sleep(1)
        return None, f"gave up after {budget}s: {last_err}"

    deadline = time.monotonic() + args.timeout
    try:
        if args.url_pattern:
            pattern = re.compile(args.url_pattern)
            while time.monotonic() < deadline:
                try:
                    with open(log_path, encoding="utf-8", errors="replace") as f:
                        blob = f.read()
                except OSError:
                    blob = ""
                m = pattern.search(blob)
                if m:
                    target_url = m.group(0)
                    break
                if proc.poll() is not None:
                    print(f"error: binary exited early with code {proc.returncode}; log tail:",
                          flush=True)
                    print("\n".join(blob.splitlines()[-40:]))
                    return 1
                time.sleep(1)
            else:
                print("error: pattern never appeared in log; log tail:", flush=True)
                try:
                    with open(log_path, encoding="utf-8", errors="replace") as f:
                        print("\n".join(f.read().splitlines()[-40:]))
                except OSError as e:
                    print(f"(could not read log: {e})")
                return 1
        else:
            target_url = args.poll_url
            ok = False
            while time.monotonic() < deadline:
                try:
                    status, _ = _get(target_url, timeout=5)
                    if status == 200:
                        ok = True
                        break
                except Exception:
                    pass
                if proc.poll() is not None:
                    print(f"error: binary exited early with code {proc.returncode}",
                          flush=True)
                    print(f"--- server log tail ({log_path}) ---", flush=True)
                    print(_tail(log_path), flush=True)
                    return 1
                time.sleep(2)
            if not ok:
                print(f"error: {target_url} never returned HTTP 200", flush=True)
                return 1

        got, err = fetch_until_ok(target_url, max(args.timeout, 30))
        if err is not None:
            print(f"error: fetching {target_url} failed: {err}", flush=True)
            print(f"--- server log tail ({log_path}) ---", flush=True)
            print(_tail(log_path), flush=True)
            return 1
        status, body = got
        if args.expect_content and args.expect_content not in body:
            print(f"error: expected content not found in {target_url} "
                  f"(HTTP {status})", flush=True)
            return 1
        print(f"verified: {target_url} served expected content (HTTP {status})",
              flush=True)

        if args.also_get:
            got2, err2 = fetch_until_ok(args.also_get, 30)
            if err2 is not None:
                print(f"error: fetching {args.also_get} failed: {err2}", flush=True)
                print(f"--- server log tail ({log_path}) ---", flush=True)
                print(_tail(log_path), flush=True)
                return 1
            status2, body2 = got2
            if args.also_expect and args.also_expect not in body2:
                print(f"error: expected content not found in {args.also_get} "
                      f"(HTTP {status2})", flush=True)
                return 1
            print(f"verified: {args.also_get} OK (HTTP {status2})", flush=True)
        return 0
    finally:
        _terminate(proc, os.path.basename(args.binary))
        try:
            logf.close()
        except Exception:
            pass
        if args.cwd_new_tmp:
            try:
                still_there = not _rmtree_best_effort(workdir)
            except Exception:
                still_there = True
            if still_there:
                print(f"warning: could not remove temp dir {workdir}; leaving it behind",
                      flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
