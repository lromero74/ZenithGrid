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
