"""Stack watchdog tests (postgres + redis liveness).

Gap (prod incident 2026-10-15): zenithgrid-postgres and zenithgrid-redis were
cleanly STOPPED and stayed down 12h; Restart=on-failure never fired and the
trader watchdog never checks data services. The stack watchdog STARTs (never
stops/restarts) whatever is inactive.

These tests are hermetic: they drive the pure decide() function plus live
probes against obviously-closed ports (must report down, never raise).
"""

import importlib.util
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_PATH = REPO_ROOT / "deployment" / "fedora" / "zenithgrid-stack-watchdog.py"

PG_UNIT = "zenithgrid-postgres.service"
REDIS_UNIT = "zenithgrid-redis.service"


def _load():
    spec = importlib.util.spec_from_file_location("stack_watchdog", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def watchdog():
    return _load()


class TestDecide:
    def test_both_healthy_orders_nothing(self, watchdog):
        assert watchdog.decide(True, True, True, True) == []

    def test_postgres_down_orders_postgres(self, watchdog):
        assert watchdog.decide(False, False, True, True) == [PG_UNIT]

    def test_redis_down_orders_redis(self, watchdog):
        assert watchdog.decide(True, True, False, False) == [REDIS_UNIT]

    def test_both_down_orders_postgres_before_redis(self, watchdog):
        assert watchdog.decide(False, False, False, False) == [PG_UNIT, REDIS_UNIT]

    def test_unit_active_but_probe_failing_orders_start(self, watchdog):
        assert watchdog.decide(True, False, True, True) == [PG_UNIT]
        assert watchdog.decide(True, True, True, False) == [REDIS_UNIT]

    def test_never_orders_stop_or_restart(self, watchdog):
        for pg_a, pg_ok, r_a, r_ok in [
            (True, True, True, True),
            (False, False, True, True),
            (True, True, False, False),
            (False, False, False, False),
        ]:
            for token in watchdog.decide(pg_a, pg_ok, r_a, r_ok):
                assert token in (PG_UNIT, REDIS_UNIT)


class TestLimits:
    def test_daily_cap_suppresses_starts(self, watchdog):
        state = {"starts": [time.time()] * watchdog.MAX_STARTS_PER_DAY, "last_start": 0}
        assert watchdog.filter_by_limits([PG_UNIT], time.time(), state) == []

    def test_cooldown_suppresses_starts(self, watchdog):
        now = time.time()
        state = {"starts": [], "last_start": now - 10}
        assert watchdog.filter_by_limits([PG_UNIT], now, state) == []

    def test_fresh_state_allows_starts(self, watchdog):
        state = {"starts": [], "last_start": 0}
        assert watchdog.filter_by_limits([PG_UNIT, REDIS_UNIT], time.time(), state) == [PG_UNIT, REDIS_UNIT]


class TestProbeCommands:
    PREFIX = ["distrobox", "enter", "zenith-box", "--"]

    def test_pg_cmd_uses_distrobox_prefix(self, watchdog):
        cmd = watchdog.build_pg_cmd()
        assert cmd[:4] == self.PREFIX

    def test_pg_cmd_carries_binary_and_flags(self, watchdog):
        cmd = watchdog.build_pg_cmd()
        assert "/usr/pgsql-16/bin/psql" in cmd
        for flag in ["-h", "/tmp", "-p", "5433", "-U", "louis",
                     "-d", "zenithgrid", "-Atc", "SELECT 1"]:
            assert flag in cmd

    def test_pg_cmd_propagates_host_port(self, watchdog):
        cmd = watchdog.build_pg_cmd(host="/sock", port=54399)
        assert "-h" in cmd and "/sock" in cmd and "54399" in cmd
        assert cmd[:4] == self.PREFIX

    def test_redis_cmd_uses_distrobox_prefix(self, watchdog):
        cmd = watchdog.build_redis_cmd()
        assert cmd[:4] == self.PREFIX

    def test_redis_cmd_carries_binary_and_flags(self, watchdog):
        cmd = watchdog.build_redis_cmd()
        assert "/usr/bin/valkey-cli" in cmd
        for flag in ["-h", "127.0.0.1", "-p", "6379", "ping"]:
            assert flag in cmd

    def test_redis_cmd_propagates_port(self, watchdog):
        cmd = watchdog.build_redis_cmd(port=63979)
        assert "63979" in cmd
        assert cmd[:4] == self.PREFIX

    def test_probes_shell_out_through_distrobox(self, watchdog, monkeypatch):
        seen = []

        class Result:
            returncode = 0
            stdout = "1\n"

        def fake_run(cmd, **kwargs):
            seen.append(cmd)
            return Result()

        monkeypatch.setattr(watchdog.subprocess, "run", fake_run)
        assert watchdog.probe_postgres() is True
        assert seen[0][:4] == self.PREFIX

        class PongResult:
            returncode = 0
            stdout = "PONG\n"

        def fake_run_redis(cmd, **kwargs):
            seen.append(cmd)
            return PongResult()

        monkeypatch.setattr(watchdog.subprocess, "run", fake_run_redis)
        assert watchdog.probe_redis() is True
        assert seen[1][:4] == self.PREFIX


class TestLiveProbes:
    def test_closed_ports_report_down(self, watchdog):
        assert watchdog.probe_postgres(port=54399) is False

    def test_closed_redis_port_reports_down(self, watchdog):
        assert watchdog.probe_redis(port=63979) is False
