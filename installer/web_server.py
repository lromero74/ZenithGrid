"""
Local, dependency-free web installer server for ZenithGrid.

Runs on stdlib only (http.server) so it works on a clean machine BEFORE any Python
deps are installed. Serves a polished wizard (installer/index.html) and a small
token-protected API that delegates to setup.py's existing functions (one source of
truth — no duplicated install logic). Streams pip/npm progress via Server-Sent
Events. Binds to 127.0.0.1 with a one-time token and auto-shuts down when done.
"""
import hmac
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


def _is_frozen() -> bool:
    """True when running inside a Nuitka-compiled binary. Nuitka injects
    __compiled__ into the globals of every module it compiles (not just
    __main__) -- it does NOT set sys.frozen, that's a PyInstaller
    convention (confirmed empirically against a real onefile build; see
    backend/app/utils/resource_paths.py, which this mirrors)."""
    return "__compiled__" in globals()


def _frozen_stable_dir() -> Path:
    """Directory containing the compiled binary itself (Nuitka's
    __compiled__.containing_dir) -- the SAME across every launch. Only
    valid when _is_frozen() is True."""
    return Path(globals()["__compiled__"].containing_dir)


def _frozen_extraction_dir() -> Path:
    """Directory this onefile binary extracted itself into at process
    start -- a fresh temp dir every launch, gone once the process exits.
    This is where --include-data-file bundled assets (like index.html)
    actually land at runtime, NOT _frozen_stable_dir() -- conflating the
    two silently broke the compiled zenithgrid app binary's frontend
    serving in Slice 1 (see resource_paths.py and
    deployment/README-binary-build.md). Only valid when _is_frozen()."""
    return Path(sys.executable).parent


# In a git-clone install, PROJECT_ROOT (repo root) and INSTALLER_DIR
# (installer/) are one level apart. In a binary distribution there's no
# separate installer/backend/frontend source-tree split -- zenithgrid,
# zenithgrid-installer, and (once generated) backend/.env all live in one
# flat directory, so both resolve to the same _frozen_stable_dir().
if _is_frozen():
    PROJECT_ROOT = _frozen_stable_dir()
    INSTALLER_DIR = PROJECT_ROOT
else:
    PROJECT_ROOT = Path(__file__).resolve().parent.parent
    INSTALLER_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT_ROOT))
TOKEN = secrets.token_urlsafe(16)
_shutdown = threading.Event()
_last_activity = [0.0]
_IDLE_TIMEOUT_S = 30 * 60  # 30 minutes


def _installer_data_dir() -> Path:
    """Where bundled data files (like index.html) actually live at
    runtime -- _frozen_extraction_dir() when frozen, else INSTALLER_DIR."""
    if _is_frozen():
        return _frozen_extraction_dir()
    return INSTALLER_DIR


def _zenithgrid_binary_path():
    """Path to a sibling zenithgrid app binary, if this installer is running
    as part of a compiled binary distribution (installer + app shipped
    together in the same directory) -- None for a normal git-clone install,
    which routes database/admin bootstrap through setup.py + a venv Python
    instead.

    zenithgrid is a Nuitka --standalone build (a zenithgrid/ directory
    containing the executable plus its .so dependencies), NOT --onefile --
    onefile's bootstrap/payload re-exec was found to silently drop extra
    CLI args for this app's dependency graph, breaking
    --init-db/--create-admin (see deployment/README-binary-build.md and
    build-binary.sh). So the lookup is nested: PROJECT_ROOT/zenithgrid/zenithgrid,
    not a flat PROJECT_ROOT/zenithgrid file."""
    for name in ("zenithgrid", "zenithgrid.exe"):
        candidate = PROJECT_ROOT / "zenithgrid" / name
        if candidate.exists():
            return candidate
    return None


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


def _run_zenithgrid_cli(zenithgrid_bin, args):
    """Run the compiled zenithgrid binary's one-shot CLI modes (--init-db,
    --create-admin) -- these replace setup.py's venv-Python-subprocess
    bootstrap calls in binary mode, since a binary distribution has no venv."""
    return subprocess.run(
        [str(zenithgrid_bin), *args],
        capture_output=True, text=True, cwd=str(PROJECT_ROOT / "backend"),
    )


def _create_admin_from_body(body):
    import setup
    zenithgrid_bin = _zenithgrid_binary_path()
    if not zenithgrid_bin:
        _ensure_python_dependencies_installed()

    coinbase_key_name = (body.get("coinbase_key_name") or "").strip()
    coinbase_private_key = (body.get("coinbase_private_key") or "").strip()
    if (coinbase_key_name and not coinbase_private_key) or (coinbase_private_key and not coinbase_key_name):
        raise ValueError("Coinbase API key name and private key must both be provided")

    if zenithgrid_bin:
        cli_args = ["--create-admin", f"--email={body['email']}", f"--password={body['password']}"]
        if body.get("display_name"):
            cli_args.append(f"--display-name={body['display_name']}")
        result = _run_zenithgrid_cli(zenithgrid_bin, cli_args)
        if result.returncode != 0:
            raise RuntimeError(result.stdout.strip() or result.stderr.strip() or "Admin creation failed")
        import re
        match = re.search(r"id=(\d+)", result.stdout)
        uid = int(match.group(1)) if match else None
    else:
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
        return hmac.compare_digest((token or '').encode('utf-8'), TOKEN.encode('utf-8'))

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
            # Explicit UTF-8: on Windows the locale default is cp1252, which
            # cannot decode the wizard page's non-ASCII bytes and turns every
            # request into a connection closed with no response.
            html = (_installer_data_dir() / "index.html").read_text(encoding="utf-8")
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
            binary_mode = _zenithgrid_binary_path() is not None
            return self._json(200, {
                "os": sys_platform,
                "python": sys.version.split()[0],
                "python_ok": sys.version_info >= (3, 10),
                "npm": setup.check_npm_installed(),
                "git": setup.check_git_installed(),
                "redis_installed": setup.check_redis_installed(),
                "redis_running": setup.check_redis_running(),
                # Not applicable in binary mode (no pip/npm installs needed --
                # the compiled binary embeds its own dependencies and the
                # built frontend), but kept in the response so a wizard that
                # doesn't yet know about binary_mode still gets a well-formed
                # payload.
                "venv_exists": setup.check_venv_exists(PROJECT_ROOT),
                "node_modules": setup.check_node_modules_exists(PROJECT_ROOT),
                "homebrew_installed": homebrew_installed,
                "binary_mode": binary_mode,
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
            # --userconfig drops the ambient user .npmrc: an allow-scripts
            # entry there breaks npm 11's git-dependency sub-install
            # (EALLOWSCRIPTS), same failure setup.py guards against.
            return self._stream_cmd(
                ["npm", "install", "--userconfig=" + os.devnull],
                cwd=str(PROJECT_ROOT / "frontend"))
        if path == "/api/plan":
            from installer import engine
            return self._json(200, {"ok": True, "plan": engine.dependency_plan(PROJECT_ROOT),
                                    "installer_version": engine.INSTALLER_VERSION})
        if path == "/api/update-check":
            from installer import engine
            info = engine.check_for_update()
            return self._json(200, {"ok": True, "update": info,
                                    "current": engine.INSTALLER_VERSION})
        if path == "/api/services":
            import setup
            return self._json(200, {"ok": True,
                                    "services": setup.service_status(PROJECT_ROOT)})
        if path == "/api/state":
            import setup
            binary_mode = _zenithgrid_binary_path() is not None
            venv_ok = setup.check_venv_exists(PROJECT_ROOT)
            node_ok = setup.check_node_modules_exists(PROJECT_ROOT)
            env_ok = (PROJECT_ROOT / "backend" / ".env").exists()
            db_ok = (PROJECT_ROOT / "backend" / "trading.db").exists()
            # In binary mode the compiled zenithgrid binary embeds its own
            # dependencies and the built frontend -- there's no venv/npm
            # install step, so those checks are trivially "satisfied".
            if binary_mode:
                deps_ok = True
                node_ok = True
            else:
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
                "binary_mode": binary_mode,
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
                self._sse(
                    "log",
                    "⚠  If asked for your password, type it in the terminal window where the wizard is running.",
                )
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
                        self._sse("error", {
                            "ok": False,
                            "message": "No supported package manager found. Install Node.js from https://nodejs.org",
                        })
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
                zenithgrid_bin = _zenithgrid_binary_path()
                if zenithgrid_bin:
                    # The binary distribution is a single-person local trading
                    # tool, not a multi-tenant service -- set automatically
                    # rather than requiring a manual flag. See
                    # docs/PRPs/executable-licensing.md's "Product Scope
                    # Decision" section.
                    config["single_user_mode"] = True
                if not zenithgrid_bin:
                    _ensure_python_dependencies_installed()
                if not setup.ensure_redis_available():
                    raise RuntimeError("Redis is required but is not installed or running")
                setup.generate_env_file(PROJECT_ROOT, config)
                if zenithgrid_bin:
                    result = _run_zenithgrid_cli(zenithgrid_bin, ["--init-db"])
                    ok = result.returncode == 0
                    if not ok:
                        raise RuntimeError(result.stderr.strip() or result.stdout.strip() or "Database init failed")
                else:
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
            zenithgrid_bin = _zenithgrid_binary_path()
            import setup
            if zenithgrid_bin is not None:
                # Binary mode: one process (the zenithgrid executable) serves
                # both API and embedded frontend, unlike a git-clone install's
                # separate venv+uvicorn backend / npm frontend services --
                # use the _binary variants (setup.py) which point ExecStart/
                # ProgramArguments at the executable directly.
                try:
                    system = platform.system().lower()
                    if system == "darwin":
                        user = os.getenv("USER", "user")
                        if not setup.create_launchd_plist_binary(PROJECT_ROOT, zenithgrid_bin, user):
                            raise RuntimeError("Could not create LaunchAgent plist file")
                        ok = setup.install_launchd_services_binary(
                            PROJECT_ROOT, load_now=bool(body.get("load_now", True)),
                        )
                        if not ok:
                            raise RuntimeError("Could not install or load the LaunchAgent")
                        return self._json(200, {
                            "ok": True,
                            "message": "LaunchAgent installed. ZenithGrid will start automatically on login.",
                        })
                    if system == "linux":
                        user = body.get("service_user") or os.getenv("USER", "user")
                        if not setup.create_systemd_service_binary(PROJECT_ROOT, zenithgrid_bin, user):
                            raise RuntimeError("Could not create systemd service file")
                        return self._json(200, {
                            "ok": True,
                            "message": (
                                "A systemd unit was created at deployment/zenithgrid-app.service. "
                                "Install it with: sudo cp deployment/zenithgrid-app.service "
                                "/etc/systemd/system/ && sudo systemctl daemon-reload && "
                                "sudo systemctl enable --now zenithgrid-app"
                            ),
                        })
                    return self._json(200, {
                        "ok": True,
                        "skipped": True,
                        "message": "Automatic startup services aren't supported on this OS.",
                    })
                except Exception as e:  # noqa: BLE001
                    return self._json(500, {"ok": False, "message": str(e)})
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
        if path == "/api/windows-mode":
            import setup
            mode = (body.get("mode") or "").strip().lower()
            if mode == "task":
                ok = setup.create_windows_task_scheduler(PROJECT_ROOT)
                msg = "Task Scheduler entries created (run at logon)." if ok else "Could not create scheduled tasks."
            elif mode == "service":
                ok = setup.create_windows_service(PROJECT_ROOT)
                msg = ("Windows services created (start with sc start, or enable "
                       "auto-start below).") if ok else "Could not create Windows services (admin shell required)."
            else:
                return self._json(400, {"ok": False, "message": "mode must be 'task' or 'service'"})
            return self._json(200 if ok else 500, {"ok": bool(ok), "message": msg})
        if path == "/api/services":
            import setup
            if body.get("action") in ("enable", "disable", "start", "stop"):
                ok = setup.service_action(PROJECT_ROOT, body.get("service", ""),
                                          body["action"])
                return self._json(200 if ok else 500, {"ok": bool(ok)})
            return self._json(400, {"ok": False,
                                    "message": "action must be enable|disable|start|stop"})
        if path == "/api/uninstall":
            from installer import engine
            if not body.get("confirm"):
                plan = engine.uninstall_plan(PROJECT_ROOT)
                return self._json(200, {"ok": True, "confirm_required": True, "plan": plan})
            remove_data = bool(body.get("remove_data"))
            ok, messages = engine.uninstall(PROJECT_ROOT, remove_data=remove_data,
                                            backup_dir=body.get("backup_dir") or None)
            return self._json(200 if ok else 500, {"ok": bool(ok), "messages": messages})
        if path == "/api/finish":
            if _zenithgrid_binary_path() is not None:
                url = "http://localhost:8100"
                hint = "Run the zenithgrid executable to start ZenithGrid."
            else:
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


def _installer_version():
    """Version string for update checks and the wizard footer. Baked in at
    binary-build time (installer/_version.py, generated, gitignored), else
    the INSTALLER_VERSION env var, else the git tag, else 'dev'."""
    try:
        from installer import _version as _v
        if getattr(_v, '__version__', None):
            return _v.__version__
    except Exception:
        pass
    env_v = os.environ.get('INSTALLER_VERSION')
    if env_v:
        return env_v
    try:
        import subprocess as _sp
        tag = _sp.run(['git', 'describe', '--tags', '--always'],
                      capture_output=True, text=True,
                      cwd=str(PROJECT_ROOT)).stdout.strip()
        if tag:
            return tag
    except Exception:
        pass
    return 'dev'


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
    if '--tui' in sys.argv:
        from installer import tui
        raise SystemExit(tui.main())
    if '--version' in sys.argv:
        print(_installer_version())
        raise SystemExit(0)
    serve(open_browser="--no-browser" not in sys.argv)
