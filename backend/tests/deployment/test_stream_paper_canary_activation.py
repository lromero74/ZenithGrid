from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "deployment" / "enable-stream-paper-canary.sh"
CLI = ROOT / "scripts" / "preflight_stream_paper_canary.py"
VERIFIER = ROOT / "scripts" / "verify_stream_paper_canary.py"


def test_activation_wrapper_is_fail_closed_and_reuses_rollback_topology():
    source = SCRIPT.read_text()

    assert "source \"$ROOT_DIR/deployment/rollback-stream-execution.sh\"" in source
    assert source.index('ensure_stream_tool_runtime "$@"') < source.index("local route=")
    assert "tracked_checkout_changes" in source
    assert 'if ! checkout_changes="$(tracked_checkout_changes)"' in source
    assert "--resource-budget-reviewed" in source
    assert "preflight_stream_paper_canary.py" in source
    assert source.count("preflight_stream_paper_canary.py") == 2
    assert source.index("preflight_stream_paper_canary.py") < source.index("service_stop \"$trading_unit\"")
    assert source.rindex("preflight_stream_paper_canary.py") > source.index("service_stop \"$trading_unit\"")
    assert source.rindex("preflight_stream_paper_canary.py") < source.index("STREAM_EXECUTION_ENABLED")
    assert "Paper canary changed between live and stopped preflight" in source
    assert source.index("service_stop \"$trading_unit\"") < source.index("STREAM_EXECUTION_ENABLED")
    assert 'desired["STREAM_MARKET_DATA_ENABLED"] = "true"' in source
    assert 'desired["STREAM_SHADOW_MODE"] = "false"' in source
    assert 'desired["STREAM_SHADOW_EVALUATION_ENABLED"] = "false"' in source
    assert 'desired["STREAM_EXECUTION_ENABLED"] = "true"' in source
    assert 'desired["STREAM_CANARY_ROUTES"] = route' in source
    assert 'desired["STREAM_CANARY_BOT_IDS"] = ""' in source
    assert "rollback-stream-execution.sh\" --yes" in source
    assert "stream-owned route activation failed" in source
    assert "renewal_running" in source


def test_activation_wrapper_quiesces_split_web_during_flat_route_handoff():
    source = SCRIPT.read_text()

    assert (
        'if [[ "$trading_unit" == "user:zenithgrid-trader.service" || '
        '"$trading_unit" == "zenithgrid-trader.service" ]]'
    ) in source
    assert 'web_unit="user:zenithgrid-web.service"' in source
    assert 'service_is_active "$web_unit"' in source
    assert 'service_stop "$web_unit"' in source
    assert source.index('service_stop "$web_unit"') < source.rindex("preflight_stream_paper_canary.py")
    assert source.rindex('service_start "$web_unit"') > source.index("verify_stream_paper_canary.py")
    assert 'curl --fail --silent --show-error "$web_health_url"' in source
    assert source.index('service_stop "$web_unit"') < source.index("rollback-stream-execution.sh\" --yes")


def test_preflight_cli_is_exact_route_and_resource_review_explicit():
    source = CLI.read_text()

    assert 'parser.add_argument("--route", required=True)' in source
    assert 'parser.add_argument("--resource-budget-reviewed", action="store_true")' in source
    assert "validate_paper_canary_route" in source
    assert "validate_paper_canary_admission" in source
    assert "load_stream_ownership_records" in source
    assert "assess_acceptance" in source
    assert "StreamRequirementLoader" in source
    assert "validate_paper_canary_subscription" in source
    assert "subscription_fingerprint" in source


def test_activation_verifier_requires_exact_leases_and_health():
    source = VERIFIER.read_text()

    assert 'parser.add_argument("--route", required=True)' in source
    assert 'parser.add_argument("--expected-products", required=True, type=int)' in source
    assert 'parser.add_argument("--expected-fingerprint", required=True)' in source
    assert "validate_paper_canary_activation" in source
    assert "validate_paper_canary_route" in source
    assert "validate_paper_canary_subscription" in source
    assert "subscription_fingerprint" in source
    assert "load_stream_ownership_records" in source
    assert "StreamOwnershipLease.lease_key" in source


def test_paper_canary_operator_clis_import_and_parse_help():
    for cli in (CLI, VERIFIER):
        result = subprocess.run(
            (sys.executable, str(cli), "--help"),
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
