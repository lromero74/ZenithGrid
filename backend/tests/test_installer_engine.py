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
    backups = list((tmp_path / "mybackup").glob("trading.db.pre-uninstall-*"))
    assert len(backups) == 1 and backups[0].read_text() == "data"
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


# ---- antagonistic-review fixes (T-installer-fixes) -------------------------

import hmac as _hmac  # noqa: E402
import os as _os  # noqa: E402
import platform as _platform_mod  # noqa: E402
import stat as _stat  # noqa: E402


def _noop_services(monkeypatch):
    monkeypatch.setattr(setup, "service_action", lambda *a: True)
    monkeypatch.setattr(setup, "_svc_run", lambda *a, **k: _result(0))
    monkeypatch.setattr(_platform_mod, "system", lambda: "Darwin")


def test_uninstall_backs_up_env_before_removing_it(tmp_path, monkeypatch):
    _scaffold(tmp_path)
    (tmp_path / "backend" / "trading.db").write_bytes(b"DB-BYTES")
    (tmp_path / "backend" / ".env").write_bytes(b"ENCRYPTION_KEY=abc123\n")
    _noop_services(monkeypatch)
    dest = tmp_path / "bk"
    ok, messages = engine.uninstall(tmp_path, remove_data=True, backup_dir=str(dest))
    assert ok is True
    env_backups = list(dest.glob(".env.pre-uninstall-*"))
    assert len(env_backups) == 1
    assert env_backups[0].read_bytes() == b"ENCRYPTION_KEY=abc123\n"
    assert _stat.S_IMODE(_os.stat(env_backups[0]).st_mode) == 0o600
    db_backups = list(dest.glob("trading.db.pre-uninstall-*"))
    assert len(db_backups) == 1 and db_backups[0].read_bytes() == b"DB-BYTES"
    assert not (tmp_path / "backend" / ".env").exists()


def test_uninstall_returns_false_when_env_cannot_be_removed(tmp_path, monkeypatch):
    _scaffold(tmp_path)
    _noop_services(monkeypatch)
    real_remove = _os.remove
    env_path = str(tmp_path / "backend" / ".env")

    def _refuse_env(p, *a, **k):
        if str(p) == env_path:
            raise PermissionError("locked")
        return real_remove(p, *a, **k)

    monkeypatch.setattr(engine.os, "remove", _refuse_env)
    ok, messages = engine.uninstall(tmp_path, remove_data=True,
                                    backup_dir=str(tmp_path / "bk"))
    assert ok is False
    assert any("could not remove" in m and ".env" in m for m in messages)


def test_uninstall_returns_false_when_service_teardown_fails(tmp_path, monkeypatch):
    _scaffold(tmp_path)
    _noop_services(monkeypatch)

    def _boom(*a):
        raise RuntimeError("launchctl exploded")

    monkeypatch.setattr(setup, "service_action", _boom)
    ok, messages = engine.uninstall(tmp_path)
    assert ok is False
    assert any("service teardown had issues" in m for m in messages)


def test_uninstall_returns_false_when_venv_cannot_be_removed(tmp_path, monkeypatch):
    _scaffold(tmp_path)
    _noop_services(monkeypatch)
    # rmtree ignores errors, so a stubborn directory must be detected afterwards.
    monkeypatch.setattr(engine.shutil, "rmtree", lambda *a, **k: None)
    ok, messages = engine.uninstall(tmp_path)
    assert ok is False
    assert any("backend/venv" in m for m in messages)


def test_uninstall_clean_run_still_returns_true(tmp_path, monkeypatch):
    _scaffold(tmp_path)
    _noop_services(monkeypatch)
    ok, _ = engine.uninstall(tmp_path)
    assert ok is True


def test_update_check_compares_numeric_tuples_not_strings():
    releases = [{"tag_name": "installer-v0.10.0", "published_at": "2026-02-01T00:00:00Z",
                 "html_url": "https://example.invalid/10"}]
    got = engine.check_for_update("installer-v0.9.0", opener=_opener_with(releases))
    assert got is not None and got["version"] == "installer-v0.10.0"


def test_update_check_equal_version_is_none():
    releases = [{"tag_name": "installer-v0.10.0", "published_at": "2026-02-01T00:00:00Z",
                 "html_url": "https://example.invalid/10"}]
    assert engine.check_for_update("installer-v0.10.0",
                                   opener=_opener_with(releases)) is None


def test_update_check_ignores_junk_tags():
    releases = [
        {"tag_name": "installer-vabc", "published_at": "2026-03-01T00:00:00Z",
         "html_url": "x"},
        {"tag_name": "installer-v1.x.0", "published_at": "2026-03-02T00:00:00Z",
         "html_url": "y"},
        {"tag_name": "installer-v1..2", "published_at": "2026-03-03T00:00:00Z",
         "html_url": "z"},
        {"tag_name": "installer-v0.9.5", "published_at": "2026-01-01T00:00:00Z",
         "html_url": "ok"},
    ]
    got = engine.check_for_update("installer-v0.9.0", opener=_opener_with(releases))
    assert got == {"version": "installer-v0.9.5", "url": "ok"}


def test_update_check_ignores_tags_without_the_prefix_even_if_digits_follow():
    # 'abcdefghijk1.2'[11:] == '1.2' would parse if the prefix check were skipped.
    releases = [{"tag_name": "abcdefghijk1.2", "published_at": "2026-03-01T00:00:00Z",
                 "html_url": "x"}]
    assert engine.check_for_update("installer-v0.9.0", opener=_opener_with(releases)) is None


def test_update_check_dev_build_still_reports_newest_valid_tag():
    releases = [
        {"tag_name": "installer-v0.9.0", "published_at": "2026-01-01T00:00:00Z",
         "html_url": "a"},
        {"tag_name": "installer-vjunk", "published_at": "2026-05-01T00:00:00Z",
         "html_url": "junk"},
        {"tag_name": "installer-v0.10.0", "published_at": "2026-02-01T00:00:00Z",
         "html_url": "b"},
    ]
    got = engine.check_for_update("dev", opener=_opener_with(releases))
    assert got == {"version": "installer-v0.10.0", "url": "b"}


def test_token_compare_uses_hmac_compare_digest(monkeypatch):
    from installer import web_server
    calls = []
    real = _hmac.compare_digest

    def _spy(a, b):
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(web_server.hmac, "compare_digest", _spy)

    class _Fake:
        path = "/?token=" + web_server.TOKEN
        headers = {}
        _authed = web_server.Handler._authed

    assert _Fake()._authed() is True
    assert calls and calls[0][1] == web_server.TOKEN.encode("utf-8")


def test_index_html_escapes_server_message():
    html = (Path(__file__).resolve().parents[2] / "installer" / "index.html").read_text()
    assert "box.innerHTML = 'failed: '+(r.message" not in html
    assert "box.innerHTML = 'failed: '+esc(r.message" in html


# ---- review round 2 (NO-GO on bfc5c529f) ---------------------------------

def _authed_for(token_query):
    from installer import web_server

    class _Fake:
        path = "/?token=" + token_query
        headers = {}
        _authed = web_server.Handler._authed

    return _Fake()._authed(), web_server


def test_token_check_rejects_non_ascii_without_crashing():
    ok, _ = _authed_for("%C3%A9")  # 'é' in the query string
    assert ok is False


def test_token_check_empty_wrong_and_right():
    assert _authed_for("")[0] is False
    assert _authed_for("wrong-token")[0] is False
    ok, web_server = _authed_for(web_server_token())
    assert ok is True


def web_server_token():
    from installer import web_server
    return web_server.TOKEN


def test_repeated_uninstalls_never_overwrite_earlier_backups(tmp_path, monkeypatch):
    _noop_services(monkeypatch)
    dest = tmp_path / "bk"
    _scaffold(tmp_path)
    (tmp_path / "backend" / "trading.db").write_bytes(b"ORIGINAL-DB")
    (tmp_path / "backend" / ".env").write_bytes(b"KEY-ORIGINAL")
    engine.uninstall(tmp_path, remove_data=True, backup_dir=str(dest))
    # reinstall: fresh db and a NEW key, then uninstall again immediately
    (tmp_path / "backend" / "trading.db").write_bytes(b"SECOND-DB")
    (tmp_path / "backend" / ".env").write_bytes(b"KEY-SECOND")
    engine.uninstall(tmp_path, remove_data=True, backup_dir=str(dest))
    dbs = sorted(p.read_bytes() for p in dest.glob("trading.db.pre-uninstall-*"))
    envs = sorted(p.read_bytes() for p in dest.glob(".env.pre-uninstall-*"))
    assert dbs == [b"ORIGINAL-DB", b"SECOND-DB"]
    assert envs == [b"KEY-ORIGINAL", b"KEY-SECOND"]


def test_symlinked_venv_pointing_outside_root_is_left_alone(tmp_path, monkeypatch):
    root = tmp_path / "root"
    _scaffold(root)
    _noop_services(monkeypatch)
    outside_dir = tmp_path / "outside-venv"
    outside_dir.mkdir()
    (outside_dir / "keep.txt").write_text("precious")
    import shutil as _sh
    _sh.rmtree(root / "backend" / "venv")
    (root / "backend" / "venv").symlink_to(outside_dir, target_is_directory=True)
    ok, messages = engine.uninstall(root)
    assert (outside_dir / "keep.txt").read_text() == "precious"
    assert ok is True
    assert not any("backend/venv" in m for m in messages)


def test_symlinked_node_modules_pointing_outside_root_is_left_alone(tmp_path, monkeypatch):
    root = tmp_path / "root"
    _scaffold(root)
    _noop_services(monkeypatch)
    outside_dir = tmp_path / "outside-nm"
    outside_dir.mkdir()
    (outside_dir / "keep.txt").write_text("precious")
    import shutil as _sh
    _sh.rmtree(root / "frontend" / "node_modules")
    (root / "frontend" / "node_modules").symlink_to(outside_dir, target_is_directory=True)
    ok, messages = engine.uninstall(root)
    assert (outside_dir / "keep.txt").read_text() == "precious"
    assert ok is True
    assert not any("node_modules" in m for m in messages)


def test_symlinked_env_pointing_outside_root_is_never_read_or_removed(tmp_path, monkeypatch):
    root = tmp_path / "root"
    _scaffold(root)
    _noop_services(monkeypatch)
    outside_file = tmp_path / "outside-env"
    outside_file.write_bytes(b"OUTSIDE-SECRET")
    (root / "backend" / ".env").unlink()
    (root / "backend" / ".env").symlink_to(outside_file)
    dest = tmp_path / "bk"
    ok, messages = engine.uninstall(root, remove_data=True, backup_dir=str(dest))
    assert outside_file.read_bytes() == b"OUTSIDE-SECRET"
    assert not list(dest.glob(".env.pre-uninstall-*"))
    assert not any(".env" in m for m in messages)
    assert ok is True


def test_path_escape_guard_refuses_when_realpath_fails(tmp_path, monkeypatch):
    _scaffold(tmp_path)
    _noop_services(monkeypatch)

    def _no_realpath(*a, **k):
        raise OSError("cannot resolve")

    monkeypatch.setattr(engine.os.path, "realpath", _no_realpath)
    ok, messages = engine.uninstall(tmp_path)
    assert (tmp_path / "backend" / "venv").is_dir()
    assert not any(m.startswith("removed backend/venv") for m in messages)


def test_uninstall_plan_lists_exact_paths(tmp_path):
    plan = {item["id"]: item["paths"] for item in engine.uninstall_plan(tmp_path)}
    assert plan["venv"] == [str(tmp_path / "backend" / "venv")]
    assert plan["node_modules"] == [str(tmp_path / "frontend" / "node_modules")]
    assert plan["database"] == [str(tmp_path / "backend" / "trading.db")]
    assert plan["env_file"] == [str(tmp_path / "backend" / ".env")]
    assert plan["launchd_agents"] == [
        str(tmp_path / "deployment" / "com.zenithgrid.backend.plist"),
        str(tmp_path / "deployment" / "com.zenithgrid.frontend.plist"),
    ]


def test_linux_branch_disables_systemd_units(tmp_path, monkeypatch):
    _scaffold(tmp_path)
    calls = []
    monkeypatch.setattr(setup, "service_action", lambda *a: True)
    monkeypatch.setattr(setup, "_svc_run", lambda cmd, *a, **k: calls.append(cmd) or _result(0))
    monkeypatch.setattr(_platform_mod, "system", lambda: "Linux")
    ok, messages = engine.uninstall(tmp_path)
    assert ok is True
    assert ["sudo", "systemctl", "disable", "--now", "zenith-backend"] in calls
    assert ["sudo", "systemctl", "disable", "--now", "zenith-frontend"] in calls
    assert "systemd units disabled" in messages


def test_windows_branch_removes_tasks_and_services(tmp_path, monkeypatch):
    _scaffold(tmp_path)
    seen = []
    monkeypatch.setattr(setup, "service_action", lambda *a: True)
    monkeypatch.setattr(setup, "delete_windows_tasks", lambda: seen.append("tasks"))
    monkeypatch.setattr(setup, "delete_windows_services", lambda: seen.append("services"))
    monkeypatch.setattr(_platform_mod, "system", lambda: "Windows")
    ok, messages = engine.uninstall(tmp_path)
    assert ok is True
    assert seen == ["tasks", "services"]
    assert "windows tasks and services removed" in messages


def test_darwin_branch_removes_launch_agent_plists(tmp_path, monkeypatch):
    _scaffold(tmp_path)
    _noop_services(monkeypatch)
    home = tmp_path / "home"
    agents = home / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    plist = agents / "com.zenithgrid.backend.plist"
    plist.write_text("<plist/>")
    monkeypatch.setenv("HOME", str(home))
    ok, messages = engine.uninstall(tmp_path)
    assert ok is True
    assert not plist.exists()
    assert "removed LaunchAgent com.zenithgrid.backend" in messages


def test_dependency_plan_database_and_env_status_follow_files(tmp_path):
    def _status_of(item_id):
        items = {i["id"]: i for i in engine.dependency_plan(tmp_path)}
        return items[item_id]["status"]

    assert _status_of("database") == "missing"
    assert _status_of("envfile") == "missing"
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "trading.db").write_text("x")
    assert _status_of("database") == "ready"
    assert _status_of("envfile") == "missing"
    (tmp_path / "backend" / ".env").write_text("x")
    assert _status_of("envfile") == "ready"


# ---- update check: prerelease filter + stable-channel cap -------------------

def _opener_with_channel(releases, channel):
    """Opener routing by URL: the channel pointer (contents API) vs releases.

    channel=None simulates an unreachable/invalid pointer fetch.
    """
    import base64 as _b64

    def _open(req):
        url = getattr(req, "full_url", str(req))
        if "contents/" in url:
            if channel is None:
                raise OSError("channel unavailable")
            payload = {"content": _b64.b64encode(json.dumps(channel).encode()).decode()}
            return io.BytesIO(json.dumps(payload).encode())
        return io.BytesIO(json.dumps(releases).encode())

    return _open


def _rel(tag, published, prerelease=False):
    return {"tag_name": tag, "published_at": published,
            "html_url": f"https://example.invalid/{tag}", "prerelease": prerelease}


def test_update_check_never_offers_prerelease():
    releases = [_rel("installer-v1.2.0", "2026-03-01T00:00:00Z", prerelease=True),
                _rel("installer-v1.1.0", "2026-02-01T00:00:00Z")]
    got = engine.check_for_update("installer-v1.0.0", opener=_opener_with(releases))
    assert got == {"version": "installer-v1.1.0",
                   "url": "https://example.invalid/installer-v1.1.0"}


def test_update_check_none_when_only_prerelease_is_newer():
    releases = [_rel("installer-v1.2.0", "2026-03-01T00:00:00Z", prerelease=True),
                _rel("installer-v1.1.0", "2026-02-01T00:00:00Z")]
    assert engine.check_for_update("installer-v1.1.0",
                                   opener=_opener_with(releases)) is None


def test_update_check_capped_by_stable_channel():
    releases = [_rel("installer-v1.2.0", "2026-03-01T00:00:00Z"),
                _rel("installer-v1.1.0", "2026-02-01T00:00:00Z")]
    opener = _opener_with_channel(releases, {"installer": "installer-v1.1.0"})
    got = engine.check_for_update("installer-v1.0.0", opener=opener)
    assert got == {"version": "installer-v1.1.0",
                   "url": "https://example.invalid/installer-v1.1.0"}


def test_update_check_dev_branch_capped_by_stable_channel():
    releases = [_rel("installer-v1.2.0", "2026-03-01T00:00:00Z"),
                _rel("installer-v1.1.0", "2026-02-01T00:00:00Z")]
    opener = _opener_with_channel(releases, {"installer": "installer-v1.1.0"})
    got = engine.check_for_update("dev", opener=opener)
    assert got == {"version": "installer-v1.1.0",
                   "url": "https://example.invalid/installer-v1.1.0"}


def test_update_check_pointer_skipping_held_release_offers_nothing():
    # Regression (external review, Dec 19): the pointer promotes 1.3.0,
    # jumping over HELD 1.2.0 (published, never promoted). Only the
    # exact promoted release is offerable; while it is absent, nothing
    # is offered — an at-or-below cap offered the held 1.2.0.
    releases = [_rel("installer-v1.2.0", "2026-03-01T00:00:00Z"),
                _rel("installer-v1.1.0", "2026-02-01T00:00:00Z")]
    opener = _opener_with_channel(releases, {"installer": "installer-v1.3.0"})
    assert engine.check_for_update("installer-v1.0.0", opener=opener) is None


def test_update_check_channel_unavailable_falls_back_uncapped():
    releases = [_rel("installer-v1.2.0", "2026-03-01T00:00:00Z"),
                _rel("installer-v1.1.0", "2026-02-01T00:00:00Z")]
    opener = _opener_with_channel(releases, None)
    got = engine.check_for_update("installer-v1.0.0", opener=opener)
    assert got == {"version": "installer-v1.2.0",
                   "url": "https://example.invalid/installer-v1.2.0"}
