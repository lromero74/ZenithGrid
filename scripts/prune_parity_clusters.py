#!/usr/bin/env python3
"""Prune stale parity Postgres clusters (~/.zenith-parity-pg*) on a dev machine.

Dry-run by default; pass --yes to delete. Skips any cluster whose
postmaster.pid names a live process, and any modified within the last 24h.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
from pathlib import Path

MIN_AGE_SECONDS = 24 * 3600


def _dir_size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


def _pid_alive(cluster: Path) -> bool:
    try:
        pid = int((cluster / "postmaster.pid").read_text().splitlines()[0])
    except (OSError, ValueError, IndexError):
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def find_clusters(home: Path) -> list[Path]:
    return sorted(p for p in home.glob(".zenith-parity-pg*") if p.is_dir() and not p.is_symlink())


def skip_reason(cluster: Path, now: float) -> str | None:
    if _pid_alive(cluster):
        return "live postmaster"
    if now - cluster.stat().st_mtime < MIN_AGE_SECONDS:
        return "modified within 24h"
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--yes", action="store_true", help="actually delete (default: dry-run)")
    args = ap.parse_args(argv)
    now = time.time()
    doomed = kept = 0
    for cluster in find_clusters(Path.home()):
        size = _dir_size(cluster)
        reason = skip_reason(cluster, now)
        if reason:
            kept += size
            print(f"SKIP   {cluster} ({size / 1e6:.0f} MB): {reason}")
            continue
        doomed += size
        if args.yes:
            shutil.rmtree(cluster)
            print(f"DELETE {cluster} ({size / 1e6:.0f} MB)")
        else:
            print(f"WOULD DELETE {cluster} ({size / 1e6:.0f} MB)")
    verb = "deleted" if args.yes else "would delete"
    print(f"{verb} {doomed / 1e9:.2f} GB; kept {kept / 1e9:.2f} GB")
    if not args.yes:
        print("dry-run: pass --yes to delete")
    return 0


if __name__ == "__main__":
    sys.exit(main())
