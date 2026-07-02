"""Tests for backend/app/utils/resource_paths.py

Covers:
- is_frozen() detection (Nuitka sets __compiled__ in module globals, not sys.frozen)
- get_backend_root() / get_repo_root() / get_frontend_dist_path() in both normal
  (not frozen) and compiled (frozen) modes
- Regression pins: not-frozen behavior must exactly match what the 9 call sites
  computed before the refactor, so swapping them to the shared helper is a no-op
  in dev/prod (non-frozen) mode.
"""

from pathlib import Path
from unittest.mock import patch

import app.utils.resource_paths as resource_paths
from app.utils.resource_paths import (
    get_backend_root,
    get_frontend_dist_path,
    get_repo_root,
    is_frozen,
)


class TestIsFrozen:
    def test_not_frozen_under_normal_test_run(self):
        assert is_frozen() is False

    def test_frozen_when_compiled_marker_present(self):
        with patch.object(resource_paths, "_COMPILED_MARKER", True):
            assert is_frozen() is True


class TestGetBackendRoot:
    def test_not_frozen_matches_existing_relative_resolution(self):
        """Regression pin: today's call sites compute Path(__file__).parent.parent.parent
        from a file directly under backend/app/<subpkg>/ -- i.e. the `backend/` dir."""
        root = get_backend_root()
        assert root.name == "backend"
        assert (root / "app").is_dir()

    def test_frozen_returns_containing_dir(self):
        with patch.object(resource_paths, "_COMPILED_MARKER", True), \
                patch.object(resource_paths, "_frozen_containing_dir", return_value=Path("/opt/zenithgrid")):
            assert get_backend_root() == Path("/opt/zenithgrid")


class TestGetRepoRoot:
    def test_not_frozen_matches_existing_relative_resolution(self):
        """Regression pin: today's brand_service.py / system_router.py compute
        4 parents up from backend/app/<subpkg>/<file>.py -- the repo root."""
        root = get_repo_root()
        assert (root / "frontend").is_dir()
        assert (root / "backend").is_dir()
        assert (root / "branding").is_dir()

    def test_frozen_collapses_to_same_dir_as_backend_root(self):
        """In onefile mode there's no separate frontend/backend split -- everything
        lives alongside the extracted binary, so repo_root == backend_root when frozen."""
        with patch.object(resource_paths, "_COMPILED_MARKER", True), \
                patch.object(resource_paths, "_frozen_containing_dir", return_value=Path("/opt/zenithgrid")):
            assert get_repo_root() == get_backend_root() == Path("/opt/zenithgrid")


class TestGetFrontendDistPath:
    def test_not_frozen_matches_existing_main_py_behavior(self):
        """Regression pin for main.py:965's
        Path(__file__).parent.parent.parent / 'frontend' / 'dist'."""
        dist = get_frontend_dist_path()
        assert dist == get_repo_root() / "frontend" / "dist"

    def test_frozen_resolves_under_extraction_dir_not_containing_dir(self):
        """Bundled data files (--include-data-dir) extract into Nuitka's onefile
        runtime temp dir, NOT next to the stable original binary (containing_dir)
        -- confirmed empirically against a real compiled build, where
        frontend_dist/ showed up under the temp dir matching sys.executable's
        parent, not __compiled__.containing_dir. Using containing_dir here was
        the actual bug that made the compiled binary fall back to dev-mode JSON
        instead of serving the SPA."""
        with patch.object(resource_paths, "_COMPILED_MARKER", True), \
                patch.object(resource_paths, "_frozen_containing_dir", return_value=Path("/opt/zenithgrid")), \
                patch.object(resource_paths, "_frozen_extraction_dir", return_value=Path("/tmp/onefile_123")):
            assert get_frontend_dist_path() == Path("/tmp/onefile_123") / "frontend_dist"
