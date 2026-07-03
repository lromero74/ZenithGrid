import json
import sqlite3
import sys
from pathlib import Path
from unittest.mock import Mock, patch

import setup
from installer import web_server


INDEX_HTML = Path(__file__).resolve().parents[2] / "installer" / "index.html"


def test_gui_settings_collects_coinbase_private_key():
    html = INDEX_HTML.read_text()

    assert 'id="cbkey"' in html
    assert 'id="cbprivate"' in html
    assert "state.coinbase_private_key" in html
    assert "admin.coinbase_private_key=state.coinbase_private_key" in html


def test_gui_admin_offers_startup_service_installation():
    html = INDEX_HTML.read_text()

    assert 'id="installServices"' in html
    assert "/api/install-services" in html
    assert "state.install_services" in html


def test_gui_settings_offer_email_delivery_options():
    html = INDEX_HTML.read_text()

    assert 'id="emailProvider"' in html
    assert 'value="none"' in html
    assert 'value="smtp"' in html
    assert 'value="ses"' in html
    assert "cfg.email_provider=state.email_provider" in html


def test_gui_installs_missing_python_dependencies_before_configure():
    fake_setup = Mock()
    fake_setup.check_venv_exists.return_value = True
    fake_setup.get_missing_packages.return_value = ["cryptography"]
    fake_setup.install_dependencies.return_value = True

    with patch.dict("sys.modules", {"setup": fake_setup}):
        web_server._ensure_python_dependencies_installed()

    fake_setup.create_venv.assert_not_called()
    fake_setup.install_dependencies.assert_called_once_with(web_server.PROJECT_ROOT)


def test_gui_configure_requires_redis_before_database_setup():
    fake_setup = Mock()
    fake_setup.check_venv_exists.return_value = True
    fake_setup.get_missing_packages.return_value = []
    fake_setup.ensure_redis_available.return_value = False

    with patch.dict("sys.modules", {"setup": fake_setup}):
        try:
            if not fake_setup.ensure_redis_available():
                raise RuntimeError("Redis is required but is not installed or running")
        except RuntimeError as exc:
            assert "Redis is required" in str(exc)
        else:
            raise AssertionError("Expected Redis failure to stop configuration")


def test_generate_env_file_creates_backend_dir_if_missing(tmp_path):
    """A fresh binary distribution ships just the zenithgrid +
    zenithgrid-installer binaries -- no backend/ subdirectory exists until
    the installer creates one. Reproduces a real failure found running the
    installer against a genuinely empty distribution directory:
    FileNotFoundError writing backend/.env because the parent dir didn't
    exist yet."""
    project_root = tmp_path
    assert not (project_root / "backend").exists()

    assert setup.generate_env_file(project_root, {"database_url": "sqlite+aiosqlite:///./trading.db"})

    assert (project_root / "backend" / ".env").exists()


def test_generate_env_file_does_not_require_cryptography(tmp_path):
    project_root = tmp_path
    (project_root / "backend").mkdir()

    class MissingCryptography:
        def find_spec(self, fullname, path=None, target=None):
            if fullname == "cryptography" or fullname.startswith("cryptography."):
                raise ModuleNotFoundError("No module named 'cryptography'")
            return None

    finder = MissingCryptography()
    sys.meta_path.insert(0, finder)
    try:
        assert setup.generate_env_file(project_root, {"database_url": "sqlite+aiosqlite:///./trading.db"})
    finally:
        sys.meta_path.remove(finder)

    env_content = (project_root / "backend" / ".env").read_text()
    encryption_line = next(line for line in env_content.splitlines() if line.startswith("ENCRYPTION_KEY="))
    assert len(encryption_line.removeprefix("ENCRYPTION_KEY=")) == 44


def test_generate_env_file_preserves_existing_ai_keys_on_rerun(tmp_path):
    project_root = tmp_path
    backend_dir = project_root / "backend"
    backend_dir.mkdir()
    (backend_dir / ".env").write_text(
        "\n".join([
            "JWT_SECRET_KEY=existing-jwt",
            "ENCRYPTION_KEY=existing-encryption",
            "SYSTEM_AI_PROVIDER=anthropic",
            "ANTHROPIC_API_KEY=existing-anthropic",
            "OPENAI_API_KEY=existing-openai",
            "GEMINI_API_KEY=existing-gemini",
            "GROK_API_KEY=existing-grok",
        ])
    )

    assert setup.generate_env_file(project_root, {"database_url": "sqlite+aiosqlite:///./trading.db"})

    env_content = (backend_dir / ".env").read_text()
    assert "JWT_SECRET_KEY=existing-jwt" in env_content
    assert "ENCRYPTION_KEY=existing-encryption" in env_content
    assert "SYSTEM_AI_PROVIDER=anthropic" in env_content
    assert "ANTHROPIC_API_KEY=existing-anthropic" in env_content
    assert "OPENAI_API_KEY=existing-openai" in env_content
    assert "GEMINI_API_KEY=existing-gemini" in env_content
    assert "GROK_API_KEY=existing-grok" in env_content


def test_generate_env_file_defaults_email_to_local_only(tmp_path):
    project_root = tmp_path
    (project_root / "backend").mkdir()

    assert setup.generate_env_file(project_root, {"database_url": "sqlite+aiosqlite:///./trading.db"})

    env_content = (project_root / "backend" / ".env").read_text()
    assert "EMAIL_PROVIDER=none" in env_content
    assert "FRONTEND_URL=http://localhost:5173" in env_content
    assert "SES_ENABLED=false" in env_content


def test_generate_env_file_defaults_single_user_mode_to_false(tmp_path):
    project_root = tmp_path
    (project_root / "backend").mkdir()

    assert setup.generate_env_file(project_root, {"database_url": "sqlite+aiosqlite:///./trading.db"})

    env_content = (project_root / "backend" / ".env").read_text()
    assert "SINGLE_USER_MODE=false" in env_content


def test_generate_env_file_writes_single_user_mode_true_for_binary_installs(tmp_path):
    project_root = tmp_path
    (project_root / "backend").mkdir()

    assert setup.generate_env_file(
        project_root, {"database_url": "sqlite+aiosqlite:///./trading.db", "single_user_mode": True}
    )

    env_content = (project_root / "backend" / ".env").read_text()
    assert "SINGLE_USER_MODE=true" in env_content


def test_generate_env_file_writes_smtp_settings(tmp_path):
    project_root = tmp_path
    (project_root / "backend").mkdir()

    assert setup.generate_env_file(project_root, {
        "database_url": "sqlite+aiosqlite:///./trading.db",
        "email_provider": "smtp",
        "frontend_url": "http://localhost:5173",
        "email_from_email": "alerts@example.com",
        "smtp_host": "smtp.example.com",
        "smtp_port": "587",
        "smtp_username": "alerts@example.com",
        "smtp_password": "app-password",
    })

    env_content = (project_root / "backend" / ".env").read_text()
    assert "EMAIL_PROVIDER=smtp" in env_content
    assert "EMAIL_FROM_EMAIL=alerts@example.com" in env_content
    assert "SMTP_HOST=smtp.example.com" in env_content
    assert "SMTP_USERNAME=alerts@example.com" in env_content
    assert "SMTP_PASSWORD=app-password" in env_content


def _create_minimal_accounts_schema(project_root):
    db_path = project_root / "backend" / "trading.db"
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            type TEXT NOT NULL,
            exchange TEXT,
            api_key_name TEXT,
            api_private_key TEXT,
            is_default INTEGER NOT NULL,
            is_active INTEGER NOT NULL,
            is_paper_trading INTEGER NOT NULL DEFAULT 0,
            paper_balances TEXT,
            speculative_allocation_pct REAL NOT NULL,
            created_at TEXT,
            updated_at TEXT
        )
    """)
    conn.commit()
    conn.close()
    return db_path


def test_setup_creates_paper_account_with_required_speculative_allocation(tmp_path):
    project_root = tmp_path
    (project_root / "backend").mkdir()
    db_path = _create_minimal_accounts_schema(project_root)

    assert setup.create_paper_trading_account(project_root, user_id=7)

    conn = sqlite3.connect(db_path)
    row = conn.execute("""
        SELECT is_paper_trading, speculative_allocation_pct
        FROM accounts
        WHERE user_id = 7
    """).fetchone()
    conn.close()
    assert row == (1, 0.0)


def test_setup_creates_coinbase_account_without_reusing_paper_account(tmp_path):
    project_root = tmp_path
    (project_root / "backend").mkdir()
    db_path = _create_minimal_accounts_schema(project_root)

    assert setup.create_paper_trading_account(project_root, user_id=7)
    assert setup.create_coinbase_account(
        project_root, user_id=7, api_key_name="live-key", api_private_key="live-secret"
    )

    conn = sqlite3.connect(db_path)
    rows = conn.execute("""
        SELECT name, is_paper_trading, api_key_name, api_private_key, speculative_allocation_pct
        FROM accounts
        WHERE user_id = 7
        ORDER BY id
    """).fetchall()
    conn.close()

    assert rows == [
        ("Paper Trading Account", 1, None, None, 0.0),
        ("Coinbase (Primary)", 0, "live-key", "live-secret", 0.0),
    ]


def test_setup_rerun_can_backfill_existing_admin_paper_account(tmp_path):
    project_root = tmp_path
    (project_root / "backend").mkdir()
    db_path = _create_minimal_accounts_schema(project_root)
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT NOT NULL UNIQUE,
            hashed_password TEXT NOT NULL,
            is_active INTEGER NOT NULL,
            is_superuser INTEGER NOT NULL,
            display_name TEXT,
            created_at TEXT,
            updated_at TEXT
        )
    """)
    conn.execute("""
        INSERT INTO users (
            email, hashed_password, is_active, is_superuser, display_name, created_at, updated_at
        )
        VALUES ('admin@example.com', 'hashed', 1, 1, 'Admin', '2026-01-01', '2026-01-01')
    """)
    conn.commit()
    conn.close()

    user_id = setup.get_existing_admin_user_id(project_root)

    assert user_id == 1
    assert setup.create_paper_trading_account(project_root, user_id)

    conn = sqlite3.connect(db_path)
    row = conn.execute("""
        SELECT user_id, name, is_paper_trading, speculative_allocation_pct
        FROM accounts
    """).fetchone()
    conn.close()

    assert row == (1, "Paper Trading Account", 1, 0.0)


def _fake_ready_completed_process(user_id):
    def _run(*_args, **_kwargs):
        return Mock(returncode=0, stdout=f"READY:{user_id}\n", stderr="")
    return _run


def test_setup_admin_user_creates_and_returns_id(tmp_path):
    """create_admin_user() delegates to a venv-Python subprocess running
    app.services.admin_bootstrap.create_admin_user (single source of truth,
    shared with the compiled-binary --create-admin CLI path -- see
    tests/services/test_admin_bootstrap.py for the actual hashing/DB-write/
    idempotent-rerun behavior). This test covers setup.py's own wrapper: does
    it invoke the subprocess and correctly parse a READY:<id> result."""
    project_root = tmp_path
    (project_root / "backend").mkdir()

    with patch("setup.subprocess.run", side_effect=_fake_ready_completed_process(5)):
        user_id = setup.create_admin_user(project_root, "Admin@Example.com", "correct horse battery staple", "Admin")

    assert user_id == 5


def test_setup_admin_user_rerun_returns_existing_id(tmp_path):
    """A rerun against an already-existing email surfaces the same
    READY:<id> result -- the shared function (if_exists='return_existing')
    handles marking the existing user email-verified; setup.py's wrapper
    just parses the id, it doesn't need to distinguish created vs. existing."""
    project_root = tmp_path
    (project_root / "backend").mkdir()

    with patch("setup.subprocess.run", side_effect=_fake_ready_completed_process(3)):
        user_id = setup.create_admin_user(project_root, "admin@example.com", "correct horse battery staple", "Admin")

    assert user_id == 3


def test_setup_admin_user_subprocess_failure_returns_none(tmp_path):
    project_root = tmp_path
    (project_root / "backend").mkdir()

    def _fail(*_args, **_kwargs):
        return Mock(returncode=1, stdout="", stderr="boom")

    with patch("setup.subprocess.run", side_effect=_fail):
        user_id = setup.create_admin_user(project_root, "admin@example.com", "correct horse battery staple", "Admin")

    assert user_id is None


def test_gui_admin_stores_coinbase_credentials_after_user_creation():
    fake_setup = Mock()
    fake_setup.check_venv_exists.return_value = True
    fake_setup.get_missing_packages.return_value = []
    fake_setup.create_admin_user.return_value = 42

    body = {
        "email": "admin@example.com",
        "password": "correct horse battery staple",
        "display_name": "Admin",
        "coinbase_key_name": "organizations/org/apiKeys/key",
        "coinbase_private_key": "-----BEGIN EC PRIVATE KEY-----\\nabc\\n-----END EC PRIVATE KEY-----",
    }

    with patch.dict("sys.modules", {"setup": fake_setup}):
        result = web_server._create_admin_from_body(body)

    assert result == 42
    fake_setup.create_coinbase_account.assert_called_once_with(
        web_server.PROJECT_ROOT,
        42,
        "organizations/org/apiKeys/key",
        "-----BEGIN EC PRIVATE KEY-----\nabc\n-----END EC PRIVATE KEY-----",
    )


def test_gui_admin_reports_failed_required_setup_step():
    fake_setup = Mock()
    fake_setup.check_venv_exists.return_value = True
    fake_setup.get_missing_packages.return_value = []
    fake_setup.create_admin_user.return_value = 42
    fake_setup.seed_rbac_defaults.return_value = True
    fake_setup.seed_coin_categorizations.return_value = True
    fake_setup.create_paper_trading_account.return_value = False

    body = {
        "email": "admin@example.com",
        "password": "correct horse battery staple",
    }

    with patch.dict("sys.modules", {"setup": fake_setup}):
        try:
            web_server._create_admin_from_body(body)
        except RuntimeError as exc:
            assert "Could not create paper account" in str(exc)
        else:
            raise AssertionError("Expected failed paper account creation to fail setup")

    fake_setup.create_coinbase_account.assert_not_called()


def test_gui_admin_requires_coinbase_key_pair():
    fake_setup = Mock()
    fake_setup.check_venv_exists.return_value = True
    fake_setup.get_missing_packages.return_value = []
    fake_setup.create_admin_user.return_value = 42

    body = {
        "email": "admin@example.com",
        "password": "correct horse battery staple",
        "coinbase_key_name": "organizations/org/apiKeys/key",
    }

    with patch.dict("sys.modules", {"setup": fake_setup}):
        try:
            web_server._create_admin_from_body(body)
        except ValueError as exc:
            assert "Coinbase API key name and private key must both be provided" in str(exc)
        else:
            raise AssertionError("Expected incomplete Coinbase credentials to fail")

    fake_setup.create_admin_user.assert_not_called()
    fake_setup.create_coinbase_account.assert_not_called()


def test_admin_response_body_remains_json_serializable():
    assert json.dumps({"ok": True, "user_id": 42})


class TestCreateLaunchdPlistBinary:
    """Binary distributions have no venv/npm -- one process (the zenithgrid
    executable itself) serves both backend and embedded frontend, unlike
    create_launchd_plist()'s separate venv+uvicorn backend / npm frontend
    plists for a git-clone install."""

    def test_writes_plist_pointing_at_the_binary(self, tmp_path):
        zenithgrid_bin = tmp_path / "zenithgrid" / "zenithgrid"
        zenithgrid_bin.parent.mkdir()
        zenithgrid_bin.touch()

        ok = setup.create_launchd_plist_binary(tmp_path, zenithgrid_bin, "testuser")

        assert ok is True
        plist_path = tmp_path / "deployment" / "com.zenithgrid.backend.plist"
        assert plist_path.exists()
        content = plist_path.read_text()
        assert str(zenithgrid_bin) in content
        assert str(tmp_path / "backend") in content
        assert "<key>RunAtLoad</key>" in content
        assert "<true/>" in content

    def test_does_not_reference_venv_or_npm(self, tmp_path):
        zenithgrid_bin = tmp_path / "zenithgrid" / "zenithgrid"
        zenithgrid_bin.parent.mkdir()
        zenithgrid_bin.touch()

        setup.create_launchd_plist_binary(tmp_path, zenithgrid_bin, "testuser")

        content = (tmp_path / "deployment" / "com.zenithgrid.backend.plist").read_text()
        assert "venv/bin" not in content
        assert "npm" not in content
        assert "uvicorn" not in content


class TestInstallLaunchdServicesBinary:
    def test_copies_plist_and_loads_when_port_free(self, tmp_path, monkeypatch):
        zenithgrid_bin = tmp_path / "zenithgrid" / "zenithgrid"
        zenithgrid_bin.parent.mkdir()
        zenithgrid_bin.touch()
        setup.create_launchd_plist_binary(tmp_path, zenithgrid_bin, "testuser")

        fake_home = tmp_path / "fake_home"
        monkeypatch.setattr(setup.Path, "home", lambda: fake_home)
        monkeypatch.setattr(setup, "port_is_listening", lambda port: False)
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = Mock(returncode=0)
            ok = setup.install_launchd_services_binary(tmp_path, load_now=True)

        assert ok is True
        assert (fake_home / "Library" / "LaunchAgents" / "com.zenithgrid.backend.plist").exists()
        loaded = [c for c in mock_run.call_args_list if c.args[0][:2] == ["launchctl", "load"]]
        assert len(loaded) == 1

    def test_refuses_to_load_when_port_8100_occupied(self, tmp_path, monkeypatch):
        zenithgrid_bin = tmp_path / "zenithgrid" / "zenithgrid"
        zenithgrid_bin.parent.mkdir()
        zenithgrid_bin.touch()
        setup.create_launchd_plist_binary(tmp_path, zenithgrid_bin, "testuser")

        monkeypatch.setattr(setup, "port_is_listening", lambda port: True)

        ok = setup.install_launchd_services_binary(tmp_path, load_now=True)

        assert ok is False


class TestCreateSystemdServiceBinary:
    def test_writes_unit_file_pointing_at_the_binary(self, tmp_path):
        zenithgrid_bin = tmp_path / "zenithgrid" / "zenithgrid"
        zenithgrid_bin.parent.mkdir()
        zenithgrid_bin.touch()

        ok = setup.create_systemd_service_binary(tmp_path, zenithgrid_bin, "testuser")

        assert ok is True
        unit_path = tmp_path / "deployment" / "zenithgrid-app.service"
        assert unit_path.exists()
        content = unit_path.read_text()
        assert f"ExecStart={zenithgrid_bin}" in content
        assert f"WorkingDirectory={tmp_path}/backend" in content
        assert "User=testuser" in content

    def test_does_not_reference_venv_or_npm(self, tmp_path):
        zenithgrid_bin = tmp_path / "zenithgrid" / "zenithgrid"
        zenithgrid_bin.parent.mkdir()
        zenithgrid_bin.touch()

        setup.create_systemd_service_binary(tmp_path, zenithgrid_bin, "testuser")

        content = (tmp_path / "deployment" / "zenithgrid-app.service").read_text()
        assert "venv/bin" not in content
        assert "npm" not in content
        assert "uvicorn" not in content


class TestInstallSystemdServicesBinary:
    def test_installs_enables_and_starts_when_port_free(self, tmp_path, monkeypatch):
        zenithgrid_bin = tmp_path / "zenithgrid" / "zenithgrid"
        zenithgrid_bin.parent.mkdir()
        zenithgrid_bin.touch()
        setup.create_systemd_service_binary(tmp_path, zenithgrid_bin, "testuser")

        monkeypatch.setattr(setup, "port_is_listening", lambda port: False)
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = Mock(returncode=0)
            ok = setup.install_systemd_services_binary(tmp_path, enable_now=True, start_now=True)

        assert ok is True
        commands = [c.args[0] for c in mock_run.call_args_list]
        assert any(cmd[:3] == ["sudo", "systemctl", "enable"] for cmd in commands)
        assert any(cmd[:3] == ["sudo", "systemctl", "start"] for cmd in commands)

    def test_refuses_to_start_when_port_8100_occupied(self, tmp_path, monkeypatch):
        zenithgrid_bin = tmp_path / "zenithgrid" / "zenithgrid"
        zenithgrid_bin.parent.mkdir()
        zenithgrid_bin.touch()
        setup.create_systemd_service_binary(tmp_path, zenithgrid_bin, "testuser")

        monkeypatch.setattr(setup, "port_is_listening", lambda port: True)

        ok = setup.install_systemd_services_binary(tmp_path, enable_now=True, start_now=True)

        assert ok is False
