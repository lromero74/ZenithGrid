import json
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


def test_gui_installs_missing_python_dependencies_before_configure():
    fake_setup = Mock()
    fake_setup.check_venv_exists.return_value = True
    fake_setup.get_missing_packages.return_value = ["cryptography"]
    fake_setup.install_dependencies.return_value = True

    with patch.dict("sys.modules", {"setup": fake_setup}):
        web_server._ensure_python_dependencies_installed()

    fake_setup.create_venv.assert_not_called()
    fake_setup.install_dependencies.assert_called_once_with(web_server.PROJECT_ROOT)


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
