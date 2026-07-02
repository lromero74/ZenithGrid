"""Frozen-aware filesystem path resolution.

Nine places in backend/app/ resolve paths via Path(__file__).parent... chains,
each assuming a normal source-tree checkout. That breaks under a Nuitka
onefile-compiled binary, where the source tree doesn't exist at runtime and
__file__ semantics point into a temp extraction directory. This module is the
single place that knows how to tell the difference and resolve stable roots
either way, so the 9 call sites don't each carry their own copy of that check.

Nuitka does NOT set sys.frozen (that's a PyInstaller convention) -- it injects
a __compiled__ name into the globals of every module it compiles, including
imported ones, not just __main__. That's the reliable detection mechanism,
confirmed empirically against a real onefile build (see docs/PRPs -- the
executable-licensing PRP -- for the underlying binary-distribution goal this
module is a first slice of).
"""

import sys
from pathlib import Path

# Set to True by is_frozen()'s caller-frame check at import time in a compiled
# build; stays False in a normal interpreter run. Tests patch this directly
# rather than fighting to fake Nuitka's compiled-module globals injection.
_COMPILED_MARKER = "__compiled__" in globals()


def is_frozen() -> bool:
    """True when running inside a Nuitka-compiled binary."""
    return _COMPILED_MARKER


def _frozen_containing_dir() -> Path:
    """Directory containing the STABLE original binary (Nuitka's
    __compiled__.containing_dir) -- the same across every run. Use this for
    persistent, writable state (caches) that must survive a restart.

    Only valid when is_frozen() is True. Split out as its own function so tests
    can patch it without needing a real compiled build.
    """
    return Path(globals()["__compiled__"].containing_dir)


def _frozen_extraction_dir() -> Path:
    """Directory the onefile binary extracted itself INTO at process start --
    a fresh temp dir every launch, gone once the process exits. This is where
    --include-data-dir/--include-data-file bundled assets actually land, NOT
    _frozen_containing_dir() (confirmed empirically: frontend_dist/ showed up
    here, not next to the stable binary). Use this only for read-only bundled
    assets shipped inside the binary itself -- never for anything that needs
    to persist across restarts.

    Only valid when is_frozen() is True. Split out as its own function so tests
    can patch it without needing a real compiled build.
    """
    return Path(sys.executable).parent


def get_backend_root() -> Path:
    """The `backend/` directory: contains app/, tests/, requirements.txt.

    Not frozen: backend/app/utils/resource_paths.py -> parent.parent.parent.
    Frozen: everything lives alongside the extracted binary -- there's no
    separate backend/ vs repo-root split in a onefile build.
    """
    if is_frozen():
        return _frozen_containing_dir()
    return Path(__file__).resolve().parent.parent.parent


def get_repo_root() -> Path:
    """The repo root: contains frontend/, backend/, branding/.

    Not frozen: backend/app/utils/resource_paths.py -> parent.parent.parent.parent.
    Frozen: same directory as get_backend_root() (see there for why).
    """
    if is_frozen():
        return _frozen_containing_dir()
    return Path(__file__).resolve().parent.parent.parent.parent


def get_frontend_dist_path() -> Path:
    """Built frontend assets (vite build output).

    Not frozen: <repo_root>/frontend/dist -- matches main.py's pre-refactor
    Path(__file__).parent.parent.parent / "frontend" / "dist".
    Frozen: <extraction_dir>/frontend_dist -- the build script embeds the
    built assets under this name via --include-data-dir, and Nuitka unpacks
    bundled data files into the runtime extraction dir, not next to the
    stable binary.
    """
    if is_frozen():
        return _frozen_extraction_dir() / "frontend_dist"
    return get_repo_root() / "frontend" / "dist"
