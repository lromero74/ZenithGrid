"""
Local, dependency-free web installer server for ZenithGrid.

Runs on stdlib only (http.server) so it works on a clean machine BEFORE any Python
deps are installed. Serves a polished wizard (installer/index.html) and a small
token-protected API that delegates to setup.py's existing functions (one source of
truth — no duplicated install logic). Streams pip/npm progress via Server-Sent
Events. Binds to 127.0.0.1 with a one-time token and auto-shuts down when done.
"""
import json
import os
import platform
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
INSTALLER_DIR = Path(__file__).resolve().parent
TOKEN = secrets.token_urlsafe(16)
_shutdown = threading.Event()
_last_activity = [0.0]
_IDLE_TIMEOUT_S = 30 * 60  # 30 minutes


def _free_port(preferred=8765):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", preferred))
            return preferred
        except OSError:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]


def _venv_python():
    import setup
    return str(setup.get_venv_python(PROJECT_ROOT))


def _ensure_python_dependencies_installed():
    import setup
    if not setup.check_venv_exists(PROJECT_ROOT):
        if not setup.create_venv(PROJECT_ROOT):
            raise RuntimeError("Could not create Python virtual environment")

    missing = setup.get_missing_packages(PROJECT_ROOT)
    if missing and not setup.install_dependencies(PROJECT_ROOT):
        raise RuntimeError("Could not install required Python packages")


def _require_setup_step(ok, message):
    if not ok:
        raise RuntimeError(message)


def _create_admin_from_body(body):
    import setup
    _ensure_python_dependencies_installed()

    coinbase_key_name = (body.get("coinbase_key_name") or "").strip()
    coinbase_private_key = (body.get("coinbase_private_key") or "").strip()
    if (coinbase_key_name and not coinbase_private_key) or (coinbase_private_key and not coinbase_key_name):
        raise ValueError("Coinbase API key name and private key must both be provided")

    uid = setup.create_admin_user(
        PROJECT_ROOT, body["email"], body["password"], body.get("display_name"),
    )
    if not uid:
        return None

    _require_setup_step(setup.seed_rbac_defaults(PROJECT_ROOT, uid), "Could not seed RBAC defaults")
    _require_setup_step(setup.seed_coin_categorizations(PROJECT_ROOT, uid), "Could not seed coin categorizations")
    _require_setup_step(setup.create_paper_trading_account(PROJECT_ROOT, uid), "Could not create paper account")

    if coinbase_key_name:
        _require_setup_step(
            setup.create_coinbase_account(
                PROJECT_ROOT,
                uid,
                coinbase_key_name,
                coinbase_private_key.replace("\\n", "\n"),
            ),
            "Could not create Coinbase account",
        )

    return uid


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass  # quiet

    # ---- helpers ---------------------------------------------------------
    def _authed(self):
        q = parse_qs(urlparse(self.path).query)
        token = (q.get("token", [None])[0]) or self.headers.get("X-Setup-Token")
        return token == TOKEN

    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _sse_open(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()

    def _sse(self, event, data):
        try:
            self.wfile.write(f"event: {event}\ndata: {json.dumps(data)}\n\n".encode())
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            raise

    def _stream_cmd(self, cmd, cwd=None):
        """Run a subprocess, stream stdout lines as SSE 'log', then 'done'/'error'."""
        self._sse_open()
        try:
            proc = subprocess.Popen(cmd, cwd=cwd or str(PROJECT_ROOT), stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, bufsize=1)
            for line in proc.stdout:
                self._sse("log", line.rstrip("\n"))
            proc.wait()
            if proc.returncode == 0:
                self._sse("done", {"ok": True})
            else:
                self._sse("error", {"ok": False, "code": proc.returncode})
        except Exception as e:  # noqa: BLE001
            try:
                self._sse("error", {"ok": False, "message": str(e)})
            except Exception:
                pass

    def _read_json_body(self):
        n = int(self.headers.get("Content-Length", 0))
        return json.loads(self.rfile.read(n) or b"{}")

    # ---- routing ---------------------------------------------------------
    def do_GET(self):
        _last_activity[0] = time.monotonic()
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            html = (INSTALLER_DIR / "index.html").read_text()
            html = html.replace("__SETUP_TOKEN__", TOKEN)
            body = html.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if not self._authed():
            return self._json(403, {"error": "bad token"})

        if path == "/api/check":
            import setup
            sys_platform = platform.system().lower()
            homebrew_installed = bool(setup.get_brew_path()) if sys_platform == "darwin" else True
            return self._json(200, {
                "os": sys_platform,
                "python": sys.version.split()[0],
                "python_ok": sys.version_info >= (3, 10),
                "npm": setup.check_npm_installed(),
                "git": setup.check_git_installed(),
                "redis_installed": setup.check_redis_installed(),
                "redis_running": setup.check_redis_running(),
                "venv_exists": setup.check_venv_exists(PROJECT_ROOT),
                "node_modules": setup.check_node_modules_exists(PROJECT_ROOT),
                "homebrew_installed": homebrew_installed,
            })
        if path == "/api/install-python":
            import setup
            if not setup.check_venv_exists(PROJECT_ROOT):
                setup.create_venv(PROJECT_ROOT)
            pip = str(setup.get_venv_pip(PROJECT_ROOT))
            req = str(PROJECT_ROOT / "backend" / "requirements.txt")
            return self._stream_cmd([pip, "install", "-r", req])
        if path == "/api/install-redis":
            self._sse_open()
            try:
                if setup.ensure_redis_available():
                    self._sse("done", {"ok": True})
                else:
                    self._sse("error", {"ok": False, "message": "Redis is not available"})
            except Exception as e:  # noqa: BLE001
                self._sse("error", {"ok": False, "message": str(e)})
            return
        if path == "/api/install-frontend":
            return self._stream_cmd(["npm", "install"], cwd=str(PROJECT_ROOT / "frontend"))
        if path == "/api/state":
            import setup
            venv_ok = setup.check_venv_exists(PROJECT_ROOT)
            node_ok = setup.check_node_modules_exists(PROJECT_ROOT)
            env_ok = (PROJECT_ROOT / "backend" / ".env").exists()
            db_ok = (PROJECT_ROOT / "backend" / "trading.db").exists()
            deps_ok = False
            if venv_ok:
                try:
                    py = str(setup.get_venv_python(PROJECT_ROOT))
                    result = subprocess.run(
                        [py, "-c", "import fastapi"],
                        capture_output=True, timeout=5,
                    )
                    deps_ok = result.returncode == 0
                except Exception:
                    pass
            sys_platform = platform.system().lower()
            homebrew_installed = bool(setup.get_brew_path()) if sys_platform == "darwin" else True
            return self._json(200, {
                "venv_exists": venv_ok,
                "deps_installed": deps_ok,
                "node_modules": node_ok,
                "env_exists": env_ok,
                "db_exists": db_ok,
                "redis_running": setup.check_redis_running(),
                "homebrew_installed": homebrew_installed,
            })
        if path == "/api/install-homebrew":
            self._sse_open()
            try:
                if platform.system().lower() != "darwin":
                    self._sse("error", {"ok": False, "message": "Homebrew is macOS-only"})
                    return
                import setup
                self._sse("log", "Starting Homebrew installation…")
                self._sse("log", "⚠  If asked for your password, type it in the terminal window where the wizard is running.")
                env = {**os.environ, "NONINTERACTIVE": "1"}
                try:
                    tty = open("/dev/tty", "r")  # noqa: WPS515
                except OSError:
                    tty = subprocess.DEVNULL
                proc = subprocess.Popen(
                    ["/bin/bash", "-c",
                     "curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh | bash"],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, bufsize=1, env=env, stdin=tty,
                )
                for line in proc.stdout:
                    self._sse("log", line.rstrip("\n"))
                proc.wait()
                if proc.returncode == 0:
                    setup.update_shell_path_for_homebrew()
                    self._sse("done", {"ok": True})
                else:
                    self._sse("error", {"ok": False, "code": proc.returncode})
            except Exception as e:  # noqa: BLE001
                try:
                    self._sse("error", {"ok": False, "message": str(e)})
                except Exception:
                    pass
            return

        if path == "/api/install-node":
            self._sse_open()
            try:
                import setup
                sys_platform = platform.system().lower()
                if sys_platform == "darwin":
                    brew = setup.get_brew_path()
                    if not brew:
                        self._sse("error", {"ok": False, "message": "Homebrew not found — install it first"})
                        return
                    cmd = [brew, "install", "node"]
                    stdin = subprocess.DEVNULL
                elif sys_platform == "linux":
                    if shutil.which("apt-get"):
                        cmd = ["sudo", "apt-get", "install", "-y", "nodejs", "npm"]
                    elif shutil.which("dnf"):
                        cmd = ["sudo", "dnf", "install", "-y", "nodejs", "npm"]
                    elif shutil.which("pacman"):
                        cmd = ["sudo", "pacman", "-S", "--noconfirm", "nodejs", "npm"]
                    else:
                        self._sse("error", {"ok": False,
                                            "message": "No supported package manager found. Install Node.js from https://nodejs.org"})
                        return
                    self._sse("log", "⚠  If asked for your password, type it in the terminal window.")
                    try:
                        stdin = open("/dev/tty", "r")  # noqa: WPS515
                    except OSError:
                        stdin = subprocess.DEVNULL
                else:
                    self._sse("error", {"ok": False, "message": f"Unsupported platform: {sys_platform}"})
                    return
                proc = subprocess.Popen(
                    cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, bufsize=1, stdin=stdin,
                )
                for line in proc.stdout:
                    self._sse("log", line.rstrip("\n"))
                proc.wait()
                if proc.returncode == 0:
                    self._sse("done", {"ok": True})
                else:
                    self._sse("error", {"ok": False, "code": proc.returncode})
            except Exception as e:  # noqa: BLE001
                try:
                    self._sse("error", {"ok": False, "message": str(e)})
                except Exception:
                    pass
            return

        return self._json(404, {"error": "not found"})

    def do_POST(self):
        _last_activity[0] = time.monotonic()
        path = urlparse(self.path).path
        if not self._authed():
            return self._json(403, {"error": "bad token"})
        try:
            body = self._read_json_body()
        except Exception:
            return self._json(400, {"error": "bad json"})

        if path == "/api/configure":
            import setup
            backend = body.get("db_backend", "sqlite")
            config = {k: v for k, v in body.items() if k != "db_backend"}
            if backend == "sqlite":
                config.setdefault("database_url", "sqlite+aiosqlite:///./trading.db")
            try:
                _ensure_python_dependencies_installed()
                if not setup.ensure_redis_available():
                    raise RuntimeError("Redis is required but is not installed or running")
                setup.generate_env_file(PROJECT_ROOT, config)
                ok = setup.initialize_database(
                    PROJECT_ROOT,
                    {"db_backend": backend, "database_url": config.get("database_url")},
                )
                return self._json(200 if ok else 500, {"ok": bool(ok)})
            except Exception as e:  # noqa: BLE001
                return self._json(500, {"ok": False, "message": str(e)})
        if path == "/api/admin":
            try:
                uid = _create_admin_from_body(body)
                return self._json(200 if uid else 500, {"ok": bool(uid), "user_id": uid})
            except Exception as e:  # noqa: BLE001
                return self._json(500, {"ok": False, "message": str(e)})
        if path == "/api/install-services":
            import setup
            try:
                system = platform.system().lower()
                if system == "darwin":
                    user = os.getenv("USER", "user")
                    if not setup.create_launchd_plist(PROJECT_ROOT, user):
                        raise RuntimeError("Could not create LaunchAgent plist files")
                    ok = setup.install_launchd_services(PROJECT_ROOT, load_now=bool(body.get("load_now", True)))
                    if not ok:
                        raise RuntimeError("Could not install or load LaunchAgents")
                    return self._json(200, {
                        "ok": True,
                        "message": "LaunchAgents installed. ZenithGrid will start automatically on login.",
                    })
                if system == "linux":
                    user = body.get("service_user") or os.getenv("USER", "user")
                    if not setup.create_systemd_service(PROJECT_ROOT, user):
                        raise RuntimeError("Could not create systemd service files")
                    return self._json(200, {
                        "ok": True,
                        "message": (
                            "Systemd service files were created in deployment/. "
                            "Run python3 setup.py --services-only to install and enable them with sudo."
                        ),
                    })
                return self._json(400, {"ok": False, "message": "Startup services are not supported on this OS"})
            except Exception as e:  # noqa: BLE001
                return self._json(500, {"ok": False, "message": str(e)})
        if path == "/api/finish":
            url = "http://localhost:5173"
            hint = "Run ./bot.sh restart --dev --both to start ZenithGrid."
            threading.Timer(1.5, lambda: _shutdown.set()).start()
            return self._json(200, {"ok": True, "url": url, "hint": hint})
        return self._json(404, {"error": "not found"})


def _idle_watchdog(httpd):
    """Shut down the wizard if it has had no HTTP activity for _IDLE_TIMEOUT_S seconds."""
    while not _shutdown.is_set():
        _shutdown.wait(timeout=60)
        if _shutdown.is_set():
            break
        if time.monotonic() - _last_activity[0] > _IDLE_TIMEOUT_S:
            print("\n  Wizard idle for 30 minutes — shutting down.")
            _shutdown.set()
            httpd.shutdown()


def serve(open_browser=True):
    _last_activity[0] = time.monotonic()
    port = _free_port()
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}/?token={TOKEN}"
    print("\n  ZenithGrid setup wizard is running at:\n")
    print(f"    {url}\n")
    print("  (Keep this terminal open. The wizard closes itself when finished.)\n")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    threading.Thread(target=_idle_watchdog, args=(httpd,), daemon=True).start()
    try:
        _shutdown.wait()
    except KeyboardInterrupt:
        pass
    httpd.shutdown()
    print("  Setup wizard closed.")


if __name__ == "__main__":
    serve(open_browser="--no-browser" not in sys.argv)
