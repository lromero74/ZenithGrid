"""Tests for scripts/check_purpose.py (run: cd backend && pytest tests/test_check_purpose.py -W error)."""
import importlib.util
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest


def _load():
    # backend/tests/ -> repo root: parents[2] is the repository root
    path = Path(__file__).resolve().parents[2] / "scripts" / "check_purpose.py"
    spec = importlib.util.spec_from_file_location("_check_purpose", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


check_purpose = _load()


VALID = """# PURPOSE
Task: T-purpose-md-contract
Owner: muse-3
Created: 2026-11-01T04:57Z
Updated: 2026-11-01T05:00Z
Branch: docs/purpose-md-contract
Line: v4
Base: origin/main @ e2bca4ba23ce6a94e96d91ce34025ee5ddf69aaf
Requested-by: Louis, direct order 2026-11-01
Reviewers: none yet (room assigns)
Status: ACTIVE
## Why this branch exists
Retired pairs burn 113 pointless requests per hour on prod.
## What it must accomplish
A central negative cache that short-circuits dead products.
## Scope (files you may change)
public_market_data.py and its test file only.
## Out of scope
No production configs and no other agents files touched.
## Acceptance
Focused tests green plus mutation proof for each guard.
## Release notes
Docs only, no restart and no migration needed at all.
## Current state
Validator written, tests green, gates pending final signoff.
## If abandoned or picked up by someone else
Worktree path above; read this file and run the gates.
"""


def check(text, tracked=False):
    """Run the validator on text; (problems, exit_code)."""
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "PURPOSE.md")
        with open(path, "w") as fh:
            fh.write(text)
        if tracked:
            subprocess.run(["git", "init", "-q"], cwd=tmp, check=True)
            subprocess.run(["git", "config", "user.email", "t@t"], cwd=tmp, check=True)
            subprocess.run(["git", "config", "user.name", "t"], cwd=tmp, check=True)
            subprocess.run(["git", "add", "PURPOSE.md"], cwd=tmp, check=True)
            subprocess.run(["git", "commit", "-qm", "x"], cwd=tmp, check=True)
        return check_purpose.validate(path)


def test_valid_file_passes():
    problems, code = check(VALID)
    assert problems == [] and code == 0


def test_v5_line_passes():
    problems, code = check(VALID.replace("Line: v4", "Line: v5"))
    assert problems == [] and code == 0


HEADER_KEYS = [
    "Task", "Owner", "Created", "Updated", "Branch",
    "Line", "Base", "Requested-by", "Reviewers", "Status",
]


@pytest.mark.parametrize("key", HEADER_KEYS)
def test_each_missing_header_key_fails(key):
    lines = [ln for ln in VALID.splitlines() if not ln.startswith(key + ":")]
    problems, code = check("\n".join(lines) + "\n")
    assert code != 0 and any(key in p for p in problems)


@pytest.mark.parametrize("key", HEADER_KEYS)
def test_each_blank_header_key_fails(key):
    lines = [f"{key}:" if ln.startswith(key + ":") else ln for ln in VALID.splitlines()]
    problems, code = check("\n".join(lines) + "\n")
    assert code != 0 and any(key in p for p in problems)


SECTIONS = [
    "Why this branch exists",
    "What it must accomplish",
    "Scope (files you may change)",
    "Out of scope",
    "Acceptance",
    "Release notes",
    "Current state",
    "If abandoned or picked up by someone else",
]


@pytest.mark.parametrize("section", SECTIONS)
def test_each_missing_section_fails(section):
    lines = [ln for ln in VALID.splitlines() if ln != f"## {section}"]
    problems, code = check("\n".join(lines) + "\n")
    assert code != 0 and any(section in p for p in problems)


def test_each_thin_section_fails():
    text = VALID.replace("Focused tests green plus mutation proof for each guard.", "Too short.")
    problems, code = check(text)
    assert code != 0 and any("Acceptance" in p for p in problems)


@pytest.mark.parametrize("bad,line", [
    ("Task: <T-id>", "Task"),
    ("Status: TODO", "Status"),
    ("Owner: TBD", "Owner"),
    ("Branch: fix/...", "Branch"),
])
def test_placeholders_fail(bad, line):
    text = "\n".join(
        bad if ln.startswith(line + ":") else ln for ln in VALID.splitlines()
    ) + "\n"
    problems, code = check(text)
    assert code != 0


@pytest.mark.parametrize("bad", ["Line: v6", "Status: DONE", "Status: active"])
def test_wrong_enum_fails(bad):
    key = bad.split(":")[0]
    text = "\n".join(
        bad if ln.startswith(key + ":") else ln for ln in VALID.splitlines()
    ) + "\n"
    problems, code = check(text)
    assert code != 0


def test_bad_timestamps_fail():
    for bad in ["Created: 2026-13-01T04:57Z", "Updated: yesterday", "Created: 2026-11-01T04:57:00Z"]:
        key = bad.split(":")[0]
        text = "\n".join(
            bad if ln.startswith(key + ":") else ln for ln in VALID.splitlines()
        ) + "\n"
        problems, code = check(text)
        assert code != 0, bad


def test_tracked_file_fails():
    problems, code = check(VALID, tracked=True)
    assert code != 0 and any("tracked" in p.lower() for p in problems)


def test_tracked_case_variant_fails():
    import subprocess

    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "Purpose.md")
        with open(path, "w") as fh:
            fh.write(VALID)
        subprocess.run(["git", "init", "-q"], cwd=tmp, check=True)
        subprocess.run(["git", "config", "user.email", "t@t"], cwd=tmp, check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=tmp, check=True)
        subprocess.run(["git", "add", "Purpose.md"], cwd=tmp, check=True)
        subprocess.run(["git", "commit", "-qm", "x"], cwd=tmp, check=True)
        problems, code = check_purpose.validate(path)
    assert code != 0 and any("tracked" in p.lower() for p in problems)


def test_sections_out_of_order_fail():
    text = VALID.replace("## Out of scope", "## TEMP").replace(
        "## Release notes", "## Out of scope").replace("## TEMP", "## Release notes")
    problems, code = check(text)
    assert code != 0


def test_extra_section_fails():
    problems, code = check(VALID + "## Bonus section\nSome extra content here now.\n")
    assert code != 0
