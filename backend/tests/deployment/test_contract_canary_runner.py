"""Third-party contract canary runner (scripts/contract_canaries.py).

Louis, 2026-10-12: "unit-tests should confirm availability of 3rd party
services and flag when it seems the contract has changed".

These tests are OFFLINE and network-free: they drive the runner's pure logic
(JUnit parsing, verdicts, exit codes, env gating) plus one subprocess run of
the real canary suite with the live switch OFF, which must skip everything
rather than reach the network.

The classification vocabulary is the thing that must not drift: the canary
suite raises ThirdPartyUnavailable / ThirdPartyContractChanged, and the runner
turns those into UNAVAILABLE / CONTRACT-CHANGED. The last test here enumerates
the canary module's exception classes and asserts each has a mapping, so a new
exception type cannot silently become UNKNOWN forever.
"""

import importlib.util
import inspect
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
RUNNER_PATH = REPO_ROOT / "scripts" / "contract_canaries.py"
CANARY_PATH = REPO_ROOT / "backend" / "tests" / "contract" / "test_third_party_contract.py"
BACKEND_DIR = REPO_ROOT / "backend"


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve their module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def runner():
    return _load(RUNNER_PATH, "_contract_canaries")


@pytest.fixture(scope="module")
def canary():
    return _load(CANARY_PATH, "_third_party_contract")


# ---------------------------------------------------------------------------
# Live switch: fail-closed, never a silent pass
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", "on"])
def test_live_enabled_accepts_truthy(runner, value):
    assert runner.live_enabled({"CONTRACT_LIVE": value}) is True


@pytest.mark.parametrize("value", ["", "0", "false", "no", "off", "  "])
def test_live_enabled_rejects_falsy(runner, value):
    assert runner.live_enabled({"CONTRACT_LIVE": value}) is False


def test_live_enabled_defaults_to_off(runner):
    assert runner.live_enabled({}) is False


def test_main_refuses_when_not_enabled(runner, monkeypatch, capsys):
    """Pre-deploy must never report success because the switch was unset."""
    called = []

    def _no_pytest(*args, **kwargs):  # pragma: no cover - must not be reached
        called.append(args)
        raise AssertionError("pytest must not run while the live switch is off")

    monkeypatch.setattr(runner, "_run_pytest", _no_pytest)
    monkeypatch.delenv("CONTRACT_LIVE", raising=False)

    code = runner.main([])

    assert code == runner.EXIT_REFUSED
    assert called == [], "the runner invoked pytest with the live switch off"
    out = capsys.readouterr()
    assert "CONTRACT_LIVE" in (out.out + out.err)


# ---------------------------------------------------------------------------
# JUnit parsing + classification
# ---------------------------------------------------------------------------

JUNIT_MIXED = """<?xml version="1.0" encoding="utf-8"?>
<testsuites>
  <testsuite name="pytest" errors="1" failures="1" skipped="1" tests="3" time="4.2">
    <testcase classname="tests.contract.test_third_party_contract"
              name="test_coinbase_products[coinbase]" time="1.1">
      <failure message="ThirdPartyContractChanged: products[0] lost the product_id key">
AssertionError: ThirdPartyContractChanged: products[0] lost the product_id key</failure>
    </testcase>
    <testcase classname="tests.contract.test_third_party_contract"
              name="test_news_rss[npr]" time="2.0">
      <error message="ThirdPartyUnavailable: NPR feed timed out after 10s">
requests.exceptions.ConnectTimeout: ThirdPartyUnavailable: NPR feed timed out after 10s</error>
    </testcase>
    <testcase classname="tests.contract.test_third_party_contract"
              name="test_ses[send-quota]" time="0.0">
      <skipped message="no AWS credentials in this environment" />
    </testcase>
  </testsuite>
</testsuites>
"""

JUNIT_OK = """<?xml version="1.0" encoding="utf-8"?>
<testsuites>
  <testsuite name="pytest" errors="0" failures="0" skipped="1" tests="2" time="1.0">
    <testcase classname="tests.contract.test_third_party_contract"
              name="test_coinbase_products[coinbase]" time="0.9" />
    <testcase classname="tests.contract.test_third_party_contract"
              name="test_ses[send-quota]" time="0.0">
      <skipped message="no AWS credentials in this environment" />
    </testcase>
  </testsuite>
</testsuites>
"""


def test_parse_junit_reads_every_case(runner):
    cases = runner.parse_junit(JUNIT_MIXED)

    assert [c.test_id for c in cases] == [
        "test_coinbase_products[coinbase]",
        "test_news_rss[npr]",
        "test_ses[send-quota]",
    ]
    assert [c.outcome for c in cases] == ["failed", "error", "skipped"]


def test_parse_junit_classifies_contract_change(runner):
    cases = runner.parse_junit(JUNIT_MIXED)

    assert cases[0].verdict == runner.CONTRACT_CHANGED
    assert "product_id" in cases[0].detail


def test_parse_junit_classifies_unavailability(runner):
    cases = runner.parse_junit(JUNIT_MIXED)

    assert cases[1].verdict == runner.UNAVAILABLE


def test_parse_junit_leaves_skips_unclassified(runner):
    cases = runner.parse_junit(JUNIT_MIXED)

    assert cases[2].verdict is None


def test_unclassified_failure_is_never_a_pass(runner):
    """A failure we cannot label is still a failure — reported, not swallowed."""
    xml = """<?xml version="1.0" encoding="utf-8"?>
    <testsuites><testsuite name="pytest" errors="0" failures="1" skipped="0" tests="1">
      <testcase classname="tests.contract.test_third_party_contract"
                name="test_mystery[x]" time="0.1">
        <failure message="RuntimeError: something entirely new">RuntimeError: boom</failure>
      </testcase>
    </testsuite></testsuites>
    """
    cases = runner.parse_junit(xml)

    assert cases[0].verdict == runner.UNKNOWN
    summary = runner.summarize(cases)
    assert summary.failed == 1
    assert summary.exit_code != 0


def test_summarize_ok_when_everything_passed_or_skipped(runner):
    summary = runner.summarize(runner.parse_junit(JUNIT_OK))

    assert summary.verdict == runner.VERDICT_OK
    assert summary.exit_code == 0
    assert summary.passed == 1
    assert summary.skipped == 1


def test_summarize_reports_contract_change_as_the_headline(runner):
    summary = runner.summarize(runner.parse_junit(JUNIT_MIXED))

    assert summary.contract_changed == 1
    assert summary.unavailable == 1
    assert summary.verdict == runner.VERDICT_MIXED
    assert summary.exit_code == 1


def test_summarize_unavailable_alone_is_labelled_unavailable(runner):
    xml = """<?xml version="1.0" encoding="utf-8"?>
    <testsuites><testsuite name="pytest" errors="1" failures="0" skipped="0" tests="1">
      <testcase classname="tests.contract.test_third_party_contract"
                name="test_news_rss[npr]" time="2.0">
        <error message="ThirdPartyUnavailable: timed out">boom</error>
      </testcase>
    </testsuite></testsuites>
    """
    summary = runner.summarize(runner.parse_junit(xml))

    assert summary.verdict == runner.VERDICT_UNAVAILABLE
    assert summary.exit_code == 1


def test_render_names_the_service_and_the_verdict(runner):
    summary = runner.summarize(runner.parse_junit(JUNIT_MIXED))
    text = runner.render(summary, host="fedora.local")

    assert "CONTRACT-CHANGED" in text
    assert "test_coinbase_products[coinbase]" in text
    assert "fedora.local" in text


# ---------------------------------------------------------------------------
# Drift guard: every canary exception class must be classifiable
# ---------------------------------------------------------------------------

def test_every_canary_exception_class_has_a_runner_mapping(runner, canary):
    names = [
        name for name, obj in vars(canary).items()
        if isinstance(obj, type) and issubclass(obj, Exception) and not name.startswith("_")
    ]

    assert runner.ThirdPartyUnavailable.__name__ in names
    assert runner.ThirdPartyContractChanged.__name__ in names
    for name in names:
        assert name in runner.EXCEPTION_VERDICTS, (
            f"{name} is raised by the canary suite but the runner has no verdict "
            f"mapping for it, so it would report {runner.UNKNOWN}"
        )


def test_canary_and_runner_definition_sites_agree(runner, canary):
    """The exception classes live in ONE place: the canary suite.

    The runner loads that module for its exception types rather than defining
    its own, so both resolve to the same source file — a rename or a second
    copy would break this.
    """
    for name in ("ThirdPartyUnavailable", "ThirdPartyContractChanged"):
        from_runner = getattr(runner, name)
        from_canary = getattr(canary, name)
        assert from_runner.__name__ == from_canary.__name__
        assert inspect.getsourcefile(from_runner) == str(CANARY_PATH)
        assert inspect.getsourcefile(from_canary) == str(CANARY_PATH)


# ---------------------------------------------------------------------------
# Network-free guarantee for the offline suite
# ---------------------------------------------------------------------------

def test_canary_suite_skips_everything_without_the_live_switch(canary):
    """With CONTRACT_LIVE unset no canary may run — or reach the network.

    Skipped tests cannot open a socket, so "every registered canary skipped"
    is the observable proof that the offline suite stays offline.
    """
    env = {k: v for k, v in os.environ.items() if k != "CONTRACT_LIVE"}
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/contract/test_third_party_contract.py",
         "-p", "no:cacheprovider", "-q", "--no-header"],
        cwd=BACKEND_DIR, env=env, capture_output=True, text=True, timeout=180,
    )
    out = proc.stdout + proc.stderr

    assert proc.returncode == 0, out
    passed = re.search(r"(\d+) passed", out)
    skipped = re.search(r"(\d+) skipped", out)
    assert skipped, f"unexpected pytest summary:\n{out}"
    assert passed is None, f"a canary ran with the live switch off:\n{out}"
    assert int(skipped.group(1)) == len(canary.CANARY_REGISTRY), (
        f"expected every registered canary ({len(canary.CANARY_REGISTRY)}) to skip:\n{out}"
    )
