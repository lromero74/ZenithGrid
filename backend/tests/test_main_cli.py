"""Tests for backend/app/main.py's CLI argv parsing.

Supports one-shot bootstrap modes for the compiled binary distribution
(zenithgrid --init-db, zenithgrid --create-admin ...), alongside the
existing default (no flags -> serve via uvicorn). Kept as a pure function
separate from the `if __name__ == "__main__":` block so it's testable
without actually starting a server or touching the database.
"""

import pytest

from app.main import parse_cli_args


class TestParseCliArgs:
    def test_no_args_means_serve(self):
        assert parse_cli_args([]) == {"mode": "serve"}

    def test_init_db(self):
        assert parse_cli_args(["--init-db"]) == {"mode": "init-db"}

    def test_fingerprint(self):
        assert parse_cli_args(["--fingerprint"]) == {"mode": "fingerprint"}

    def test_activate_license(self):
        result = parse_cli_args(["--activate-license=ZG-ABCD-1234-EFGH-5678"])
        assert result == {"mode": "activate-license", "license_key": "ZG-ABCD-1234-EFGH-5678"}

    def test_activate_license_requires_a_value(self):
        with pytest.raises(ValueError, match="--activate-license"):
            parse_cli_args(["--activate-license"])

    def test_create_admin_all_fields(self):
        result = parse_cli_args([
            "--create-admin", "--email=admin@example.com", "--password=hunter2",
            "--display-name=Admin",
        ])
        assert result == {
            "mode": "create-admin",
            "email": "admin@example.com",
            "password": "hunter2",
            "display_name": "Admin",
        }

    def test_create_admin_without_optional_display_name(self):
        result = parse_cli_args(["--create-admin", "--email=a@b.com", "--password=x"])
        assert result == {
            "mode": "create-admin",
            "email": "a@b.com",
            "password": "x",
            "display_name": None,
        }

    def test_create_admin_missing_email_raises(self):
        with pytest.raises(ValueError, match="--email"):
            parse_cli_args(["--create-admin", "--password=x"])

    def test_create_admin_missing_password_raises(self):
        with pytest.raises(ValueError, match="--password"):
            parse_cli_args(["--create-admin", "--email=a@b.com"])

    def test_unknown_flag_raises(self):
        with pytest.raises(ValueError, match="--bogus"):
            parse_cli_args(["--bogus"])
