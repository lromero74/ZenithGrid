#!/usr/bin/env python3
"""Run the live third-party contract canaries and report a verdict.

Louis, 2026-10-12: "unit-tests should confirm availability of 3rd party
services and flag when it seems the contract has changed".

The canaries themselves live in ``backend/tests/contract/`` and are gated on
the ``CONTRACT_LIVE`` switch, so the offline suite stays offline. This script
is the thing that runs them for real — before a deploy and hourly on prod —
and it does three jobs the raw pytest exit code cannot:

1. **Classify** each failure as ``CONTRACT-CHANGED`` (upstream answered, but
   the shape moved under our parsers — the edge-tts v1 -> v2 case) or
   ``UNAVAILABLE`` (upstream down, throttling or unreachable). Those need
   different reactions, so they must not collapse into "tests failed".
2. **Fail closed.** With the live switch unset it refuses to run and exits
   nonzero rather than reporting a green run for a suite that never executed.
   "We did not check" must never look like "we checked and it was fine".
3. **Emit** a human/alert-readable verdict, an optional JSON report, and an
   exit code a systemd unit or shell gate can act on.

Usage:

    CONTRACT_LIVE=1 python3 scripts/contract_canaries.py --host fedora.local
    python3 scripts/contract_canaries.py --json /var/tmp/contract-canaries.json

Exit codes: 0 all green (or skipped) · 1 failures · 2 refused (switch unset)
· 3 usage error · 4 internal error.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
CANARY_MODULE = REPO_ROOT / "backend" / "tests" / "contract" / "test_third_party_contract.py"
CANARY_TARGET = "backend/tests/contract"
BACKEND_DIR = REPO_ROOT / "backend"

LIVE_ENV = "CONTRACT_LIVE"
MARKER = "contract_live"

CONTRACT_CHANGED = "CONTRACT-CHANGED"
UNAVAILABLE = "UNAVAILABLE"
UNKNOWN = "UNKNOWN"

VERDICT_OK = "OK"
VERDICT_CONTRACT_CHANGED = CONTRACT_CHANGED
VERDICT_UNAVAILABLE = UNAVAILABLE
VERDICT_MIXED = "CONTRACT-CHANGED + UNAVAILABLE"
VERDICT_NOT_RUN = "NOT-RUN"

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_REFUSED = 2
EXIT_USAGE = 3
EXIT_ERROR = 4

TRUTHY = {"1", "true", "yes", "on"}


def _load_canary_module():
    """Import the canary suite for its exception types.

    The canary suite is the single definition site for the verdict-carrying
    exceptions; loading it means the runner and the tests can never hold two
    divergent copies of those classes.
    """
    spec = importlib.util.spec_from_file_location("_third_party_contract", CANARY_MODULE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


CANARY = _load_canary_module()
ThirdPartyUnavailable = CANARY.ThirdPartyUnavailable
ThirdPartyContractChanged = CANARY.ThirdPartyContractChanged

#: Maps the canary exception names to verdicts. Adding an exception in the
#: canary suite without adding it here is caught by
#: tests/deployment/test_contract_canary_runner.py — otherwise it would be
#: reported as UNKNOWN forever.
EXCEPTION_VERDICTS: Dict[str, str] = {
    ThirdPartyUnavailable.__name__: UNAVAILABLE,
    ThirdPartyContractChanged.__name__: CONTRACT_CHANGED,
}


def live_enabled(env: Mapping[str, str]) -> bool:
    """True when the live switch is set to something truthy."""
    return (env.get(LIVE_ENV) or "").strip().lower() in TRUTHY


@dataclass
class CaseResult:
    test_id: str
    outcome: str  # passed | failed | error | skipped
    verdict: Optional[str] = None
    detail: str = ""

    @property
    def failed(self) -> bool:
        return self.outcome in ("failed", "error")


@dataclass
class Summary:
    cases: List[CaseResult] = field(default_factory=list)
    pytest_exit_code: int = 0
    duration_s: float = 0.0

    @property
    def passed(self) -> int:
        return sum(1 for c in self.cases if c.outcome == "passed")

    @property
    def skipped(self) -> int:
        return sum(1 for c in self.cases if c.outcome == "skipped")

    @property
    def failed(self) -> int:
        return sum(1 for c in self.cases if c.failed)

    @property
    def contract_changed(self) -> int:
        return sum(1 for c in self.cases if c.failed and c.verdict == CONTRACT_CHANGED)

    @property
    def unavailable(self) -> int:
        return sum(1 for c in self.cases if c.failed and c.verdict == UNAVAILABLE)

    @property
    def unknown(self) -> int:
        return sum(1 for c in self.cases if c.failed and c.verdict == UNKNOWN)

    @property
    def verdict(self) -> str:
        if self.pytest_exit_code == 5 or not self.cases:
            return VERDICT_NOT_RUN
        if self.contract_changed and self.unavailable:
            return VERDICT_MIXED
        if self.contract_changed:
            return VERDICT_CONTRACT_CHANGED
        if self.unavailable:
            return VERDICT_UNAVAILABLE
        if self.failed:
            return UNKNOWN
        return VERDICT_OK

    @property
    def exit_code(self) -> int:
        if self.pytest_exit_code == 5 or not self.cases:
            return EXIT_FAILED  # a suite that collected nothing proves nothing
        return EXIT_FAILED if self.failed else EXIT_OK

    def as_dict(self, host: str = "", stamp: str = "") -> dict:
        return {
            "host": host,
            "stamp": stamp,
            "verdict": self.verdict,
            "exit_code": self.exit_code,
            "pytest_exit_code": self.pytest_exit_code,
            "duration_s": round(self.duration_s, 3),
            "counts": {
                "passed": self.passed,
                "failed": self.failed,
                "skipped": self.skipped,
                "contract_changed": self.contract_changed,
                "unavailable": self.unavailable,
                "unknown": self.unknown,
            },
            "cases": [asdict(c) for c in self.cases],
        }


def _detail_text(element: ET.Element) -> str:
    parts = [element.get("message") or "", element.text or ""]
    return "\n".join(p for p in parts if p).strip()


def classify(text: str) -> str:
    """Label a failure by the canary exception that produced it."""
    for name, verdict in EXCEPTION_VERDICTS.items():
        if name in text:
            return verdict
    return UNKNOWN


def parse_junit(xml_text: str) -> List[CaseResult]:
    """Read pytest's JUnit XML into per-case results (stdlib only)."""
    root = ET.fromstring(xml_text)
    cases: List[CaseResult] = []
    for node in root.iter("testcase"):
        test_id = node.get("name") or "?"
        classname = node.get("classname") or ""
        if classname and "[" not in test_id:
            test_id = f"{classname.split('.')[-1]}::{test_id}"
        failure = node.find("failure")
        error = node.find("error")
        skipped = node.find("skipped")
        if failure is not None or error is not None:
            node_failure = failure if failure is not None else error
            outcome = "failed" if failure is not None else "error"
            detail = _detail_text(node_failure)
            cases.append(
                CaseResult(
                    test_id=test_id,
                    outcome=outcome,
                    verdict=classify(detail),
                    detail=detail[:2000],
                )
            )
        elif skipped is not None:
            cases.append(CaseResult(test_id=test_id, outcome="skipped", detail=_detail_text(skipped)[:500]))
        else:
            cases.append(CaseResult(test_id=test_id, outcome="passed"))
    return cases


def summarize(cases: Sequence[CaseResult], pytest_exit_code: int = 0, duration_s: float = 0.0) -> Summary:
    return Summary(cases=list(cases), pytest_exit_code=pytest_exit_code, duration_s=duration_s)


def render(summary: Summary, host: str = "", stamp: str = "") -> str:
    """The text an alert email or a deploy gate prints."""
    lines: List[str] = []
    header = f"[zenithgrid] third-party contract canaries on {host}" if host else \
        "[zenithgrid] third-party contract canaries"
    if stamp:
        header = f"{header} — {stamp}"
    lines.append(header)
    lines.append(f"VERDICT: {summary.verdict}")
    lines.append(
        f"passed={summary.passed} failed={summary.failed} skipped={summary.skipped} "
        f"contract-changed={summary.contract_changed} unavailable={summary.unavailable} "
        f"unclassified={summary.unknown} duration={summary.duration_s:.1f}s"
    )

    if summary.failed:
        contract_lines = [c for c in summary.cases if c.failed and c.verdict == CONTRACT_CHANGED]
        unavailable_lines = [c for c in summary.cases if c.failed and c.verdict == UNAVAILABLE]
        unknown_lines = [c for c in summary.cases if c.failed and c.verdict == UNKNOWN]

        if contract_lines:
            lines.append("")
            lines.append("CONTRACT-CHANGED — the upstream changed shape under our parsers:")
            for case in contract_lines:
                lines.append(f"  - {case.test_id}: {case.detail.splitlines()[0][:300]}")
        if unavailable_lines:
            lines.append("")
            lines.append("UNAVAILABLE — the upstream did not answer (down, throttled or unreachable):")
            for case in unavailable_lines:
                lines.append(f"  - {case.test_id}: {case.detail.splitlines()[0][:300]}")
        if unknown_lines:
            lines.append("")
            lines.append("UNCLASSIFIED failure — treat as a real failure until triaged:")
            for case in unknown_lines:
                lines.append(f"  - {case.test_id}: {case.detail.splitlines()[0][:300]}")

    if summary.skipped:
        lines.append("")
        lines.append("Skipped (no credentials or not applicable in this environment):")
        for case in summary.cases:
            if case.outcome == "skipped":
                lines.append(f"  - {case.test_id}")
    return "\n".join(lines)


def _run_pytest(extra_args: Sequence[str], timeout_s: float) -> Tuple[int, str, float]:
    """Run the marked canary suite; return (exit code, junit xml, duration)."""
    with tempfile.TemporaryDirectory(prefix="contract-canaries-") as tmp:
        junit = Path(tmp) / "report.xml"
        cmd = [
            sys.executable, "-m", "pytest", CANARY_TARGET,
            "-m", MARKER,
            "-p", "no:cacheprovider",
            "-q", "--no-header",
            f"--junitxml={junit}",
            *extra_args,
        ]
        env = dict(os.environ)
        env[LIVE_ENV] = "1"
        started = time.monotonic()
        proc = subprocess.run(
            cmd, cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, timeout=timeout_s,
        )
        duration = time.monotonic() - started
        xml_text = junit.read_text(encoding="utf-8") if junit.exists() else ""
        if not xml_text and proc.returncode not in (0, 1):
            # pytest could not even collect: surface its own output as detail
            xml_text = (
                '<?xml version="1.0"?><testsuites><testsuite name="pytest" tests="1">'
                f'<testcase classname="pytest" name="collection"><error '
                f'message="pytest exited {proc.returncode}">{proc.stdout}\n{proc.stderr}</error>'
                "</testcase></testsuite></testsuites>"
            )
        return proc.returncode, xml_text, duration


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run the live third-party contract canaries.")
    parser.add_argument("--host", default="", help="host name to put in the alert text")
    parser.add_argument("--json", dest="json_path", default="", help="write a JSON report here")
    parser.add_argument("--timeout", type=float, default=300.0, help="pytest timeout in seconds")
    parser.add_argument("--quiet", action="store_true", help="print only the verdict line")
    parser.add_argument("--dry-run", action="store_true", help="print what would run and stop")
    parser.add_argument("pytest_args", nargs="*", help="extra arguments passed through to pytest")
    args = parser.parse_args(argv)

    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    if not live_enabled(os.environ):
        print(
            f"REFUSING to report a verdict: {LIVE_ENV} is not set. The live contract "
            f"canaries hit real third-party services, so this gate fails closed — set "
            f"{LIVE_ENV}=1 (the offline suite stays network-free).",
            file=sys.stderr,
        )
        return EXIT_REFUSED

    if args.dry_run:
        print(f"would run: pytest {CANARY_TARGET} -m {MARKER} (cwd={REPO_ROOT})")
        return EXIT_OK

    try:
        pytest_exit, xml_text, duration = _run_pytest(args.pytest_args, args.timeout)
    except subprocess.TimeoutExpired:
        print(f"CONTRACT CANARIES TIMED OUT after {args.timeout:.0f}s", file=sys.stderr)
        return EXIT_ERROR
    except Exception as exc:  # noqa: BLE001 - the gate must never crash into a green
        print(f"CONTRACT CANARY RUNNER ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_ERROR

    cases = parse_junit(xml_text) if xml_text else []
    summary = summarize(cases, pytest_exit_code=pytest_exit, duration_s=duration)
    text = render(summary, host=args.host, stamp=stamp)

    if args.quiet and summary.failed:
        print(f"VERDICT: {summary.verdict} ({summary.failed} failed) — {stamp}")
    else:
        print(text)

    if args.json_path:
        try:
            Path(args.json_path).write_text(
                json.dumps(summary.as_dict(host=args.host, stamp=stamp), indent=2),
                encoding="utf-8",
            )
        except OSError as exc:
            print(f"could not write JSON report: {exc}", file=sys.stderr)
            return EXIT_ERROR

    return summary.exit_code


if __name__ == "__main__":
    sys.exit(main())
