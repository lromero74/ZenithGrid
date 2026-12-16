#!/usr/bin/env python3
"""Validate a coder PURPOSE.md against the canonical v1 format.

Usage: python3 scripts/check_purpose.py [PURPOSE.md]
Exit 0 only when the file is clean; prints one line per problem.
Stdlib only. See docs/PURPOSE_TEMPLATE.md for the format.
"""
import os
import re
import subprocess
import sys
from datetime import datetime

HEADER_KEYS = [
    "Task", "Owner", "Created", "Updated", "Branch",
    "Line", "Base", "Requested-by", "Reviewers", "Status",
]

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

TASK_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]*$")
LINE_ENUM = {"v3", "v4", "v5", "tooling"}
STATUS_ENUM = {
    "ACTIVE", "AWAITING-REVIEW", "CHANGES-REQUESTED",
    "MERGED-PENDING-CLEANUP", "ABANDONED",
}
SHA40_RE = re.compile(r"[0-9a-f]{40}")
SHA7_RE = re.compile(r"[0-9a-f]{7,}")
PLACEHOLDER_RES = [
    re.compile(r"<[^>\n]*>"),
    re.compile(r"\bTODO\b", re.IGNORECASE),
    re.compile(r"\bTBD\b", re.IGNORECASE),
    re.compile(r"\.\.\."),
]


def _placeholder(text):
    return any(r.search(text) for r in PLACEHOLDER_RES)


def _parse_header(lines, problems):
    """Parse the 10 header lines; return dict of values (may be partial)."""
    values = {}
    if not lines or lines[0].strip() != "# PURPOSE":
        problems.append("first line must be exactly '# PURPOSE'")
        return values
    seen = []
    for lineno, line in enumerate(lines[1:11], start=2):
        match = re.match(r"^([A-Za-z][A-Za-z0-9-]*):(.*)$", line)
        if not match:
            problems.append(f"header line {lineno} is not 'Key: value': {line!r:.60}")
            continue
        key, value = match.group(1), match.group(2).strip()
        if key not in HEADER_KEYS:
            problems.append(f"unknown header key '{key}' (line {lineno})")
            continue
        if key in seen:
            problems.append(f"duplicate header key '{key}' (line {lineno})")
            continue
        seen.append(key)
        values[key] = value
    for key in HEADER_KEYS:
        if key not in values:
            problems.append(f"missing header key '{key}'")
        elif not values[key]:
            problems.append(f"blank header key '{key}'")
    return values


def _check_values(values, problems):
    for key, value in values.items():
        if value and _placeholder(value):
            problems.append(f"header key '{key}' contains a placeholder: {value!r:.60}")
    task = values.get("Task", "")
    if task and not TASK_RE.match(task):
        problems.append(f"Task must match ^[A-Za-z][A-Za-z0-9_.-]*$: {task!r}")
    for key in ("Created", "Updated"):
        value = values.get(key, "")
        if not value:
            continue
        if not re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}Z$", value):
            problems.append(f"{key} must be UTC ISO minute precision (YYYY-MM-DDTHH:MMZ): {value!r}")
            continue
        try:
            datetime.strptime(value, "%Y-%m-%dT%H:%MZ")
        except ValueError:
            problems.append(f"{key} is not a real UTC time: {value!r}")
    line = values.get("Line", "")
    if line and line not in LINE_ENUM:
        problems.append(f"Line must be one of {sorted(LINE_ENUM)}: {line!r}")
    status = values.get("Status", "")
    if status and status not in STATUS_ENUM:
        problems.append(f"Status must be one of {sorted(STATUS_ENUM)}: {status!r}")
    base = values.get("Base", "")
    if base:
        if "@" not in base:
            problems.append(f"Base must be '<branch> @ <sha>': {base!r:.60}")
        elif not SHA40_RE.search(base) and not (
            values.get("Line") == "tooling" and SHA7_RE.search(base)
        ):
            problems.append(f"Base needs a 40-hex sha (7+ hex for tooling): {base!r:.60}")


def _check_sections(lines, problems):
    positions = {}
    for lineno, line in enumerate(lines, start=1):
        match = re.match(r"^## (.+?)\s*$", line)
        if match:
            name = match.group(1)
            if name in positions:
                problems.append(f"duplicate section '## {name}' (line {lineno})")
            positions[name] = lineno
    found_order = [s for s in SECTIONS if s in positions]
    for section in SECTIONS:
        if section not in positions:
            problems.append(f"missing section '## {section}'")
    actual_order = sorted(found_order, key=lambda s: positions[s])
    if actual_order != [s for s in SECTIONS if s in found_order]:
        problems.append(
            "sections out of order: found "
            + ", ".join(f"## {s}" for s in actual_order)
        )
    for extra in positions:
        if extra not in SECTIONS:
            problems.append(f"unknown section '## {extra}' (line {positions[extra]})")
    for section in SECTIONS:
        if section not in positions:
            continue
        start = positions[section]  # 1-based heading lineno == 0-based index of first body line
        following = [positions[s] for s in SECTIONS if s in positions and positions[s] > start]
        end = (min(following) - 1) if following else len(lines)
        body = "".join(line + "\n" for line in lines[start:end])
        nonspace = sum(1 for ch in body if not ch.isspace())
        if nonspace < 20:
            problems.append(f"section '## {section}' needs real content (>=20 non-space chars)")
        if _placeholder(body):
            problems.append(f"section '## {section}' contains a placeholder")
    # Trailing content after the last section belongs to it (checked above);
    # any ## heading already handled. Nothing else to do.


def _check_untracked(path, problems):
    directory = os.path.dirname(os.path.abspath(path)) or "."
    try:
        result = subprocess.run(
            ["git", "ls-files"],
            cwd=directory,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (FileNotFoundError, OSError, subprocess.SubprocessError):
        problems.append("cannot verify git-tracked status: git not found")
        return
    if result.returncode != 0:
        return  # not a git repo (e.g. temp dir): nothing tracked
    tracked = [
        p for p in result.stdout.splitlines()
        if os.path.basename(p).lower() == "purpose.md"
    ]
    if tracked:
        problems.append(
            f"{tracked[0]} is tracked by git; PURPOSE.md must never be committed (any case)"
        )


def validate(path):
    """Return (problems, exit_code) for the file at path."""
    problems = []
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        return [f"cannot read {path}: {exc}"], 1
    lines = text.splitlines()
    values = _parse_header(lines, problems)
    _check_values(values, problems)
    _check_sections(lines, problems)
    _check_untracked(path, problems)
    return problems, 1 if problems else 0


def main(argv):
    path = argv[1] if len(argv) > 1 else "PURPOSE.md"
    problems, code = validate(path)
    for problem in problems:
        print(f"{path}: {problem}")
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv))
