"""Smoke tests for the GUI web installer's local server (installer/web_server.py)."""
import contextlib
import json
import pathlib
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))  # repo root
from installer import web_server  # noqa: E402


@contextlib.contextmanager
def _serve():
    """Run the installer server on an ephemeral port for the duration of a test.

    shutdown() alone leaves the listening socket open (it only stops the
    serve_forever loop) — server_close() is required, or the socket's GC
    finalizer surfaces as a PytestUnraisableExceptionWarning under -W error.
    """
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), web_server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield httpd.server_address[1]
    finally:
        httpd.shutdown()
        httpd.server_close()


def _post(port, path, body):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}?token={web_server.TOKEN}",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        with e:
            return e.code, json.loads(e.read())


def test_wizard_served_with_token_injected():
    with _serve() as port:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as r:
            html = r.read().decode()
        assert "ZenithGrid" in html
        assert "__SETUP_TOKEN__" not in html          # placeholder substituted
        assert web_server.TOKEN in html               # real token injected


def test_api_requires_token():
    with _serve() as port:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/check", timeout=5).close()
            assert False, "expected 403 without token"
        except urllib.error.HTTPError as e:
            with e:
                assert e.code == 403
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/check?token={web_server.TOKEN}", timeout=5
        ) as r:
            data = json.loads(r.read())
        assert "python_ok" in data and "venv_exists" in data
        assert "os" in data and "homebrew_installed" in data


def test_api_check_os_and_homebrew_fields():
    with _serve() as port:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/check?token={web_server.TOKEN}", timeout=5
        ) as r:
            data = json.loads(r.read())
        assert data["os"] in ("darwin", "linux", "windows")
        assert isinstance(data["homebrew_installed"], bool)
        if data["os"] != "darwin":
            assert data["homebrew_installed"] is True  # always True on non-mac


def test_api_state_requires_token():
    with _serve() as port:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=5).close()
            assert False, "expected 403 without token"
        except urllib.error.HTTPError as e:
            with e:
                assert e.code == 403


def test_api_state_returns_fields():
    with _serve() as port:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/state?token={web_server.TOKEN}", timeout=10
        ) as r:
            data = json.loads(r.read())
        for field in (
            "venv_exists", "deps_installed", "node_modules", "env_exists", "db_exists",
            "homebrew_installed", "binary_mode",
        ):
            assert field in data, f"missing field: {field}"
        assert isinstance(data["deps_installed"], bool)
        assert isinstance(data["env_exists"], bool)
        assert isinstance(data["homebrew_installed"], bool)
        assert data["binary_mode"] is False  # no zenithgrid binary in this test env


class TestZenithgridBinaryDetection:
    """Distinguishes a compiled binary distribution (installer +
    zenithgrid shipped together) from a normal git-clone install, so the
    installer knows to route database/admin bootstrap through the binary's
    CLI modes instead of a venv Python that won't exist in a binary
    distribution. In a binary distribution PROJECT_ROOT IS the directory
    containing both binaries (see TestFrozenPathResolution) -- there's no
    separate installer/ subdirectory like a git clone has.

    zenithgrid itself is a --standalone build (a zenithgrid/ directory
    containing the executable plus its .so dependencies), NOT --onefile --
    onefile's bootstrap/payload re-exec was found to silently drop extra
    CLI args for this app's specific dependency graph, breaking
    --init-db/--create-admin (see deployment/README-binary-build.md).
    zenithgrid-installer (this file, stdlib-only) is unaffected and stays
    --onefile."""

    def test_no_sibling_binary_returns_none(self, tmp_path):
        with patch.object(web_server, "PROJECT_ROOT", tmp_path):
            assert web_server._zenithgrid_binary_path() is None

    def test_finds_nested_zenithgrid_binary(self, tmp_path):
        (tmp_path / "zenithgrid").mkdir()
        binary = tmp_path / "zenithgrid" / "zenithgrid"
        binary.touch()
        with patch.object(web_server, "PROJECT_ROOT", tmp_path):
            assert web_server._zenithgrid_binary_path() == binary

    def test_finds_nested_zenithgrid_exe_on_windows(self, tmp_path):
        (tmp_path / "zenithgrid").mkdir()
        binary = tmp_path / "zenithgrid" / "zenithgrid.exe"
        binary.touch()
        with patch.object(web_server, "PROJECT_ROOT", tmp_path):
            assert web_server._zenithgrid_binary_path() == binary

    def test_flat_zenithgrid_file_not_a_binary_distribution(self, tmp_path):
        """A stray file named `zenithgrid` directly under PROJECT_ROOT (not
        inside a zenithgrid/ directory) must NOT be mistaken for the app
        binary -- only the standalone build's nested layout counts."""
        (tmp_path / "zenithgrid").touch()
        with patch.object(web_server, "PROJECT_ROOT", tmp_path):
            assert web_server._zenithgrid_binary_path() is None


class TestFrozenPathResolution:
    """PROJECT_ROOT/INSTALLER_DIR previously used a bare
    Path(__file__).resolve().parent[.parent] -- the exact same bug class
    Slice 1 found and fixed in backend/app/utils/resource_paths.py, just
    one level up. A git clone has PROJECT_ROOT (repo root) and
    INSTALLER_DIR (installer/) one level apart; a binary distribution has
    no such split -- both must resolve to the single flat directory
    containing zenithgrid + zenithgrid-installer."""

    def test_not_frozen_project_root_and_installer_dir_one_level_apart(self):
        assert web_server.INSTALLER_DIR == web_server.PROJECT_ROOT / "installer"

    def test_is_frozen_false_under_normal_test_run(self):
        assert web_server._is_frozen() is False

    def test_is_frozen_true_when_compiled_marker_present(self):
        fake_compiled = type("C", (), {"containing_dir": "/x"})()
        with patch.dict(web_server.__dict__, {"__compiled__": fake_compiled}):
            assert web_server._is_frozen() is True

    def test_frozen_stable_dir_returns_containing_dir(self):
        fake_compiled = type("C", (), {"containing_dir": "/stable/binary/location"})()
        with patch.dict(web_server.__dict__, {"__compiled__": fake_compiled}):
            assert web_server._frozen_stable_dir() == pathlib.Path("/stable/binary/location")

    def test_frozen_extraction_dir_returns_sys_executable_parent(self):
        with patch.object(web_server.sys, "executable", "/tmp/onefile_extraction/python3"):
            assert web_server._frozen_extraction_dir() == pathlib.Path("/tmp/onefile_extraction")


class TestInstallerDataDir:
    """index.html is bundled as Nuitka --include-data-file, which extracts
    into the onefile runtime temp dir -- NOT PROJECT_ROOT's stable
    containing_dir (that's for sibling files like the zenithgrid binary).
    Conflating the two was the exact bug that broke the compiled zenithgrid
    app binary's frontend serving in Slice 1."""

    def test_not_frozen_is_installer_dir(self):
        assert web_server._installer_data_dir() == web_server.INSTALLER_DIR

    def test_frozen_uses_sys_executable_parent_not_containing_dir(self):
        fake_compiled = type("C", (), {"containing_dir": "/stable/original/location"})()
        with patch.dict(web_server.__dict__, {"__compiled__": fake_compiled}), \
                patch.object(web_server.sys, "executable", "/tmp/onefile_extraction/python3"):
            assert web_server._installer_data_dir() == pathlib.Path("/tmp/onefile_extraction")


def test_api_install_homebrew_rejects_on_linux():
    """On non-macOS the endpoint returns a streaming error event, not a 200 JSON body."""
    import platform
    if platform.system().lower() == "darwin":
        return  # only testable on Linux in CI
    with _serve() as port:
        # The endpoint streams SSE — just confirm it doesn't 403 and returns 200
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/install-homebrew?token={web_server.TOKEN}", timeout=5
        ) as r:
            assert r.status == 200
            # SSE streams stay open by design (HTTP/1.1 keep-alive), so a
            # read-to-EOF would block until timeout. Read incrementally until
            # the terminal error event instead.
            body = ""
            while "macOS-only" not in body and "error" not in body:
                chunk = r.readline().decode()
                if not chunk:
                    break
                body += chunk
        assert "macOS-only" in body or "error" in body


class TestBinaryModeRouting:
    """When a zenithgrid binary is detected, database init and admin-user
    creation route through its --init-db/--create-admin CLI modes instead
    of setup.py's venv-Python-subprocess path (which won't exist in a
    binary distribution)."""

    def test_configure_routes_through_zenithgrid_cli(self, tmp_path):
        fake_binary = tmp_path / "zenithgrid"
        fake_binary.touch()
        with _serve() as port:
            with patch.object(web_server, "_zenithgrid_binary_path", return_value=fake_binary), \
                    patch("setup.ensure_redis_available", return_value=True), \
                    patch("setup.generate_env_file", return_value=None), \
                    patch.object(web_server, "_run_zenithgrid_cli") as mock_cli:
                mock_cli.return_value = type(
                    "R", (), {"returncode": 0, "stdout": "Database initialized.", "stderr": ""}
                )()
                status, data = _post(port, "/api/configure", {"db_backend": "sqlite"})
            assert status == 200
            assert data["ok"] is True
            mock_cli.assert_called_once_with(fake_binary, ["--init-db"])

    def test_configure_sets_single_user_mode_true_in_binary_mode(self, tmp_path):
        """The binary distribution is a single-person local trading tool, not
        a multi-tenant service -- installer/configure should set this
        automatically rather than requiring a manual flag (see
        docs/PRPs/executable-licensing.md's "Product Scope Decision")."""
        fake_binary = tmp_path / "zenithgrid"
        fake_binary.touch()
        with _serve() as port:
            with patch.object(web_server, "_zenithgrid_binary_path", return_value=fake_binary), \
                    patch("setup.ensure_redis_available", return_value=True), \
                    patch("setup.generate_env_file", return_value=None) as mock_gen, \
                    patch.object(web_server, "_run_zenithgrid_cli") as mock_cli:
                mock_cli.return_value = type(
                    "R", (), {"returncode": 0, "stdout": "Database initialized.", "stderr": ""}
                )()
                _post(port, "/api/configure", {"db_backend": "sqlite"})
            args, _ = mock_gen.call_args
            assert args[1]["single_user_mode"] is True

    def test_configure_does_not_set_single_user_mode_when_not_binary_mode(self, tmp_path):
        with _serve() as port:
            with patch.object(web_server, "_zenithgrid_binary_path", return_value=None), \
                    patch.object(web_server, "_ensure_python_dependencies_installed", return_value=None), \
                    patch("setup.ensure_redis_available", return_value=True), \
                    patch("setup.generate_env_file", return_value=None) as mock_gen, \
                    patch("setup.initialize_database", return_value=True):
                _post(port, "/api/configure", {"db_backend": "sqlite"})
            args, _ = mock_gen.call_args
            assert "single_user_mode" not in args[1]

    def test_configure_uses_setup_initialize_database_when_not_binary_mode(self, tmp_path):
        with _serve() as port:
            with patch.object(web_server, "_zenithgrid_binary_path", return_value=None), \
                    patch.object(web_server, "_ensure_python_dependencies_installed", return_value=None), \
                    patch("setup.ensure_redis_available", return_value=True), \
                    patch("setup.generate_env_file", return_value=None), \
                    patch("setup.initialize_database", return_value=True) as mock_init, \
                    patch.object(web_server, "_run_zenithgrid_cli") as mock_cli:
                status, data = _post(port, "/api/configure", {"db_backend": "sqlite"})
            assert status == 200
            assert data["ok"] is True
            mock_init.assert_called_once()
            mock_cli.assert_not_called()

    def test_admin_routes_through_zenithgrid_cli(self, tmp_path):
        fake_binary = tmp_path / "zenithgrid"
        fake_binary.touch()
        with _serve() as port:
            with patch.object(web_server, "_zenithgrid_binary_path", return_value=fake_binary), \
                    patch.object(web_server, "_run_zenithgrid_cli") as mock_cli, \
                    patch("setup.seed_rbac_defaults", return_value=True), \
                    patch("setup.seed_coin_categorizations", return_value=True), \
                    patch("setup.create_paper_trading_account", return_value=True):
                mock_cli.return_value = type(
                    "R", (), {"returncode": 0, "stdout": "Admin user 'a@b.com' ready (id=7).", "stderr": ""}
                )()
                status, data = _post(
                    port, "/api/admin", {"email": "a@b.com", "password": "hunter2pass", "display_name": "Admin"}
                )
            assert status == 200
            assert data["ok"] is True
            assert data["user_id"] == 7
            args, _ = mock_cli.call_args
            assert args[0] == fake_binary
            assert "--create-admin" in args[1]
            assert "--email=a@b.com" in args[1]

    def test_install_services_routes_to_launchd_binary_variant_on_macos(self, tmp_path):
        fake_binary = tmp_path / "zenithgrid" / "zenithgrid"
        fake_binary.parent.mkdir()
        fake_binary.touch()
        with _serve() as port:
            with patch.object(web_server, "_zenithgrid_binary_path", return_value=fake_binary), \
                    patch.object(web_server.platform, "system", return_value="Darwin"), \
                    patch("setup.create_launchd_plist_binary", return_value=True) as mock_create, \
                    patch("setup.install_launchd_services_binary", return_value=True) as mock_install, \
                    patch("setup.create_launchd_plist") as mock_source_create:
                status, data = _post(port, "/api/install-services", {"load_now": True})
            assert status == 200
            assert data["ok"] is True
            mock_create.assert_called_once()
            args, _ = mock_create.call_args
            assert args[1] == fake_binary
            mock_install.assert_called_once()
            mock_source_create.assert_not_called()

    def test_install_services_routes_to_systemd_binary_variant_on_linux(self, tmp_path):
        """Linux needs sudo for /etc/systemd/system -- matches the existing
        git-clone behavior of creating the unit file only and instructing
        the user to install it themselves, rather than the installer
        running sudo commands unattended."""
        fake_binary = tmp_path / "zenithgrid" / "zenithgrid"
        fake_binary.parent.mkdir()
        fake_binary.touch()
        with _serve() as port:
            with patch.object(web_server, "_zenithgrid_binary_path", return_value=fake_binary), \
                    patch.object(web_server.platform, "system", return_value="Linux"), \
                    patch("setup.create_systemd_service_binary", return_value=True) as mock_create, \
                    patch("setup.install_systemd_services_binary") as mock_install, \
                    patch("setup.create_systemd_service") as mock_source_create:
                status, data = _post(port, "/api/install-services", {})
            assert status == 200
            assert data["ok"] is True
            mock_create.assert_called_once()
            args, _ = mock_create.call_args
            assert args[1] == fake_binary
            mock_install.assert_not_called()
            mock_source_create.assert_not_called()

    def test_install_services_reports_creation_failure_in_binary_mode(self, tmp_path):
        fake_binary = tmp_path / "zenithgrid" / "zenithgrid"
        fake_binary.parent.mkdir()
        fake_binary.touch()
        with _serve() as port:
            with patch.object(web_server, "_zenithgrid_binary_path", return_value=fake_binary), \
                    patch.object(web_server.platform, "system", return_value="Darwin"), \
                    patch("setup.create_launchd_plist_binary", return_value=False):
                status, data = _post(port, "/api/install-services", {})
            assert status == 500
            assert data["ok"] is False

    def test_finish_url_points_at_binary_port_in_binary_mode(self, tmp_path):
        fake_binary = tmp_path / "zenithgrid"
        fake_binary.touch()
        with _serve() as port:
            with patch.object(web_server, "_zenithgrid_binary_path", return_value=fake_binary):
                status, data = _post(port, "/api/finish", {})
            assert status == 200
            assert data["url"] == "http://localhost:8100"

    def test_finish_url_points_at_vite_dev_server_when_not_binary_mode(self):
        with _serve() as port:
            with patch.object(web_server, "_zenithgrid_binary_path", return_value=None):
                status, data = _post(port, "/api/finish", {})
            assert status == 200
            assert data["url"] == "http://localhost:5173"
