"""Deployment contract tests for Fedora's authoritative local stack unit."""

from pathlib import Path


UNIT = Path(__file__).resolve().parents[3] / "deployment" / "zenithgrid-local.service"


def test_local_stack_unit_stops_both_distrobox_uvicorn_roles_before_restart():
    unit = UNIT.read_text()

    for signal in ("TERM", "KILL"):
        for port in (8100, 8101):
            assert (
                f"pkill -{signal} -f '[u]vicorn app.main:app --host 127.0.0.1 --port {port}' || true"
            ) in unit

    assert "ExecStop=" in unit
    assert "ExecStopPost=" in unit
    assert unit.index("ExecStop=") < unit.index("Restart=on-failure")


SCRIPT = UNIT.parent / "run-zenithgrid-local.sh"
PG_DATA = "/home/louis/zenithgrid-postgres-data"


def test_local_stack_unit_stops_postgres_cleanly_on_stop():
    """2026-09-24/25: a restart left the stack's postmaster running inside the
    box; the next start hit `lock file "postmaster.pid" already exists` and
    crash-looped until it was stopped by hand (web + trader down)."""
    unit = UNIT.read_text()
    stop = next(line for line in unit.splitlines() if line.startswith("ExecStop="))
    assert f"pg_ctl -D {PG_DATA} stop -m fast" in stop
    # uvicorn roles go first so nothing is mid-transaction when Postgres stops.
    assert stop.index("--port 8101") < stop.index("pg_ctl")


def test_local_stack_script_clears_an_orphaned_postmaster_before_starting():
    script = SCRIPT.read_text()
    guard = script.index(f"pg_ctl -D {PG_DATA} status")
    stop = script.index(f"pg_ctl -D {PG_DATA} stop -m fast")
    start = script.index(f"/usr/pgsql-16/bin/postgres -D {PG_DATA} &")
    assert guard < stop < start
