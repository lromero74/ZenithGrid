"""Contract tests for fedora's per-service units (docs/MODULAR_SERVICES.md,
stage A). Each unit must own its processes inside zenith-box: distrobox
`systemctl stop` kills only the wrapper, so every unit stops its own process
explicitly (the orphan problem that masked the 2026-08 split units)."""

import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
FEDORA = ROOT / "deployment" / "fedora"
PG_DATA = "/home/louis/zenithgrid-postgres-data"
UNITS = {
    "postgres": "zenithgrid-postgres.service",
    "valkey": "zenithgrid-redis.service",
    "web": "zenithgrid-web.service",
    "trader": "zenithgrid-trader.service",
}


def unit(name: str) -> str:
    return (FEDORA / UNITS[name]).read_text()


def directive(text: str, key: str) -> list[str]:
    return [line.split("=", 1)[1] for line in text.splitlines() if line.startswith(key + "=")]


class TestEveryUnit:
    @pytest.mark.parametrize("name", sorted(UNITS))
    def test_conflicts_with_the_combined_stack(self, name):
        assert "zenithgrid-local.service" in " ".join(directive(unit(name), "Conflicts"))

    @pytest.mark.parametrize("name", sorted(UNITS))
    def test_runs_in_zenith_box_and_stops_its_own_process(self, name):
        text = unit(name)
        assert all("distrobox enter --name zenith-box" in e for e in directive(text, "ExecStart"))
        assert directive(text, "ExecStop"), f"{name} must stop its process inside the box"
        assert "KillMode=mixed" in text

    @pytest.mark.parametrize("name", sorted(UNITS))
    def test_is_part_of_the_stack_target(self, name):
        """WantedBy starts it with the stack; PartOf makes `systemctl --user
        restart|stop zenithgrid.target` act on every unit (ordered by After=)."""
        text = unit(name)
        assert "zenithgrid.target" in " ".join(directive(text, "WantedBy"))
        assert "zenithgrid.target" in " ".join(directive(text, "PartOf"))

    def test_matches_the_service_graph(self):
        graph = tomllib.loads((ROOT / "deployment" / "services.toml").read_text())
        for name, filename in UNITS.items():
            assert graph["service"][name]["unit"] == filename
            text = unit(name)
            for dep in graph["service"][name]["after"]:
                assert UNITS[dep] in " ".join(directive(text, "After")), f"{name} must start after {dep}"
                # A dependency restart (even by hand) propagates, as the graph plans it.
                assert UNITS[dep] in " ".join(directive(text, "PartOf")), f"{name} must be PartOf {dep}"


class TestPostgres:
    def test_clears_an_orphaned_postmaster_then_runs_in_the_foreground(self):
        script = (FEDORA / "run-postgres.sh").read_text()
        start = script.index(f"exec /usr/pgsql-16/bin/postgres -D {PG_DATA}")
        assert script.index(f"pg_ctl -D {PG_DATA} status") < start

    def test_stops_cleanly(self):
        stop = " ".join(directive(unit("postgres"), "ExecStop"))
        assert f"pg_ctl -D {PG_DATA} stop -m fast" in stop


class TestValkey:
    def test_saves_and_shuts_down_on_stop(self):
        stop = " ".join(directive(unit("valkey"), "ExecStop"))
        assert "valkey-cli -h 127.0.0.1 -p 6379 shutdown save" in stop

    def test_kills_a_surviving_server_after_stop(self):
        post = " ".join(directive(unit("valkey"), "ExecStopPost"))
        assert "pkill -KILL -f '[v]alkey-server /home/louis/zenithgrid-redis-data/valkey.conf'" in post


class TestUvicornRoles:
    @pytest.mark.parametrize("name,port,role", [("web", 8100, "web"), ("trader", 8101, "trader")])
    def test_run_script_starts_exactly_its_role(self, name, port, role):
        script = (FEDORA / f"run-{name}.sh").read_text()
        assert f"export PROCESS_ROLE={role}" in script
        assert f"exec venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port {port}" in script
        assert "source .env.banmonitor" in script

    @pytest.mark.parametrize("name,port,grace", [("web", 8100, 20), ("trader", 8101, 60)])
    def test_stop_waits_for_a_graceful_exit_of_only_its_own_listener(self, name, port, grace):
        """TERM, then wait for the process to exit (the trader releases its
        lease and finishes in-flight work); KILL is only the ExecStopPost
        backstop. A fixed short sleep would KILL a trader mid-shutdown."""
        text = unit(name)
        assert f"stop-uvicorn.sh {port} {grace}" in " ".join(directive(text, "ExecStop"))
        pattern = f"'[u]vicorn app.main:app --host 127.0.0.1 --port {port}'"
        assert f"pkill -KILL -f {pattern}" in " ".join(directive(text, "ExecStopPost"))
        other = 8101 if port == 8100 else 8100
        assert f"--port {other}" not in text
        assert f" {other} " not in " ".join(directive(text, "ExecStop"))
        stop_timeout = int(next(line for line in text.splitlines() if line.startswith("TimeoutStopSec=")).split("=")[1])
        assert stop_timeout > grace, "systemd must not kill the stop helper before its grace period ends"

    def test_stop_helper_terms_then_waits_for_exit(self):
        script = (FEDORA / "stop-uvicorn.sh").read_text()
        assert "pkill -TERM -f" in script
        assert script.index("pkill -TERM -f") < script.index("pgrep -f")
        assert "--port $port" in script

    def test_trader_restarts_after_a_lease_conflict_without_hammering(self):
        text = unit("trader")
        assert "Restart=always" in text
        assert "RestartSec=10" in text


def test_target_groups_the_whole_stack():
    target = (FEDORA / "zenithgrid.target").read_text()
    assert "Conflicts=zenithgrid-local.service" in target
    for filename in UNITS.values():
        assert filename in target


def test_update_wrapper_follows_the_active_stack_unit():
    wrapper = (ROOT / "deployment" / "zenith-update-wrapper.sh").read_text()
    assert "stack-unit.sh" in wrapper
    assert 'systemctl --user stop "$stack"' in wrapper
    assert 'systemctl --user restart "$stack"' in wrapper
    commands = [line for line in wrapper.splitlines() if "systemctl" in line and not line.lstrip().startswith("#")]
    assert not any("zenithgrid-local.service" in line for line in commands), "no hardcoded stack unit"


def test_stack_unit_helper_prefers_the_split_target():
    helper = (FEDORA / "stack-unit.sh").read_text()
    assert "is-enabled --quiet zenithgrid.target" in helper
    assert helper.index("echo zenithgrid.target") < helper.index("echo zenithgrid-local.service")
