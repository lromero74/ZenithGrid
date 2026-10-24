"""Guards for the reversible web/trader systemd deployment."""

import os
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
DEPLOYMENT = ROOT / "deployment"


def test_split_units_assign_distinct_roles_and_ports():
    web = (DEPLOYMENT / "zenithgrid-web.service").read_text()
    trader = (DEPLOYMENT / "zenithgrid-trader.service").read_text()

    assert "Environment=PROCESS_ROLE=web" in web
    assert "--port 8100" in web
    assert "Environment=PROCESS_ROLE=trader" in trader
    assert "--port 8101" in trader


def test_cutover_is_self_verifying_and_rolls_back_to_combined():
    script = (DEPLOYMENT / "enable-split-processes.sh").read_text()

    assert "rollback_to_combined" in script
    assert '"--rollback"' in script
    assert 'process_role\\\":\\\"${role}' in script
    assert "disable --now zenithgrid.service" in script


def test_ship_script_restarts_both_services_after_cutover():
    script = (DEPLOYMENT / "ship-lightsail.sh").read_text()

    assert "zenithgrid-web.service" in script
    assert "zenithgrid-trader.service" in script
    assert "process_role" in script


def test_ship_script_migrates_between_stop_and_start_for_backend_mode():
    """Prior to v3.18.17 this script never ran migrations at all — it only
    pulled code and restarted the service. Migrations must run against a
    stopped backend (never a running one, per CLAUDE.md), so the stop must
    come first and the start must come last."""
    script = (DEPLOYMENT / "ship-lightsail.sh").read_text()

    assert "update.py --migrate-only" in script

    backend_block = script.split('if [ "$MODE" = "--backend" ]; then', 1)[1]
    stop_index = backend_block.index("systemctl stop")
    migrate_index = backend_block.index("update.py --migrate-only")
    start_index = backend_block.index("systemctl start")
    assert stop_index < migrate_index < start_index


def test_ship_script_supports_app_only_without_migrating():
    script = (DEPLOYMENT / "ship-lightsail.sh").read_text()

    assert "--app-only" in script
    app_only_block = script.split(
        'echo "Restarting web and trader services without database migrations..."', 1
    )[1]
    app_only_block = app_only_block.split('\nelif [ "$MODE" = "--web-only" ]; then', 1)[0]
    assert "restart zenithgrid-web.service zenithgrid-trader.service" in app_only_block
    assert "systemctl stop" not in app_only_block
    assert "update.py --migrate-only" not in app_only_block


def test_ship_script_supports_web_only_without_restarting_trader():
    script = (DEPLOYMENT / "ship-lightsail.sh").read_text()

    assert "--web-only" in script
    web_only_block = script.split('elif [ "$MODE" = "--web-only" ]; then', 1)[1]
    web_only_block = web_only_block.split('\nfi\n\necho "Verifying production..."', 1)[0]
    assert "restart zenithgrid-web.service" in web_only_block
    assert "zenithgrid-trader.service" not in web_only_block
    assert "systemctl stop" not in web_only_block
    assert "update.py --migrate-only" not in web_only_block


def test_ship_script_preflights_web_only_unit_before_uploading_artifacts():
    script = (DEPLOYMENT / "ship-lightsail.sh").read_text()

    preflight = script.split('if [ "$MODE" = "--web-only" ]; then', 1)[1]
    preflight = preflight.split("fi", 1)[0]
    assert "systemctl is-enabled --quiet zenithgrid-web.service" in preflight
    assert script.index("systemctl is-enabled --quiet zenithgrid-web.service") < script.index(
        'echo "Creating an off-host Git bundle'
    )


def test_ship_script_requires_explicit_ssh_target():
    # The old default (`zenithgrid-ls`) is a dead alias, and the standby must never be
    # shipped to by accident — so an unset SSH_TARGET fails fast, before any build or ssh.
    env = {k: v for k, v in os.environ.items() if k != "SSH_TARGET"}
    result = subprocess.run(
        ["bash", str(DEPLOYMENT / "ship-lightsail.sh"), "v9.9.9"],
        env=env, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode != 0
    assert "SSH_TARGET" in result.stderr
    assert "zenithgrid-ls" not in (DEPLOYMENT / "ship-lightsail.sh").read_text()


def test_lightsail_ship_script_transfers_release_git_bundle_off_host():
    script = (DEPLOYMENT / "ship-lightsail.sh").read_text()

    assert "git bundle create" in script
    assert "release.bundle" in script
    assert " fetch /tmp/zenithgrid-$VERSION.bundle " in script
    assert " fetch origin " not in script
