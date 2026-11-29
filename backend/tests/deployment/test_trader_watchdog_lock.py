"""The trader watchdog must never run two instances at once (double-restart hazard)."""

import fcntl
import importlib.util
import os
from pathlib import Path
from unittest import mock

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "deployment" / "zenith-trader-watchdog.py"


@pytest.fixture
def wd(tmp_path):
    spec = importlib.util.spec_from_file_location("zenith_trader_watchdog_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.DIR = str(tmp_path)
    mod.STATE = str(tmp_path / "state.json")
    mod.LOG = str(tmp_path / "watchdog.log")
    return mod


def _quiet(wd):
    """Patch everything main() touches so a run is a harmless healthy check."""
    return mock.patch.multiple(
        wd, health=mock.DEFAULT, assess=mock.DEFAULT, profile=mock.DEFAULT, pending_orders=mock.DEFAULT,
    )


def test_main_first_instance_acquires_lock_and_proceeds(wd):
    with _quiet(wd) as m, mock.patch.object(wd.subprocess, "run") as run:
        m["assess"].return_value = (False, {})
        assert wd.main() in (0, None)
    m["health"].assert_called_once()
    run.assert_not_called()


def test_main_returns_without_work_when_lock_already_held(wd, tmp_path):
    held = os.open(str(tmp_path / "state.lock"), os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        with _quiet(wd) as m, mock.patch.object(wd.subprocess, "run") as run:
            assert wd.main() == 0
        m["health"].assert_not_called()
        run.assert_not_called()
        assert "another run in progress" in (tmp_path / "watchdog.log").read_text()
    finally:
        os.close(held)


def test_lock_released_after_run_so_next_call_acquires(wd, tmp_path):
    with _quiet(wd) as m:
        m["assess"].return_value = (False, {})
        wd.main()
        wd.main()
        assert m["health"].call_count == 2
    probe = os.open(str(tmp_path / "state.lock"), os.O_CREAT | os.O_RDWR)
    try:
        fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        os.close(probe)
