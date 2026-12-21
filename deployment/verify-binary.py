"""Launch a freshly built binary, verify it serves, then shut it down.

Replaces the old bash verify blocks (background subshell + grep polling +
kill/pkill cleanup), whose Unix job-control assumptions break on Windows:
Git Bash `kill` may only take down the subshell while the native .exe child
survives with its working directory locked, so the later `rm -rf` fails with
"Device or resource busy". subprocess gives us real cross-platform process
handles instead, and directory cleanup is best-effort (a leftover temp dir
never fails a build whose verification already passed).

Usage (installer):
  python verify-binary.py --binary BIN --cwd-new-tmp
      --url-pattern 'http://127\\.0\\.0\\.1:[0-9]+/\\?token=[A-Za-z0-9_-]+'
      --expect-content ZenithGrid --args --no-browser

Usage (app server):
  python verify-binary.py --binary BIN --cwd DIR
      --poll-url http://127.0.0.1:8100/api/health --expect-content '"status":"ok"'
      --also-get http://127.0.0.1:8100/ --also-expect '<div id="root"'

Exit codes: 0 verified; 1 verification failed; 2 bad usage.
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


def _report(message, **kwargs):
    """Keep one-time wizard tokens out of CI output, including subprocess log tails."""
    print(re.sub(r"([?&]token=)[^&\s]+", r"\1[redacted]", message), **kwargs)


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


def _terminate(proc, timeout=15):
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
    if os.name == "nt":
        # TerminateProcess reaches only the direct child on Windows. A
        # verified server's surviving children keep the built executable
        # locked, and the packaging step then cannot read it (the Dec 17,
        # 2026 Windows installer build lost its app zip exactly this way).
        # Kill the whole tree before escalating to kill().
        try:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True, timeout=10, check=False)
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
        _report(f"warning: process {proc.pid} would not die; leaving it running",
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
        _report("error: exactly one of --url-pattern or --poll-url is required",
                file=sys.stderr)
        return 2
    if args.cwd_new_tmp:
        workdir = tempfile.mkdtemp(prefix="zenithgrid-verify-")
    elif args.cwd:
        workdir = args.cwd
        os.makedirs(workdir, exist_ok=True)
    else:
        _report("error: one of --cwd or --cwd-new-tmp is required", file=sys.stderr)
        return 2

    log_path = os.path.join(workdir, "verify-run.log")
    env = dict(os.environ)
    for item in args.env:
        if "=" in item:
            k, v = item.split("=", 1)
            env[k] = v

    cmd = [args.binary] + [a for a in args.args if a != "--"]
    logf = open(log_path, "w", encoding="utf-8", errors="replace")
    proc = None
    deadline = time.monotonic() + args.timeout

    def fetch_until_ok(url):
        """Retry until HTTP 200, the process exits, or the shared deadline."""
        last_err = "timed out waiting"
        while time.monotonic() < deadline:
            if proc is not None and proc.poll() is not None:
                return None, f"binary exited (code {proc.returncode}) while waiting for {url}"
            try:
                response = _get(url, timeout=min(5, max(0.1, deadline - time.monotonic())))
                if response[0] == 200:
                    return response, None
                last_err = f"HTTP {response[0]}"
            except Exception as e:  # noqa: BLE001 - any fetch failure, retry
                last_err = e
            time.sleep(min(1, max(0, deadline - time.monotonic())))
        return None, f"gave up waiting for HTTP 200: {last_err}"

    try:
        try:
            proc = subprocess.Popen(cmd, cwd=workdir, stdout=logf, stderr=subprocess.STDOUT,
                                    env=env)
        except OSError as e:
            _report(f"error: could not launch binary: {e}", flush=True)
            return 1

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
                    _report(f"error: binary exited early with code {proc.returncode}; log tail:",
                            flush=True)
                    _report("\n".join(blob.splitlines()[-40:]))
                    return 1
                time.sleep(1)
            else:
                _report("error: pattern never appeared in log; log tail:", flush=True)
                try:
                    with open(log_path, encoding="utf-8", errors="replace") as f:
                        _report("\n".join(f.read().splitlines()[-40:]))
                except OSError as e:
                    _report(f"(could not read log: {e})")
                return 1
        else:
            target_url = args.poll_url
        got, err = fetch_until_ok(target_url)
        if err is not None:
            _report(f"error: fetching {target_url} failed: {err}", flush=True)
            _report(f"--- server log tail ({log_path}) ---", flush=True)
            _report(_tail(log_path), flush=True)
            return 1
        status, body = got
        if args.expect_content and args.expect_content not in body:
            _report(f"error: expected content not found in {target_url} "
                    f"(HTTP {status})", flush=True)
            return 1
        _report(f"verified: {target_url} served expected content (HTTP {status})",
                flush=True)

        if args.also_get:
            got2, err2 = fetch_until_ok(args.also_get)
            if err2 is not None:
                _report(f"error: fetching {args.also_get} failed: {err2}", flush=True)
                _report(f"--- server log tail ({log_path}) ---", flush=True)
                _report(_tail(log_path), flush=True)
                return 1
            status2, body2 = got2
            if args.also_expect and args.also_expect not in body2:
                _report(f"error: expected content not found in {args.also_get} "
                        f"(HTTP {status2})", flush=True)
                return 1
            _report(f"verified: {args.also_get} OK (HTTP {status2})", flush=True)
        return 0
    finally:
        leaked = proc is not None and not _terminate(proc)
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
                _report(f"warning: could not remove temp dir {workdir}; leaving it behind",
                        flush=True)
        if leaked:
            # A verified process left running keeps the built files locked
            # for the packaging step; reporting success here is how the
            # Dec 17, 2026 Windows build silently shipped an artifact with
            # no app zip. Fail the build instead.
            raise SystemExit(
                f"error: verified process {proc.pid} would not terminate; "
                "refusing to report success while it holds the built files"
            )


if __name__ == "__main__":
    raise SystemExit(main())
