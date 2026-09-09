from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "deployment" / "enable-stream-execution.sh"
CLI = ROOT / "scripts" / "preflight_stream_paper_canary.py"


def test_execution_wrapper_accepts_multiple_routes_and_operator_waivers():
    source = SCRIPT.read_text()

    assert "source \"$ROOT_DIR/deployment/rollback-stream-execution.sh\"" in source
    assert "--accept-incomplete-quantitative-evidence" in source
    assert "--allow-real" in source
    assert "--allow-open-positions" in source
    assert "--allow-inactive" in source
    assert 'desired["STREAM_EXECUTION_ENABLED"] = "true"' in source
    assert 'desired["STREAM_CANARY_ROUTES"] = routes' in source
    assert "verify_stream_paper_canary.py" in source
    assert "rollback-stream-execution.sh\" --yes" in source


def test_preflight_cli_exposes_execution_waiver_flags():
    source = CLI.read_text()

    assert 'parser.add_argument("--accept-incomplete-quantitative-evidence", action="store_true")' in source
    assert 'parser.add_argument("--allow-real", action="store_true")' in source
    assert 'parser.add_argument("--allow-open-positions", action="store_true")' in source
    assert 'parser.add_argument("--allow-inactive", action="store_true")' in source


def test_execution_wrapper_help_parses():
    result = subprocess.run(
        ("bash", str(SCRIPT)),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "Usage:" in result.stderr


def test_execution_wrapper_preserves_valid_arguments_when_entering_runtime():
    arguments = ["--route", "1:2:3", "--route", "4:5:6", "--resource-budget-reviewed", "--yes"]
    result = subprocess.run(
        ("bash", "-c",
         'source "$1"; ensure_stream_tool_runtime() { printf "%s\\n" "$@"; exit 77; }; main "${@:2}"',
         "test", str(SCRIPT), *arguments),
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 77
    assert result.stdout.splitlines() == arguments
