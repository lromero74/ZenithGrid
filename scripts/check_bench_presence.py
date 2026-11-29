#!/usr/bin/env python3
"""Fail when a shipped rust-0.9.* tag has no benchmark record.

A record is docs/rust_perf/<tag>.json (written by deployment/rust/ship-rust.sh).
GRANDFATHERED lists tags shipped before this check existed that have no record;
their numbers need the bench host and are not back-filled here. The list may only
shrink: a grandfathered tag that gains a record, or is not a shipped tag, fails.

Usage: python3 scripts/check_bench_presence.py   (exit 0 = clean, 1 = problems)
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUST_TAG = re.compile(r"^rust-(\d+)\.(\d+)\.(\d+)$")
# CHANGELOG headings that mark a tag as never deployed (or rolled back): no bench record is due.
NOT_DEPLOYED_HEADING = re.compile(
    r"^## \[(rust-\d+\.\d+\.\d+)\][^\n]*\((?:tagged, (?:never deployed|deployed then rolled back))",
    re.MULTILINE,
)

GRANDFATHERED = frozenset(
    f"rust-0.9.{n}"
    for n in (
        1, 2, 3, 4, 5, 6, 11, 18, 19, 20, 21, 22, 24, 25, 26, 28, 29, 31,
        35, 37, 38, 40, 41, 43, 45, 46, 47, 48, 49, 50, 54, 58,
    )
)


def shipped_tags(git_tag_output: str) -> list[str]:
    """Release tags only (rust-X.Y.Z), numerically sorted."""
    tags = [t.strip() for t in git_tag_output.splitlines() if RUST_TAG.match(t.strip())]
    return sorted(tags, key=lambda t: tuple(int(p) for p in RUST_TAG.match(t).groups()))


def bench_names(root: Path) -> set[str]:
    """Tag names that have a bench record on disk."""
    return {p.stem for p in (root / "docs" / "rust_perf").glob("rust-*.json")}


def not_deployed_tags(changelog_text: str) -> set[str]:
    """Tags whose CHANGELOG heading says never deployed or rolled back."""
    return set(NOT_DEPLOYED_HEADING.findall(changelog_text))


def problems(tags, benched, grandfathered=GRANDFATHERED, not_deployed=frozenset()) -> list[str]:
    out: list[str] = []
    shipped = set(tags)
    for tag in tags:
        if tag in benched or tag in not_deployed:
            continue
        if tag not in grandfathered:
            out.append(f"{tag}: shipped with no docs/rust_perf record")
    for tag in sorted(grandfathered):
        if tag not in shipped:
            out.append(f"{tag}: grandfathered but not a shipped tag; remove it from GRANDFATHERED")
        elif tag in benched:
            out.append(f"{tag}: grandfathered but a bench record now exists; remove it from GRANDFATHERED")
    return out


def main() -> int:
    tags = shipped_tags(
        subprocess.run(["git", "tag", "-l", "rust-0.9.*"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    )
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    found = problems(tags, bench_names(ROOT), not_deployed=not_deployed_tags(changelog))
    for line in found:
        print(line)
    if found:
        print(f"bench presence: {len(found)} problem(s)")
        return 1
    print(f"bench presence: ok ({len(tags)} shipped tags, {len(GRANDFATHERED)} grandfathered)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
