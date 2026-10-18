#!/usr/bin/env python3
"""Fail if REF would bring main-only commits into the release line.

Rule: never merge main (v4 Rust trunk) into release/v3.x. A branch cut from
main carries main-only commits; merging it into release/v3.x violates that.

Usage: check_release_lineage.py [REF=HEAD] [--release origin/release/v3.x]
                                [--main origin/main] [--repo PATH]
Exit 0 = lineage OK, 1 = main-only commits found, 2 = bad ref / git error.
"""
import argparse
import subprocess
import sys
from pathlib import Path

MAX_LISTED = 10


def main_only_commits(ref_commits, main_commits):
    """Commits of REF (vs release) that are also main-only, in REF order."""
    main_set = set(main_commits)
    return [c for c in ref_commits if c in main_set]


def _git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)


def _resolve(repo, ref):
    r = _git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    return r.returncode == 0


def _rev_list(repo, exclude, include):
    r = _git(repo, "rev-list", f"{exclude}..{include}")
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "git rev-list failed")
    return r.stdout.split()


def run(ref, release, main, repo):
    for name in (ref, release, main):
        if not _resolve(repo, name):
            print(f"error: ref does not resolve: {name}", file=sys.stderr)
            return 2
    try:
        bad = main_only_commits(_rev_list(repo, release, ref), _rev_list(repo, release, main))
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if not bad:
        print("lineage OK")
        return 0
    print(f"lineage BAD: {ref} would bring {len(bad)} main-only commit(s) into {release}:")
    for sha in bad[:MAX_LISTED]:
        subject = _git(repo, "log", "-1", "--format=%s", sha).stdout.strip()
        print(f"  {sha[:9]} {subject}")
    if len(bad) > MAX_LISTED:
        print(f"  ... and {len(bad) - MAX_LISTED} more")
    print(f"fix: branch from {release}; backport by cherry-pick")
    return 1


def cli(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("ref", nargs="?", default="HEAD")
    p.add_argument("--release", default="origin/release/v3.x")
    p.add_argument("--main", default="origin/main")
    p.add_argument("--repo", default=str(Path(__file__).parents[1]))
    a = p.parse_args(argv)
    return run(a.ref, a.release, a.main, a.repo)


if __name__ == "__main__":
    sys.exit(cli())
