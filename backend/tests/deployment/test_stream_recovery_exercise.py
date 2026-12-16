from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
WRAPPER = ROOT / "deployment" / "exercise-stream-recovery.sh"
CLI = ROOT / "scripts" / "exercise_stream_recovery.py"
SHARED_RUNTIME = ROOT / "deployment" / "rollback-stream-execution.sh"


def test_recovery_exercise_wrapper_has_production_and_confirmation_fences():
    source = WRAPPER.read_text()
    cli_source = CLI.read_text()
    shared_runtime_source = SHARED_RUNTIME.read_text()

    assert 'source "$ROOT_DIR/deployment/rollback-stream-execution.sh"' in source
    assert "distrobox enter zenith-box" in shared_runtime_source
    assert 'local_unit="user:zenithgrid-local.service"' in shared_runtime_source
    assert "git describe --tags --exact-match --match 'v[0-9]*.[0-9]*.[0-9]*' --exclude '*-*'" in source
    assert "tracked_checkout_changes" in source
    assert "select_trading_topology" in source
    assert "--yes" in source
    assert "exercise_stream_recovery.py" in source
    assert "sudo -n venv/bin/python3" in source
    assert "write_recovery_exercise_authority" in cli_source
    assert source.index('ensure_stream_tool_runtime "$@"') < source.index("local shard=")


def test_recovery_exercise_wrapper_cannot_mutate_execution_or_service_ownership():
    source = WRAPPER.read_text()

    assert "systemctl stop" not in source
    assert "systemctl restart" not in source
    assert "STREAM_EXECUTION_ENABLED" not in source
    assert "STREAM_CANARY_ROUTES" not in source
    assert "zenith:trading-leader" not in source
    assert "redis-cli del" not in source.lower()


def test_recovery_exercise_cli_requires_explicit_confirmation_and_one_shard():
    source = CLI.read_text()

    assert 'parser.add_argument("--shard"' in source
    assert 'parser.add_argument("--yes"' in source
    assert "execute_recovery_exercise" in source
