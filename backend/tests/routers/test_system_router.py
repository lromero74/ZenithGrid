"""
Tests for backend/app/routers/system_router.py

Covers system-level endpoints: root/health, version, brand,
changelog, AI providers, shutdown management, and trading pair monitor.
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.utils.timeutil import utcnow
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from app.models import MarketData, User


# =============================================================================
# Helper functions
# =============================================================================


def _record_git_fetches(monkeypatch):
    """Stub `git fetch` (GitHub, rewrites the checkout's tags) and record attempts;
    every other git command still runs for real against the local repo."""
    import subprocess
    from app.routers import system_router
    real_run = subprocess.run
    fetches = []

    def run(args, *a, **k):
        if list(args[:2]) == ["git", "fetch"]:
            fetches.append(list(args))
            return subprocess.CompletedProcess(args, 0, "", "")
        return real_run(args, *a, **k)

    monkeypatch.setattr(system_router.subprocess, "run", run)
    return fetches


class TestGetRepoRoot:
    """Tests for get_repo_root()"""

    def test_returns_path(self):
        """Happy path: returns a Path object that exists."""
        from app.routers.system_router import get_repo_root
        root = get_repo_root()
        assert root.exists()


class TestGetGitVersion:
    """Tests for get_git_version()"""

    def test_returns_cached_version(self):
        """Happy path: returns the cached version string."""
        from app.routers.system_router import get_git_version
        version = get_git_version()
        assert isinstance(version, str)
        assert len(version) > 0

    def test_does_not_change_between_calls(self):
        """Edge case: version is cached at import time, multiple calls return same value."""
        from app.routers.system_router import get_git_version
        v1 = get_git_version()
        v2 = get_git_version()
        assert v1 == v2


def _describe_repo(tmp_path, tags, extra_commits=0):
    """A throwaway git repo whose HEAD carries `tags`, plus later commits."""
    import subprocess

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True, text=True)

    git("init", "-q")
    git("config", "user.email", "t@t")
    git("config", "user.name", "t")
    (tmp_path / "f.txt").write_text("x")
    git("add", ".")
    git("commit", "-qm", "c1")
    for tag in tags:
        git("tag", tag)
    for i in range(extra_commits):
        (tmp_path / f"f{i}.txt").write_text("y")
        git("add", ".")
        git("commit", "-qm", f"c{i + 2}")
    return tmp_path


class TestGitDescribeHardening:
    """get_git_version must report the vX.Y.Z release tag even when Rust and
    frontend tags share the commit (git describe otherwise picks one of
    those, and the app reports a non-release version)."""

    def _version_in(self, monkeypatch, repo):
        import app.routers.system_router as sr

        monkeypatch.setattr(sr, "get_repo_root", lambda: repo)
        return sr.get_git_version()

    def test_multi_tag_commit_reports_release_tag(self, monkeypatch, tmp_path):
        repo = _describe_repo(tmp_path, ["v5.0.1", "rust-0.9.86", "frontend-v5.0.0-rc.7"])
        assert self._version_in(monkeypatch, repo) == "v5.0.1"

    def test_post_tag_commit_reports_release_distance(self, monkeypatch, tmp_path):
        repo = _describe_repo(tmp_path, ["v5.0.1", "rust-0.9.86"], extra_commits=1)
        version = self._version_in(monkeypatch, repo)
        assert version.startswith("v5.0.1-1-g")

    def test_rust_only_repo_falls_back_to_sha(self, monkeypatch, tmp_path):
        import subprocess

        repo = _describe_repo(tmp_path, ["rust-0.9.86"])
        version = self._version_in(monkeypatch, repo)
        sha = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
        ).stdout.strip()
        assert sha.startswith(version) and len(version) >= 7
        assert not version.startswith("rust-")

    def test_describe_argv_is_hardened(self, monkeypatch):
        import subprocess

        import app.routers.system_router as sr

        seen = []

        def run(args, *a, **k):
            seen.append(list(args))
            return subprocess.CompletedProcess(args, 0, "v5.0.1\n", "")

        monkeypatch.setattr(sr.subprocess, "run", run)
        assert sr.get_git_version() == "v5.0.1"
        assert seen[0][:4] == ["git", "describe", "--tags", "--always"]
        assert "--match" in seen[0] and "v[0-9]*.[0-9]*.[0-9]*" in seen[0]
        assert "--exclude" in seen[0] and "*-*" in seen[0]


class TestGetSortedTags:
    """Tests for get_sorted_tags()"""

    def test_returns_list(self):
        """Happy path: returns a list of tags."""
        from app.routers.system_router import get_sorted_tags
        tags = get_sorted_tags()
        assert isinstance(tags, list)


class TestUpdateAvailability:
    """Tests for version update availability detection."""

    def test_same_version_has_no_update(self):
        from app.routers.system_router import is_update_available

        assert is_update_available("v2.167.2", "v2.167.2") is False

    def test_commit_ahead_of_latest_tag_has_no_update(self):
        from app.routers.system_router import is_update_available

        with patch("app.routers.system_router._git_ref_is_ancestor") as is_ancestor:
            is_ancestor.side_effect = lambda ancestor, descendant: (
                ancestor == "v2.167.1" and descendant == "HEAD"
            )

            assert is_update_available("v2.167.1-1-ge473a6a0", "v2.167.1") is False

    def test_head_behind_latest_tag_has_update(self):
        from app.routers.system_router import is_update_available

        with patch("app.routers.system_router._git_ref_is_ancestor") as is_ancestor:
            is_ancestor.side_effect = lambda ancestor, descendant: (
                ancestor == "HEAD" and descendant == "v2.167.2"
            )

            assert is_update_available("v2.167.1", "v2.167.2") is True

    def test_frontend_only_tag_has_no_update(self):
        from app.routers.system_router import is_update_available

        with patch("app.routers.system_router._git_ref_is_ancestor") as is_ancestor:
            is_ancestor.side_effect = lambda ancestor, descendant: (
                ancestor == "HEAD" and descendant == "v3.62.2"
            )

            # v3.62.2 is frontend-only (no backend/ or backend-rs/ changes
            # since v3.62.1): nothing for this backend to update to, so no
            # banner even though the tag is newer.
            assert is_update_available("v3.62.1", "v3.62.2") is False

    def test_backend_tag_has_update(self):
        from app.routers.system_router import is_update_available

        with patch("app.routers.system_router._git_ref_is_ancestor") as is_ancestor:
            is_ancestor.side_effect = lambda ancestor, descendant: (
                ancestor == "HEAD" and descendant == "v3.62.1"
            )

            # v3.62.1 ships backend changes (migration 109 + engine): the
            # update banner must still fire for real backend releases.
            assert is_update_available("v3.62.0", "v3.62.1") is True


# =============================================================================
# Public endpoints (no auth required)
# =============================================================================


class TestRootEndpoint:
    """Tests for GET /api/"""

    @pytest.mark.asyncio
    async def test_root_returns_status(self):
        """Happy path: root endpoint returns running status."""
        from app.routers.system_router import root
        result = await root()
        assert result["status"] == "running"
        assert "version" in result
        assert "message" in result

    @pytest.mark.asyncio
    async def test_root_contains_version_info(self):
        """Happy path: root includes version and latest_version."""
        from app.routers.system_router import root
        result = await root()
        assert "version" in result
        assert "latest_version" in result
        assert "update_available" in result

    @pytest.mark.asyncio
    async def test_root_never_fetches_git_tags_on_the_request_path(self, monkeypatch):
        """Hard refresh metadata must not wait on a remote git network call."""
        from app.routers.system_router import root

        git_fetches = _record_git_fetches(monkeypatch)
        with (
            patch("app.routers.system_router.get_git_version_cached", return_value="v3.4.4"),
            patch("app.routers.system_router.get_latest_git_tag_cached", return_value="v3.4.4"),
        ):
            result = await root()

        assert git_fetches == []
        assert result["version"] == "v3.4.4"
        assert result["latest_version"] == "v3.4.4"


class TestVersionEndpoint:
    """Tests for GET /api/version"""

    @pytest.mark.asyncio
    async def test_version_returns_string(self):
        """Happy path: returns version as string."""
        from app.routers.system_router import get_version
        result = await get_version()
        assert "version" in result
        assert isinstance(result["version"], str)

    def test_health_version_route_returns_json(self):
        """Regression: /api/health/version must be an API route, not SPA fallback HTML."""
        from app.routers import system_router

        app = FastAPI()
        app.include_router(system_router.router)

        with patch("app.routers.system_router.get_git_version_cached", return_value="v-test"):
            response = TestClient(app).get("/api/health/version")

        assert response.status_code == 200
        assert response.headers["content-type"].startswith("application/json")
        assert response.json()["version"] == "v-test"

    def test_health_exposes_single_user_mode(self):
        """The frontend needs this to hide friends/chat/games nav in the
        compiled binary distribution. See
        docs/PRPs/executable-licensing.md's "Product Scope Decision"."""
        from app.routers import system_router

        app = FastAPI()
        app.include_router(system_router.router)

        with patch("app.routers.system_router.get_git_version_cached", return_value="v-test"), \
                patch.object(system_router.settings, "single_user_mode", True):
            response = TestClient(app).get("/api/health")

        assert response.json()["single_user_mode"] is True

    def test_trader_health_includes_starvation_alarm_fields(self):
        """Guard: trader /api/health exposes event-loop lag + per-bot cycle age."""
        from app.routers import system_router

        app = FastAPI()
        app.include_router(system_router.router)
        with patch("app.routers.system_router.get_git_version_cached", return_value="v-test"), \
                patch.object(system_router.settings, "process_role", "trader"):
            body = TestClient(app).get("/api/health").json()
        assert set(body["event_loop_lag"]) >= {"last_s", "max_s", "sustained", "samples"}
        assert isinstance(body["bot_cycles"], dict)

    def test_web_health_does_not_expose_bot_cycles(self):
        """Guard: the public web role must not leak per-bot cycle data."""
        from app.routers import system_router

        app = FastAPI()
        app.include_router(system_router.router)
        with patch("app.routers.system_router.get_git_version_cached", return_value="v-test"), \
                patch.object(system_router.settings, "process_role", "web"):
            body = TestClient(app).get("/api/health").json()
        assert "bot_cycles" not in body and "event_loop_lag" not in body


class TestMarketStreamHealthEndpoint:
    def _app(self):
        from app.auth.dependencies import require_superuser
        from app.routers import system_router

        app = FastAPI()
        app.include_router(system_router.router)
        app.dependency_overrides[require_superuser] = lambda: MagicMock(spec=User, is_superuser=True)
        return app

    def test_requires_superuser_authentication(self):
        from app.routers import system_router

        app = FastAPI()
        app.include_router(system_router.router)

        response = TestClient(app).get("/api/market-stream/health")

        assert response.status_code in (401, 403)

    def test_superuser_reads_trader_published_health_from_redis(self):
        redis = AsyncMock()
        redis.get.return_value = '{"shadow_mode":true,"subscription":{"coverage_pct":100.0},"alerts":[]}'

        with patch("app.routers.system_router.get_redis", new_callable=AsyncMock, return_value=redis):
            response = TestClient(self._app()).get("/api/market-stream/health")

        assert response.status_code == 200
        assert response.json()["subscription"]["coverage_pct"] == 100.0

    def test_missing_health_is_service_unavailable(self):
        redis = AsyncMock()
        redis.get.return_value = None

        with patch("app.routers.system_router.get_redis", new_callable=AsyncMock, return_value=redis):
            response = TestClient(self._app()).get("/api/market-stream/health")

        assert response.status_code == 503


class TestMarketStreamWarmupEndpoint:
    """GET /api/market-stream/warmup: only the warmup section, for the admin card."""

    _app = TestMarketStreamHealthEndpoint._app

    def test_requires_superuser_authentication(self):
        from app.routers import system_router

        app = FastAPI()
        app.include_router(system_router.router)

        assert TestClient(app).get("/api/market-stream/warmup").status_code in (401, 403)

    def test_returns_only_the_published_warmup_progress(self):
        redis = AsyncMock()
        redis.get.return_value = (
            '{"products":{"BTC-USD":{"state":"healthy"}},'
            '"warmup":{"progress_pct":42.5,"complete":false,"eta_seconds":600.0}}'
        )

        with patch("app.routers.system_router.get_redis", new_callable=AsyncMock, return_value=redis):
            response = TestClient(self._app()).get("/api/market-stream/warmup")

        assert response.status_code == 200
        assert response.json() == {"progress_pct": 42.5, "complete": False, "eta_seconds": 600.0}

    def test_trader_without_warmup_telemetry_is_service_unavailable(self):
        redis = AsyncMock()
        redis.get.return_value = '{"products":{}}'

        with patch("app.routers.system_router.get_redis", new_callable=AsyncMock, return_value=redis):
            response = TestClient(self._app()).get("/api/market-stream/warmup")

        assert response.status_code == 503

    def test_missing_health_is_service_unavailable(self):
        redis = AsyncMock()
        redis.get.return_value = None

        with patch("app.routers.system_router.get_redis", new_callable=AsyncMock, return_value=redis):
            response = TestClient(self._app()).get("/api/market-stream/warmup")

        assert response.status_code == 503


class TestBrandEndpoint:
    """Tests for GET /api/brand"""

    @pytest.mark.asyncio
    async def test_brand_returns_config(self):
        """Happy path: returns brand configuration dict."""
        from app.routers.system_router import get_brand_config
        result = await get_brand_config()
        assert isinstance(result, dict)


class TestBrandImageEndpoint:
    """Tests for GET /api/brand/images/{filename}"""

    @pytest.mark.asyncio
    async def test_invalid_filename_returns_400(self):
        """Failure: path traversal in filename returns 400."""
        from fastapi import HTTPException
        from starlette.requests import Request
        from app.routers.system_router import get_brand_image

        with pytest.raises(HTTPException) as exc_info:
            await get_brand_image("../../etc/passwd", Request({"type": "http", "headers": []}))
        assert exc_info.value.status_code == 400

    @pytest.mark.asyncio
    async def test_nonexistent_image_returns_404(self):
        """Failure: non-existent image file returns 404."""
        from fastapi import HTTPException
        from starlette.requests import Request
        from app.routers.system_router import get_brand_image

        with pytest.raises(HTTPException) as exc_info:
            await get_brand_image("nonexistent-image.png", Request({"type": "http", "headers": []}))
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_s3_brand_image_is_returned_with_private_cache_and_etag(self, monkeypatch):
        from app.routers import system_router
        from starlette.requests import Request

        monkeypatch.setattr(
            system_router, "get_brand_image_bytes", lambda _filename: (b"hero", "image/jpeg")
        )

        response = await system_router.get_brand_image(
            "hero.jpg", Request({"type": "http", "headers": []})
        )

        assert response.status_code == 200
        assert response.body == b"hero"
        assert response.headers["cache-control"] == "private, max-age=300"
        assert response.headers["etag"]

    @pytest.mark.asyncio
    async def test_brand_image_honors_matching_etag(self, monkeypatch):
        import hashlib
        from app.routers import system_router
        from starlette.requests import Request

        monkeypatch.setattr(
            system_router, "get_brand_image_bytes", lambda _filename: (b"hero", "image/jpeg")
        )
        etag_hash = hashlib.sha256(b"hero").hexdigest()
        etag = f'"{etag_hash}"'
        request = Request({"type": "http", "headers": [(b"if-none-match", etag.encode())]})

        response = await system_router.get_brand_image("hero.jpg", request)

        assert response.status_code == 304
        assert response.body == b""

    @pytest.mark.asyncio
    async def test_symlink_escaping_images_dir_returns_404(self, tmp_path, monkeypatch):
        """Failure: a symlink inside the images dir pointing outside it must not
        be served, even though its name contains no '..' or '/' to sanitize away."""
        from fastapi import HTTPException
        from app.routers.system_router import get_brand_image

        images_dir = tmp_path / "brand_images"
        images_dir.mkdir()
        outside_dir = tmp_path / "outside"
        outside_dir.mkdir()
        secret = outside_dir / "secret.png"
        secret.write_bytes(b"leaked")
        (images_dir / "escape.png").symlink_to(secret)

        from app.services import brand_service
        monkeypatch.setattr(brand_service, "get_brand_images_dir", lambda: images_dir)

        with pytest.raises(HTTPException) as exc_info:
            from starlette.requests import Request
            await get_brand_image("escape.png", Request({"type": "http", "headers": []}))
        assert exc_info.value.status_code == 404


# =============================================================================
# AI Provider Info
# =============================================================================


class TestAiProviderInfo:
    """Tests for GET /api/ai-providers"""

    @pytest.mark.asyncio
    async def test_returns_provider_dict(self):
        """Happy path: returns dict with provider information."""
        from app.routers.system_router import get_ai_provider_info

        user = MagicMock(spec=User)
        result = await get_ai_provider_info(current_user=user)
        assert "providers" in result
        assert "anthropic" in result["providers"]
        assert "gemini" in result["providers"]
        assert "grok" in result["providers"]
        assert "groq" in result["providers"]
        assert "openai" in result["providers"]

    @pytest.mark.asyncio
    async def test_provider_has_required_fields(self):
        """Edge case: each provider has name, billing_url, has_api_key."""
        from app.routers.system_router import get_ai_provider_info

        user = MagicMock(spec=User)
        result = await get_ai_provider_info(current_user=user)
        for name, provider in result["providers"].items():
            assert "name" in provider, f"Provider {name} missing 'name'"
            assert "billing_url" in provider, f"Provider {name} missing 'billing_url'"
            assert "has_api_key" in provider, f"Provider {name} missing 'has_api_key'"


# =============================================================================
# Changelog endpoint
# =============================================================================


class TestChangelogEndpoint:
    """Tests for GET /api/changelog"""

    @pytest.fixture(autouse=True)
    def git_fetches(self, monkeypatch):
        return _record_git_fetches(monkeypatch)

    @pytest.fixture
    def warm_cache(self, monkeypatch):
        from app.routers import system_router
        monkeypatch.setattr(system_router, "_changelog_cache", {
            "latest_tag": "v1.1.0",
            "versions": [{"version": "v1.1.0", "commits": []}, {"version": "v1.0.0", "commits": []}],
            "current_version": "v1.1.0",
        })

    @pytest.mark.asyncio
    async def test_warm_cache_page_never_fetches_remote(self, warm_cache, git_fetches):
        """Pagination on a warm cache must not run `git fetch` (blocking, network) per request."""
        from app.routers.system_router import get_changelog

        with patch("app.routers.system_router.get_latest_git_tag_cached", return_value="v1.1.0"), \
             patch("app.routers.system_router.build_changelog_cache") as rebuild:
            result = await get_changelog(limit=1, offset=1, refresh=False, current_user=MagicMock(spec=User))

        rebuild.assert_not_called()
        assert git_fetches == []
        assert [v["version"] for v in result["versions"]] == ["v1.0.0"]

    @pytest.mark.asyncio
    async def test_refresh_rebuild_does_not_block_the_event_loop(self, warm_cache):
        """Failure (pre-fix): any user's refresh=true ran the blocking rebuild (git fetch,
        up to 10s) on the event loop, stalling every other request on the web process."""
        import asyncio
        import time
        from app.routers.system_router import get_changelog

        def slow_rebuild():
            time.sleep(0.3)

        ticks = 0

        async def ticker():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.02)
                ticks += 1

        tick_task = asyncio.create_task(ticker())
        try:
            with patch("app.routers.system_router.build_changelog_cache", side_effect=slow_rebuild):
                await get_changelog(limit=5, offset=0, refresh=True, current_user=MagicMock(spec=User))
        finally:
            tick_task.cancel()

        assert ticks >= 5, f"event loop starved during rebuild (only {ticks} ticks)"

    @pytest.mark.asyncio
    async def test_new_local_tag_still_invalidates_cache(self, warm_cache, git_fetches):
        """Edge case: a tag newer than the cached one (deploys fetch tags) triggers a rebuild."""
        from app.routers.system_router import get_changelog

        with patch("app.routers.system_router.get_latest_git_tag_cached", return_value="v1.2.0"), \
             patch("app.routers.system_router.build_changelog_cache") as rebuild:
            await get_changelog(limit=5, offset=0, refresh=False, current_user=MagicMock(spec=User))

        rebuild.assert_called_once()
        assert git_fetches == []

    @pytest.mark.asyncio
    async def test_changelog_returns_structure(self):
        """Happy path: returns pagination structure."""
        from app.routers.system_router import get_changelog

        user = MagicMock(spec=User)
        result = await get_changelog(limit=5, offset=0, refresh=False, current_user=user)
        assert "current_version" in result
        assert "versions" in result
        assert "total_versions" in result
        assert "has_more" in result

    @pytest.mark.asyncio
    async def test_changelog_pagination(self):
        """Edge case: offset and limit work for pagination."""
        from app.routers.system_router import get_changelog

        user = MagicMock(spec=User)
        # Get first 2
        result1 = await get_changelog(limit=2, offset=0, refresh=False, current_user=user)
        # Get next 2
        result2 = await get_changelog(limit=2, offset=2, refresh=False, current_user=user)

        # They should be from the same total
        assert result1["total_versions"] == result2["total_versions"]

    @pytest.mark.asyncio
    async def test_changelog_refresh_rebuilds_cache(self):
        """Edge case: refresh=True rebuilds the cache without error."""
        from app.routers.system_router import get_changelog

        user = MagicMock(spec=User)
        # Should not raise
        result = await get_changelog(limit=5, offset=0, refresh=True, current_user=user)
        assert "versions" in result


class TestChangelogShowsReleaseNotes:
    """The header changelog must show user-facing release notes, never raw git subjects."""

    def test_parse_changelog_markdown(self):
        """Happy path: versions map to joined bullet entries; headers skipped."""
        from app.routers.system_router import parse_changelog_markdown

        text = (
            "# Changelog\n\n"
            "## [v1.1.0] - 2026-09-28\n\n"
            "### Fixed\n\n"
            "- Trading no longer stalls while histories warm up. Preparing\n"
            "  each close repeated the same heavy work for every bot.\n"
            "- Second entry.\n\n"
            "## [v1.0.0] - 2026-09-27\n\n"
            "### Security\n\n"
            "- Anonymous requests now reject malformed products.\n"
        )
        assert parse_changelog_markdown(text) == {
            "v1.1.0": [
                "Trading no longer stalls while histories warm up. Preparing "
                "each close repeated the same heavy work for every bot.",
                "Second entry.",
            ],
            "v1.0.0": ["Anonymous requests now reject malformed products."],
        }

    def test_build_cache_prefers_changelog_over_git_subjects(self, monkeypatch, tmp_path):
        """Happy path: a version with release notes shows them, not git subjects."""
        import subprocess
        from app.routers import system_router

        (tmp_path / "CHANGELOG.md").write_text(
            "# Changelog\n\n## [v1.1.0] - 2026-09-28\n\n### Fixed\n\n"
            "- Friendly note for users.\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(system_router, "get_sorted_tags", lambda: ["v1.1.0", "v1.0.0"])
        monkeypatch.setattr(system_router, "get_git_version", lambda: "v1.1.0")
        monkeypatch.setattr(system_router, "get_repo_root", lambda: tmp_path)

        def fake_run(args, *a, **k):
            if list(args[:2]) == ["git", "fetch"]:
                return subprocess.CompletedProcess(args, 0, "", "")
            return subprocess.CompletedProcess(
                args, 0,
                "tag: v1.1.0|2026-09-28 10:00:00 +0000|raw technical subject\n"
                "tag: v1.0.0|2026-09-27 10:00:00 +0000|older subject\n", "",
            )

        monkeypatch.setattr(system_router.subprocess, "run", fake_run)
        system_router.build_changelog_cache()
        versions = {v["version"]: v["commits"] for v in system_router._changelog_cache["versions"]}
        assert versions["v1.1.0"] == ["Friendly note for users."]
        assert versions["v1.0.0"] == ["older subject"]


# =============================================================================
# Trades endpoint
# =============================================================================


class TestTradesEndpoint:
    """Tests for GET /api/trades"""

    @pytest.mark.asyncio
    async def test_trades_empty_for_new_user(self, db_session):
        """Happy path: new user with no trades returns empty list."""
        from app.routers.system_router import get_trades

        user = User(
            email="trades@example.com",
            hashed_password="hashed",
            is_active=True,
            created_at=utcnow(),
        )
        db_session.add(user)
        await db_session.flush()

        result = await get_trades(limit=100, db=db_session, current_user=user)
        assert result == []


# =============================================================================
# Signals endpoint
# =============================================================================


class TestSignalsEndpoint:
    """Tests for GET /api/signals"""

    @pytest.mark.asyncio
    async def test_signals_empty_for_new_user(self, db_session):
        """Happy path: new user with no signals returns empty list."""
        from app.routers.system_router import get_signals

        user = User(
            email="signals@example.com",
            hashed_password="hashed",
            is_active=True,
            created_at=utcnow(),
        )
        db_session.add(user)
        await db_session.flush()

        result = await get_signals(limit=100, db=db_session, current_user=user)
        assert result == []


# =============================================================================
# Market data endpoint
# =============================================================================


class TestMarketDataEndpoint:
    """Tests for GET /api/market-data"""

    @pytest.mark.asyncio
    async def test_market_data_empty_returns_empty(self, db_session):
        """Happy path: no market data returns empty list."""
        from app.routers.system_router import get_market_data

        user = MagicMock(spec=User)
        result = await get_market_data(hours=24, db=db_session, current_user=user)
        assert result == []

    @pytest.mark.asyncio
    async def test_market_data_returns_recent_data(self, db_session):
        """Happy path: returns market data within the time window."""
        from app.routers.system_router import get_market_data

        # Insert some market data
        md = MarketData(
            timestamp=utcnow() - timedelta(hours=1),
            price=50000.0,
        )
        db_session.add(md)
        await db_session.flush()

        user = MagicMock(spec=User)
        result = await get_market_data(hours=24, db=db_session, current_user=user)
        assert len(result) == 1

    @pytest.mark.asyncio
    async def test_market_data_excludes_old_data(self, db_session):
        """Edge case: data older than the window is excluded."""
        from app.routers.system_router import get_market_data

        old_md = MarketData(
            timestamp=utcnow() - timedelta(hours=48),
            price=45000.0,
        )
        db_session.add(old_md)
        await db_session.flush()

        user = MagicMock(spec=User)
        result = await get_market_data(hours=24, db=db_session, current_user=user)
        assert len(result) == 0


# =============================================================================
# Shutdown management
# =============================================================================


class TestShutdownStatus:
    """Tests for GET /api/system/shutdown-status"""

    @pytest.mark.asyncio
    async def test_returns_status_dict(self):
        """Happy path: returns shutdown manager status."""
        from app.routers.system_router import get_shutdown_status

        user = MagicMock(spec=User)
        result = await get_shutdown_status(current_user=user)
        assert isinstance(result, dict)


class TestCancelShutdown:
    """Tests for POST /api/system/cancel-shutdown"""

    @pytest.mark.asyncio
    async def test_cancel_shutdown(self):
        """Happy path: cancelling shutdown returns success message."""
        from app.routers.system_router import cancel_shutdown

        user = MagicMock(spec=User)
        result = await cancel_shutdown(current_user=user)
        assert "message" in result
        assert "cancelled" in result["message"].lower()


# =============================================================================
# Trading pair monitor
# =============================================================================


class TestPairMonitorStatus:
    """Tests for GET /api/system/pair-monitor/status"""

    @pytest.mark.asyncio
    async def test_no_monitor_returns_503(self):
        """Failure: returns 503 when monitor not initialized."""
        from fastapi import HTTPException
        from app.routers.system_router import get_pair_monitor_status
        import app.routers.system_router as sm

        # Ensure monitor is None
        original = sm._trading_pair_monitor
        sm._trading_pair_monitor = None
        try:
            user = MagicMock(spec=User)
            with pytest.raises(HTTPException) as exc_info:
                await get_pair_monitor_status(current_user=user)
            assert exc_info.value.status_code == 503
        finally:
            sm._trading_pair_monitor = original

    @pytest.mark.asyncio
    async def test_returns_monitor_status(self):
        """Happy path: returns status when monitor is initialized."""
        from app.routers.system_router import get_pair_monitor_status
        import app.routers.system_router as sm

        original = sm._trading_pair_monitor
        mock_monitor = MagicMock()
        mock_monitor.get_status.return_value = {"running": True, "last_check": "2024-01-01"}
        sm._trading_pair_monitor = mock_monitor
        try:
            user = MagicMock(spec=User)
            result = await get_pair_monitor_status(current_user=user)
            assert result["running"] is True
        finally:
            sm._trading_pair_monitor = original


class TestTriggerPairSync:
    """Tests for POST /api/system/pair-monitor/sync"""

    @pytest.mark.asyncio
    async def test_no_monitor_returns_503(self):
        """Failure: returns 503 when monitor not initialized."""
        from fastapi import HTTPException
        from app.routers.system_router import trigger_pair_sync
        import app.routers.system_router as sm

        original = sm._trading_pair_monitor
        sm._trading_pair_monitor = None
        try:
            user = MagicMock(spec=User)
            with pytest.raises(HTTPException) as exc_info:
                await trigger_pair_sync(current_user=user)
            assert exc_info.value.status_code == 503
        finally:
            sm._trading_pair_monitor = original

    @pytest.mark.asyncio
    async def test_trigger_sync_calls_run_once(self):
        """Happy path: triggering sync calls run_once on the monitor."""
        from app.routers.system_router import trigger_pair_sync
        import app.routers.system_router as sm

        original = sm._trading_pair_monitor
        mock_monitor = MagicMock()
        mock_monitor.run_once = AsyncMock(return_value={
            "checked_at": "2024-01-01",
            "bots_checked": 5,
            "pairs_removed": 0,
            "pairs_added": 2,
        })
        sm._trading_pair_monitor = mock_monitor
        try:
            user = MagicMock(spec=User)
            result = await trigger_pair_sync(current_user=user)
            assert result["bots_checked"] == 5
            mock_monitor.run_once.assert_awaited_once()
        finally:
            sm._trading_pair_monitor = original


# =============================================================================
# Monitor start/stop
# =============================================================================


class TestMonitorStartStop:
    """Tests for POST /api/monitor/start and /api/monitor/stop"""

    @pytest.mark.asyncio
    async def test_start_monitor_when_not_running(self):
        """Happy path: starts the monitor."""
        from app.routers.system_router import start_monitor

        mock_monitor = MagicMock()
        mock_monitor.running = False

        user = MagicMock(spec=User)
        result = await start_monitor(price_monitor=mock_monitor, current_user=user)
        mock_monitor.start.assert_called_once()
        assert "started" in result["message"].lower()

    @pytest.mark.asyncio
    async def test_start_monitor_already_running(self):
        """Edge case: returns already running message."""
        from app.routers.system_router import start_monitor

        mock_monitor = MagicMock()
        mock_monitor.running = True

        user = MagicMock(spec=User)
        result = await start_monitor(price_monitor=mock_monitor, current_user=user)
        mock_monitor.start.assert_not_called()
        assert "already running" in result["message"].lower()

    @pytest.mark.asyncio
    async def test_stop_monitor_when_running(self):
        """Happy path: stops the monitor."""
        from app.routers.system_router import stop_monitor

        mock_monitor = MagicMock()
        mock_monitor.running = True
        mock_monitor.stop = AsyncMock()

        user = MagicMock(spec=User)
        result = await stop_monitor(price_monitor=mock_monitor, current_user=user)
        mock_monitor.stop.assert_awaited_once()
        assert "stopped" in result["message"].lower()

    @pytest.mark.asyncio
    async def test_stop_monitor_not_running(self):
        """Edge case: returns not running message."""
        from app.routers.system_router import stop_monitor

        mock_monitor = MagicMock()
        mock_monitor.running = False

        user = MagicMock(spec=User)
        result = await stop_monitor(price_monitor=mock_monitor, current_user=user)
        assert "not running" in result["message"].lower()


# =============================================================================
# set_trading_pair_monitor
# =============================================================================


class TestSetTradingPairMonitor:
    """Tests for set_trading_pair_monitor()"""

    def test_sets_global_monitor(self):
        """Happy path: sets the global monitor reference."""
        from app.routers.system_router import set_trading_pair_monitor
        import app.routers.system_router as sm

        original = sm._trading_pair_monitor
        try:
            mock = MagicMock()
            set_trading_pair_monitor(mock)
            assert sm._trading_pair_monitor is mock
        finally:
            sm._trading_pair_monitor = original


class TestReleaseTagsOnly:
    """Non-release tags (e.g. rust-X.Y.Z strangler releases) sort below every
    vX.Y.Z tag. They must never become the changelog's range boundary or the
    "latest" version (prod: rust-0.1.0 emptied the changelog)."""

    _TAGS = "v3.54.2\nv3.54.1\nv3.10.0\nv0.70.0\nrust-0.1.0\n"

    def _run(self, stdout):
        from types import SimpleNamespace

        def run(args, *a, **k):
            if args[:2] == ["git", "show"]:
                # No stable-channel pointer in these scenarios: the legacy
                # newest-tag behavior under test is the absent-channel case.
                return SimpleNamespace(returncode=128, stdout="", stderr="")
            return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

        return patch("app.routers.system_router.subprocess.run", side_effect=run)

    def test_sorted_tags_are_release_tags_only(self):
        from app.routers.system_router import get_sorted_tags

        with self._run(self._TAGS):
            assert get_sorted_tags() == ["v3.54.2", "v3.54.1", "v3.10.0", "v0.70.0"]

    def test_latest_tag_ignores_non_release_tags(self):
        import app.routers.system_router as sr

        sr._latest_tag_cache, sr._latest_tag_cache_at = None, 0.0
        # This scenario is a pre-channel install: clear any channel state
        # retained by an earlier test in the process (the sticky is
        # per-process by design).
        sr._channel_sticky = None
        with self._run("zz-experiment\n" + self._TAGS):
            assert sr.get_latest_git_tag_cached() == "v3.54.2"
        sr._latest_tag_cache, sr._latest_tag_cache_at = None, 0.0

    def test_no_release_tags_is_empty(self):
        from app.routers.system_router import get_sorted_tags

        with self._run("rust-0.1.0\n"):
            assert get_sorted_tags() == []


class TestReleaseChannel:
    """Stable-channel pointer: deployment/release-channel.json on origin/main.

    The channel names the newest PROMOTED release. Tags above it exist on
    origin (our own deploys need them) but must not be offered as updates
    until the pointer advances. See docs/planning/update-hold/.
    """

    TAGS = ["v5.0.20", "v5.0.19", "v5.0.18"]  # newest first

    @pytest.fixture(autouse=True)
    def _reset_channel_sticky(self):
        import app.routers.system_router as sr

        sr._channel_sticky = None
        yield
        sr._channel_sticky = None

    def test_absent_channel_keeps_newest_tag(self, monkeypatch):
        import app.routers.system_router as sr

        monkeypatch.setattr(sr, "read_release_channel", lambda: ("absent", None))
        assert sr.effective_latest_tag(self.TAGS, "v5.0.19") == "v5.0.20"

    def test_channel_caps_latest_at_promoted_version(self, monkeypatch):
        import app.routers.system_router as sr

        monkeypatch.setattr(sr, "read_release_channel", lambda: ("ok", "v5.0.19"))
        assert sr.effective_latest_tag(self.TAGS, "v5.0.18") == "v5.0.19"

    def test_channel_never_names_an_unfetched_tag(self, monkeypatch):
        import app.routers.system_router as sr

        monkeypatch.setattr(sr, "read_release_channel", lambda: ("ok", "v5.0.21"))
        assert sr.effective_latest_tag(self.TAGS, "v5.0.19") == "v5.0.19"

    def test_channel_skipping_a_held_version_never_offers_it(self, monkeypatch):
        # Regression (external review, Dec 19): the pointer promotes
        # v5.0.21, jumping over v5.0.20, which was HELD and never
        # promoted. An install that has fetched v5.0.20 but not yet
        # v5.0.21 must NOT be offered v5.0.20 — only the exact promoted
        # tag is offerable. (A greatest-at-or-below cap offered it.)
        import app.routers.system_router as sr

        monkeypatch.setattr(sr, "read_release_channel", lambda: ("ok", "v5.0.21"))
        assert sr.effective_latest_tag(self.TAGS, "v5.0.19") == "v5.0.19"

    def test_channel_below_every_local_tag_offers_nothing(self, monkeypatch):
        import app.routers.system_router as sr

        monkeypatch.setattr(sr, "read_release_channel", lambda: ("ok", "v5.0.10"))
        assert sr.effective_latest_tag(self.TAGS, "v5.0.19") == "v5.0.19"

    def test_broken_channel_offers_nothing(self, monkeypatch):
        import app.routers.system_router as sr

        monkeypatch.setattr(sr, "read_release_channel", lambda: ("broken", None))
        assert sr.effective_latest_tag(self.TAGS, "v5.0.19") == "v5.0.19"

    def test_no_tags_returns_current(self):
        import app.routers.system_router as sr

        assert sr.effective_latest_tag([], "v5.0.19") == "v5.0.19"

    def _fake_show(self, monkeypatch, *, returncode=0, stdout="", raises=False):
        import subprocess

        import app.routers.system_router as sr

        def run(args, *a, **k):
            if raises:
                raise OSError("git not available")
            assert args[:2] == ["git", "show"]
            return subprocess.CompletedProcess(args, returncode, stdout, "")

        monkeypatch.setattr(sr.subprocess, "run", run)

    def test_channel_read_missing_ref_is_absent(self, monkeypatch):
        import app.routers.system_router as sr

        self._fake_show(monkeypatch, returncode=128, stdout="")
        assert sr.read_release_channel() == ("absent", None)

    def test_channel_read_spawn_failure_is_absent(self, monkeypatch):
        import app.routers.system_router as sr

        self._fake_show(monkeypatch, raises=True)
        assert sr.read_release_channel() == ("absent", None)

    def test_channel_read_valid_pointer_is_ok(self, monkeypatch):
        import app.routers.system_router as sr

        self._fake_show(monkeypatch, stdout='{"app": "v5.0.19", "installer": "installer-v5.0.18"}')
        assert sr.read_release_channel() == ("ok", "v5.0.19")

    def test_channel_read_malformed_json_is_broken(self, monkeypatch):
        import app.routers.system_router as sr

        self._fake_show(monkeypatch, stdout="not json")
        assert sr.read_release_channel() == ("broken", None)

    def test_channel_read_non_release_app_is_broken(self, monkeypatch):
        import app.routers.system_router as sr

        self._fake_show(monkeypatch, stdout='{"app": "rust-0.9.92"}')
        assert sr.read_release_channel() == ("broken", None)

    def test_channel_read_failure_after_ok_read_retains_promotion(self, monkeypatch):
        # Read-failure policy: once this install has verified the
        # channel, a later git-level failure retains the verified
        # promotion instead of reverting to legacy newest-tag behavior
        # (which could surface a held release).
        import app.routers.system_router as sr

        self._fake_show(monkeypatch, stdout='{"app": "v5.0.19"}')
        assert sr.read_release_channel() == ("ok", "v5.0.19")
        self._fake_show(monkeypatch, returncode=128, stdout="")
        assert sr.read_release_channel() == ("ok", "v5.0.19")

    def test_channel_read_failure_after_broken_read_retains_broken(self, monkeypatch):
        import app.routers.system_router as sr

        self._fake_show(monkeypatch, stdout="not json")
        assert sr.read_release_channel() == ("broken", None)
        self._fake_show(monkeypatch, raises=True)
        assert sr.read_release_channel() == ("broken", None)

    def test_latest_tag_cached_applies_channel_cap(self, monkeypatch):
        import subprocess

        import app.routers.system_router as sr

        def run(args, *a, **k):
            if args[:2] == ["git", "tag"]:
                return subprocess.CompletedProcess(args, 0, "v5.0.20\nv5.0.19\nv5.0.18\n", "")
            if args[:2] == ["git", "show"]:
                return subprocess.CompletedProcess(args, 0, '{"app": "v5.0.19"}', "")
            if args[:2] == ["git", "describe"]:
                return subprocess.CompletedProcess(args, 0, "v5.0.19", "")
            raise AssertionError(f"unexpected git call: {args}")

        monkeypatch.setattr(sr.subprocess, "run", run)
        sr._latest_tag_cache = None
        sr._latest_tag_cache_at = 0.0
        try:
            assert sr.get_latest_git_tag_cached() == "v5.0.19"
        finally:
            sr._latest_tag_cache = None
            sr._latest_tag_cache_at = 0.0
