"""Tests for the installer engine (installer/engine.py) and the cross-platform
service helpers added to setup.py. All subprocess/network access is mocked;
nothing here touches real services or the network."""

import io
import json
import sys
from pathlib import Path
from unittest.mock import Mock

import setup
from installer import engine


def _result(returncode=0, stdout=""):
    m = Mock()
    m.returncode = returncode
    m.stdout = stdout
    m.stderr = ""
    return m


# ---- dependency manifest -------------------------------------------------

def test_manifest_has_required_fields_and_unique_ids(tmp_path):
    plan = engine.dependency_plan(tmp_path)
    assert plan, "install plan must not be empty"
    ids = [item["id"] for item in plan]
    assert len(ids) == len(set(ids)), "duplicate plan ids"
    for item in plan:
        assert set(item) >= {"id", "label", "why", "mandatory", "status"}
        assert isinstance(item["mandatory"], bool)
        assert item["why"].strip(), f"{item['id']} needs a reason"


def test_manifest_marks_core_deps_mandatory_and_locked(tmp_path):
    by_id = {item["id"]: item for item in engine.dependency_plan(tmp_path)}
    for required in ("redis", "database", "envfile"):
        assert by_id[required]["mandatory"] is True, required
    for optional in ("ai", "coinbase", "autostart"):
        assert by_id[optional]["mandatory"] is False, optional


# ---- python interpreter selection -----------------------------------------

def test_preferred_python_prefers_312_then_311(monkeypatch):
    monkeypatch.setattr(
        setup.shutil, "which",
        lambda name: {"python3.12": "/usr/bin/python3.12"}.get(name),
    )
    assert setup._preferred_python() == "/usr/bin/python3.12"


def test_preferred_python_falls_back_to_running_interpreter(monkeypatch):
    monkeypatch.setattr(setup.shutil, "which", lambda name: None)
    assert setup._preferred_python() == sys.executable


# ---- sqlite url absolutization --------------------------------------------

URL = "sqlite+aiosqlite:///./trading.db"


def test_sqlite_relative_url_anchored_at_backend(tmp_path):
    out = setup._absolute_sqlite_url(tmp_path, URL)
    assert out == f"sqlite+aiosqlite:///{tmp_path}/backend/trading.db"


def test_sqlite_absolute_url_untouched(tmp_path):
    url = "sqlite+aiosqlite:////data/app.db"
    assert setup._absolute_sqlite_url(tmp_path, url) == url


def test_non_sqlite_url_untouched(tmp_path):
    url = "postgresql+asyncpg://u:p@host/db"
    assert setup._absolute_sqlite_url(tmp_path, url) == url


# ---- cross-platform service helpers ---------------------------------------

def _mock_platform(monkeypatch, name):
    import platform as _platform

    monkeypatch.setattr(_platform, "system", lambda: name)


def test_service_enable_macos_uses_launchctl(monkeypatch, tmp_path):
    _mock_platform(monkeypatch, "Darwin")
    (tmp_path / "deployment").mkdir(parents=True)
    (tmp_path / "deployment" / "com.zenithgrid.backend.plist").write_text("<plist/>")
    calls = []
    monkeypatch.setattr(
        setup, "_svc_run",
        lambda argv, **kw: calls.append(argv) or _result(0),
    )
    assert setup.service_action(tmp_path, "backend", "enable") is True
    assert calls[0][:3] == ["launchctl", "load", "-w"]


def test_service_action_rejects_unknown_service_and_action(tmp_path):
    assert setup.service_action(tmp_path, "nope", "enable") is False
    assert setup.service_action(tmp_path, "backend", "dance") is False


def test_service_status_reports_dict_shape(monkeypatch, tmp_path):
    _mock_platform(monkeypatch, "Darwin")
    monkeypatch.setattr(setup, "_svc_run", lambda argv, **kw: _result(0, ""))
    status = setup.service_status(tmp_path)
    assert set(status) == {"backend", "frontend"}
    for entry in status.values():
        assert set(entry) == {"installed", "running", "enabled"}


def test_create_windows_task_scheduler_builds_schtasks_commands(monkeypatch, tmp_path):
    _mock_platform(monkeypatch, "Windows")
    calls = []
    monkeypatch.setattr(
        setup, "_svc_run",
        lambda argv, **kw: calls.append(argv) or _result(0),
    )
    assert setup.create_windows_task_scheduler(tmp_path) is True
    assert len(calls) == 2
    assert calls[0][:3] == ["schtasks", "/create", "/tn"]
    assert "ZenithGridBackend" in calls[0]
    assert "ZenithGridFrontend" in calls[1]


def test_service_start_prefers_windows_service_then_task(monkeypatch, tmp_path):
    _mock_platform(monkeypatch, "Windows")
    calls = []
    monkeypatch.setattr(
        setup, "_svc_run",
        lambda argv, **kw: calls.append(argv) or _result(1),
    )
    assert setup.service_action(tmp_path, "backend", "start") is False
    assert calls[0][:2] == ["sc", "start"]
    assert calls[1][:2] == ["schtasks", "/run"]


# ---- update check ----------------------------------------------------------

def _opener_with(releases):
    def _open(_req):
        return io.BytesIO(json.dumps(releases).encode())
    return _open


def test_update_check_finds_newer_installer_tag():
    releases = [
        {"tag_name": "installer-v1.0.0", "published_at": "2026-01-01T00:00:00Z",
         "html_url": "https://example.invalid/1"},
        {"tag_name": "installer-v1.1.0", "published_at": "2026-02-01T00:00:00Z",
         "html_url": "https://example.invalid/2"},
        {"tag_name": "v3.9.9", "published_at": "2026-03-01T00:00:00Z",
         "html_url": "https://example.invalid/3"},
    ]
    got = engine.check_for_update("installer-v1.0.0",
                                  opener=_opener_with(releases))
    assert got == {"version": "installer-v1.1.0",
                   "url": "https://example.invalid/2"}


def test_update_check_none_when_current():
    releases = [{"tag_name": "installer-v1.1.0", "published_at": "2026-02-01T00:00:00Z",
                 "html_url": "https://example.invalid/2"}]
    assert engine.check_for_update("installer-v1.1.0",
                                   opener=_opener_with(releases)) is None


def test_update_check_none_on_network_failure():
    def _boom(_req):
        raise OSError("offline")

    assert engine.check_for_update("installer-v0.0.0", opener=_boom) is None


# ---- uninstall safety ------------------------------------------------------

def _scaffold(root: Path):
    (root / "backend").mkdir(parents=True)
    (root / "frontend").mkdir(parents=True)
    (root / "deployment").mkdir(parents=True)
    (root / "backend" / "trading.db").write_text("data")
    (root / "backend" / ".env").write_text("secret")
    (root / "backend" / "venv").mkdir()
    (root / "frontend" / "node_modules").mkdir()


def test_uninstall_keeps_user_data_by_default(tmp_path, monkeypatch):
    _scaffold(tmp_path)
    monkeypatch.setattr(setup, "service_action", lambda *a: True)
    monkeypatch.setattr(setup, "_svc_run", lambda *a, **k: _result(0))
    import platform as _platform

    monkeypatch.setattr(_platform, "system", lambda: "Darwin")
    ok, messages = engine.uninstall(tmp_path)
    assert ok is True
    assert (tmp_path / "backend" / "trading.db").exists()
    assert (tmp_path / "backend" / ".env").exists()
    assert not (tmp_path / "backend" / "venv").exists()
    assert any("kept user data" in m for m in messages)


def test_uninstall_with_data_flag_backs_up_first(tmp_path, monkeypatch):
    _scaffold(tmp_path)
    monkeypatch.setattr(setup, "service_action", lambda *a: True)
    monkeypatch.setattr(setup, "_svc_run", lambda *a, **k: _result(0))
    import platform as _platform

    monkeypatch.setattr(_platform, "system", lambda: "Darwin")
    ok, _ = engine.uninstall(tmp_path, remove_data=True,
                             backup_dir=str(tmp_path / "mybackup"))
    assert ok is True
    assert (tmp_path / "mybackup" / "trading.db.pre-uninstall-backup").exists()
    assert not (tmp_path / "backend" / "trading.db").exists()


def test_uninstall_never_touches_outside_root(tmp_path, monkeypatch):
    _scaffold(tmp_path)
    outside = tmp_path.parent / "decoy.txt"
    outside.write_text("precious")
    monkeypatch.setattr(setup, "service_action", lambda *a: True)
    monkeypatch.setattr(setup, "_svc_run", lambda *a, **k: _result(0))
    import platform as _platform

    monkeypatch.setattr(_platform, "system", lambda: "Darwin")
    engine.uninstall(tmp_path, remove_data=True)
    assert outside.read_text() == "precious"


def test_uninstall_plan_lists_data_separately(tmp_path):
    _scaffold(tmp_path)
    plan = {item["id"]: item["paths"] for item in engine.uninstall_plan(tmp_path)}
    assert any("trading.db" in p for p in plan["database"])
    assert any(".env" in p for p in plan["env_file"])
