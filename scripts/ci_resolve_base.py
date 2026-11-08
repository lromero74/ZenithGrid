"""Resolve the diff base for the CI workflow (.github/workflows/ci.yml).

Four event cases, one pure function, so the workflow stays a thin shell call:
- pull_request: diff against the PR base branch (origin/<base_ref>).
- push with a real `before` sha: diff against that sha (the previous tip).
- push with a zero or missing `before` (new branch): diff against origin/release/v3.x.
- workflow_dispatch: no base; run the full suite and lint all backend Python.

Prints KEY=VALUE lines for $GITHUB_OUTPUT.
"""
from __future__ import annotations

import argparse
import sys

ZERO_SHA = "0" * 40
DEFAULT_BASE = "release/v3.x"


def resolve(event: str, base_ref: str = "", before: str = "") -> dict[str, str]:
    """Return {'mode': 'diff'|'full', 'ref': <git ref or empty>, 'fetch': <branch or sha to fetch or empty>}."""
    if event == "workflow_dispatch":
        return {"mode": "full", "ref": f"origin/{DEFAULT_BASE}", "fetch": DEFAULT_BASE}
    if event == "pull_request":
        if not base_ref:
            raise ValueError("pull_request needs base_ref")
        return {"mode": "diff", "ref": f"origin/{base_ref}", "fetch": base_ref}
    if before and before != ZERO_SHA:
        return {"mode": "diff", "ref": before, "fetch": before}
    return {"mode": "diff", "ref": f"origin/{DEFAULT_BASE}", "fetch": DEFAULT_BASE}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--event", required=True)
    p.add_argument("--base-ref", default="")
    p.add_argument("--before", default="")
    a = p.parse_args(argv)
    r = resolve(a.event, a.base_ref, a.before)
    for k in ("mode", "ref", "fetch"):
        print(f"{k}={r[k]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
