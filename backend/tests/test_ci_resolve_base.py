"""Unit tests for scripts/ci_resolve_base.py: the four CI event cases."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from ci_resolve_base import ZERO_SHA, resolve  # noqa: E402

SHA = "a" * 40


def test_pull_request_diffs_against_pr_base():
    r = resolve("pull_request", base_ref="release/v3.x", before="")
    assert r == {"mode": "diff", "ref": "origin/release/v3.x", "fetch": "release/v3.x"}


def test_push_with_before_diffs_against_previous_tip():
    r = resolve("push", before=SHA)
    assert r == {"mode": "diff", "ref": SHA, "fetch": SHA}


def test_push_new_branch_zero_before_falls_back_to_release():
    r = resolve("push", before=ZERO_SHA)
    assert r == {"mode": "diff", "ref": "origin/release/v3.x", "fetch": "release/v3.x"}


def test_push_missing_before_falls_back_to_release():
    r = resolve("push", before="")
    assert r["mode"] == "diff" and r["ref"] == "origin/release/v3.x"


def test_workflow_dispatch_runs_full_suite_not_self_diff():
    r = resolve("workflow_dispatch")
    assert r["mode"] == "full"
