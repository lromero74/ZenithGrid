import importlib.util
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "deployment" / "rollback-stream-execution.sh"
CLI = ROOT / "scripts" / "rollback_stream_execution.py"


def _load_cli_module():
    spec = importlib.util.spec_from_file_location("rollback_stream_execution", CLI)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_stream_execution_rollback_is_fail_closed_and_exact_route_aware():
    source = SCRIPT.read_text()

    main_stop_marker = source.index('echo "Stopping $trading_unit before exact-route handback..."')
    stop_index = source.index('service_stop "$trading_unit"', main_stop_marker)
    handback_index = source.index("rollback_stream_execution.py --execute")
    environment_index = source.index('mv "$tmp_env" "$ENV_FILE"')
    start_index = source.index('service_start "$trading_unit"')

    assert stop_index < handback_index < environment_index < start_index
    assert "combined/trader services must already be stopped" not in source
    assert "Rollback failed closed" in source
    assert "remains stopped" in source
    assert "zenithgrid.service" in source
    assert "zenithgrid-trader.service" in source
    assert "STREAM_EXECUTION_ENABLED\"] = \"false\"" in source
    assert "STREAM_CANARY_ROUTES\"] = \"\"" in source
    assert "STREAM_MARKET_DATA_ENABLED\"] = \"false\"" in source
    assert "redis-cli DEL" not in source


def test_stream_execution_rollback_preserves_environment_before_mutation():
    source = SCRIPT.read_text()

    backup_index = source.index('cp --archive "$ENV_FILE" "$backup_file"')
    stop_index = source.index('service_stop "$trading_unit"', backup_index)

    assert backup_index < stop_index
    assert "git describe --tags --exact-match --match 'v[0-9]*.[0-9]*.[0-9]*' --exclude '*-*'" in source
    assert 'tracked_checkout_changes' in source
    assert '?? frontend/.previous-frontend-release' in source
    assert '?? frontend/dist' in source
    assert '?? frontend/releases/' in source
    assert 'fedora.local' in source


def test_checkout_check_allows_only_canonical_frontend_artifacts():
    command = f'''
source "{SCRIPT}"
git() {{
    printf '%s\n' \
        '?? frontend/.previous-frontend-release' \
        '?? frontend/dist' \
        '?? frontend/releases/' \
        '?? unexpected.txt' \
        ' M tracked.txt' \
        'M  staged.txt'
}}
tracked_checkout_changes
'''

    result = subprocess.run(("bash", "-c", command), capture_output=True, text=True, check=False)

    assert result.returncode == 0
    assert result.stdout.splitlines() == ["?? unexpected.txt", " M tracked.txt", "M  staged.txt"]


def test_checkout_check_propagates_git_status_failure():
    command = f'''
source "{SCRIPT}"
git() {{ return 3; }}
tracked_checkout_changes
'''

    result = subprocess.run(("bash", "-c", command), capture_output=True, text=True, check=False)

    assert result.returncode == 3
    assert 'if ! checkout_changes="$(tracked_checkout_changes)"' in SCRIPT.read_text()


@pytest.mark.parametrize(
    ("enabled_unit", "expected"),
    (
        ("zenithgrid.service", "zenithgrid.service|http://127.0.0.1:8100/api/health"),
        ("zenithgrid-trader.service", "zenithgrid-trader.service|http://127.0.0.1:8101/api/health"),
        ("user:zenithgrid-trader.service", "user:zenithgrid-trader.service|http://127.0.0.1:8101/api/health"),
    ),
)
def test_stopped_enabled_trading_unit_can_resume_rollback(enabled_unit, expected):
    command = f'''
source "{SCRIPT}"
service_is_active() {{ return 3; }}
service_is_enabled() {{
    if [[ "$1" == "{enabled_unit}" ]]; then
        return 0
    fi
    return 3
}}
select_trading_topology
'''

    result = subprocess.run(("bash", "-c", command), capture_output=True, text=True, check=False)

    assert result.returncode == 0
    assert result.stdout.strip() == expected


def test_rollback_rejects_ambiguous_enabled_topology():
    command = f'''
source "{SCRIPT}"
systemctl() {{
    [[ "$1" == "is-enabled" ]]
}}
select_trading_topology
'''

    result = subprocess.run(("bash", "-c", command), capture_output=True, text=True, check=False)

    assert result.returncode != 0
    assert "refusing ambiguous operation" in result.stderr


def test_every_post_start_failure_stops_the_trading_unit_again():
    source = SCRIPT.read_text()

    assert 'service_stop "$trading_unit" || true' in source
    assert source.count('stop_failed_restart "$trading_unit"') == 4
    assert "Trading service failed to start" in source
    assert "Trading service health verification failed" in source
    assert "Post-restart ownership inspection failed" in source
    assert "Durable stream ownership remains after rollback" in source


def test_fedora_user_trader_topology_is_selected_without_system_unit_assumptions():
    command = f'''
source "{SCRIPT}"
service_is_active() {{ [[ "$1" == "user:zenithgrid-trader.service" ]]; }}
service_is_enabled() {{ return 3; }}
select_trading_topology
'''

    result = subprocess.run(("bash", "-c", command), capture_output=True, text=True, check=False)

    assert result.returncode == 0
    assert result.stdout.strip() == "user:zenithgrid-trader.service|http://127.0.0.1:8101/api/health"


def test_rollback_cli_refuses_an_active_combined_or_trader_service(monkeypatch):
    module = _load_cli_module()
    monkeypatch.setattr(module.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=0))

    with pytest.raises(RuntimeError, match="must be stopped"):
        module.require_trading_services_stopped()


def test_rollback_cli_accepts_only_when_all_trading_services_are_inactive(monkeypatch):
    module = _load_cli_module()
    results = iter(SimpleNamespace(returncode=3) for _ in module.TRADING_UNITS)
    monkeypatch.setattr(module.subprocess, "run", lambda *args, **kwargs: next(results))

    module.require_trading_services_stopped()


def test_rollback_cli_fails_closed_without_systemctl(monkeypatch):
    module = _load_cli_module()

    def missing_systemctl(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(module.subprocess, "run", missing_systemctl)

    with pytest.raises(RuntimeError, match="systemctl is required"):
        module.require_trading_services_stopped()


def test_rollback_cli_checks_but_never_deletes_the_trading_leader():
    source = CLI.read_text()

    assert 'TRADING_LEADER_KEY = "zenith:trading-leader"' in source
    assert "client.exists(TRADING_LEADER_KEY)" in source
    assert "client.delete(TRADING_LEADER_KEY)" not in source
