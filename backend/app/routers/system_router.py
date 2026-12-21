"""
System and general API routes

Handles system-level endpoints:
- Root/health check
- System status
- AI provider information
- Dashboard statistics
- Monitor control (start/stop)
- Recent trades and signals
- Market data history
"""

import asyncio
import hashlib
import json
import logging
from app.utils.timeutil import utcnow
import re
import subprocess
import time
from datetime import timedelta
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import case, desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.exchange_clients.coinbase_unified_client import CoinbaseClient
from app.config import settings, AI_PROVIDER_BILLING_URLS
from app.database import get_db, get_pool_capacity_snapshot
from app.models import MarketData, Position, Signal, Trade, User
from app.monitor.multi_bot_monitor import MultiBotMonitor
from app.services.coinbase_resolver import resolve_user_coinbase_client
from app.auth.dependencies import get_current_user, require_permission, require_superuser, Perm
from app.performance_metrics import get_performance_snapshot, record_client_timings
from app.market_stream.health import read_published_stream_health
from app.redis_client import get_redis
from app.services.loop_health import health_snapshot as loop_health_snapshot
from app.services.brand_service import get_brand, get_brand_image_bytes
from app.schemas import (
    DashboardStats,
    MarketDataResponse,
    PositionResponse,
    SignalResponse,
    TradeResponse,
)
from app.services import maintenance_window
from app.services.account.account_access import accessible_account_ids as _acc_ids
from app.services.shutdown_manager import shutdown_manager
from app.utils.resource_paths import get_repo_root

logger = logging.getLogger(__name__)

router = APIRouter(tags=["system"])


class ClientPerformancePayload(BaseModel):
    route: str = Field(max_length=80)
    timings: Dict[str, float] = Field(max_length=20)


# Captured once at process start — lets the frontend detect actual restarts
# vs. just a tag push (where the live git version changes but the process hasn't restarted).
_STARTUP_TIME = utcnow().isoformat()

# Short-lived cache for git version — avoids spawning a subprocess on every health/version poll.
_version_cache: Optional[str] = None
_version_cache_at: float = 0.0
_VERSION_TTL = 30.0
_latest_tag_cache: Optional[str] = None
_latest_tag_cache_at: float = 0.0


_RELEASE_TAG = re.compile(r"^v\d+\.\d+\.\d+$")


def release_tags(git_tag_output: str) -> list:
    """App release tags (vX.Y.Z) from `git tag` output, order preserved.

    Other tags share the repo (e.g. rust-X.Y.Z Rust strangler releases) and
    sort below every vX.Y.Z; they are not app versions and must never become
    the changelog range boundary or the "latest" version.
    """
    return [t for t in (line.strip() for line in git_tag_output.splitlines()) if _RELEASE_TAG.match(t)]


def get_git_version() -> str:
    """Get the current git version tag (live query, not cached).

    This allows frontend-only rebuilds (./bot.sh build) to report the
    correct version without requiring a backend restart.
    """
    try:
        result = subprocess.run(
            # Scope to vX.Y.Z release tags: a commit can also carry rust-*
            # and frontend-*-rc.* tags, and plain describe may report one
            # of those as the app version.
            ["git", "describe", "--tags", "--always",
             "--match", "v[0-9]*.[0-9]*.[0-9]*", "--exclude", "*-*"],
            capture_output=True,
            text=True,
            cwd=str(get_repo_root()),
            timeout=5
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except Exception:
        logger.debug("best-effort git query failed", exc_info=True)
    return "dev"


def get_git_version_cached() -> str:
    """Cached wrapper around get_git_version() — TTL 30 seconds."""
    global _version_cache, _version_cache_at
    if _version_cache and (time.time() - _version_cache_at < _VERSION_TTL):
        return _version_cache
    _version_cache = get_git_version()
    _version_cache_at = time.time()
    return _version_cache


# Stable-channel pointer: deployment/release-channel.json, read from the
# fetched origin/main ref (never the checked-out tree — a production
# checkout sits on a release tag whose tree predates the pointer). The
# channel names the newest PROMOTED app release; tags above it exist on
# origin (the project's own deploys need them) but are not offered as
# updates until the pointer advances. See docs/planning/update-hold/.
_RELEASE_CHANNEL_PATH = "deployment/release-channel.json"


# Last channel state this process actually read (ok or broken). Once an
# install has seen the channel, a later git-level read failure retains
# that verified state instead of reverting to legacy newest-tag behavior
# (which could surface a held release); before the first successful read
# there is nothing verified to retain, so the legacy behavior stands.
# See docs/planning/update-hold/DECISIONS.md (read-failure policy).
_channel_sticky: Optional[tuple] = None


def read_release_channel() -> tuple:
    """Read the stable-channel pointer from origin/main.

    Returns (state, app_version): state is "ok" (pointer read, app_version
    is the promoted vX.Y.Z), "broken" (the pointer file was read but is not
    valid — offer nothing), or "absent" (git-level failure — no origin/main
    ref, no pointer at that ref, git unavailable — AND no earlier verified
    state to retain: legacy newest-tag behavior). A git-level failure
    AFTER a successful read returns the retained state instead.
    """
    global _channel_sticky
    try:
        result = subprocess.run(
            ["git", "show", f"origin/main:{_RELEASE_CHANNEL_PATH}"],
            capture_output=True,
            text=True,
            cwd=str(get_repo_root()),
            timeout=5,
        )
    except Exception:
        logger.debug("best-effort git query failed", exc_info=True)
        return _channel_sticky if _channel_sticky is not None else ("absent", None)
    if result.returncode != 0:
        return _channel_sticky if _channel_sticky is not None else ("absent", None)
    try:
        app = json.loads(result.stdout)["app"]
        if not _RELEASE_TAG.match(app):
            raise ValueError(f"channel app is not a release tag: {app!r}")
    except Exception:
        logger.warning("release channel pointer on origin/main is invalid; offering no update")
        _channel_sticky = ("broken", None)
        return _channel_sticky
    _channel_sticky = ("ok", app)
    return _channel_sticky


def effective_latest_tag(tags: list, current_version: str) -> str:
    """Newest tag an install may be offered, after the channel cap.

    ``tags`` is the newest-first release-tag list. With a valid channel,
    ONLY the exact promoted tag may be offered, and only when the install
    has fetched it — a greatest-at-or-below rule would implicitly promote
    every version the pointer skipped over, including a deliberately held
    one. A broken channel, or a promoted tag the install has not fetched,
    offers nothing (the current version).
    """
    if not tags:
        return current_version
    state, channel_app = read_release_channel()
    if state == "absent":
        return tags[0]
    if state == "broken":
        return current_version
    return channel_app if channel_app in tags else current_version


def get_latest_git_tag_cached() -> str:
    """Return the newest locally available tag without fetching the network.

    Request paths use this so they never wait on GitHub; only an explicit
    changelog rebuild (``build_changelog_cache``) fetches tags from origin.
    The result is capped by the stable-channel pointer (see
    ``effective_latest_tag``): a tag that exists but is not yet promoted is
    not reported as the latest version.
    """
    global _latest_tag_cache, _latest_tag_cache_at
    now = time.time()
    if _latest_tag_cache and now - _latest_tag_cache_at < _VERSION_TTL:
        return _latest_tag_cache

    try:
        result = subprocess.run(
            ["git", "tag", "--sort=-version:refname"],
            capture_output=True,
            text=True,
            cwd=str(get_repo_root()),
            timeout=5,
        )
        releases = release_tags(result.stdout) if result.returncode == 0 else []
        _latest_tag_cache = effective_latest_tag(releases, get_git_version_cached())
    except Exception:
        _latest_tag_cache = get_git_version_cached()
    _latest_tag_cache_at = now
    return _latest_tag_cache


def _git_ref_is_ancestor(ancestor: str, descendant: str) -> Optional[bool]:
    """Return whether one git ref is an ancestor of another, or None on error."""
    try:
        result = subprocess.run(
            ["git", "merge-base", "--is-ancestor", ancestor, descendant],
            capture_output=True,
            cwd=str(get_repo_root()),
            timeout=5,
        )
        if result.returncode == 0:
            return True
        if result.returncode == 1:
            return False
    except Exception:
        logger.debug("best-effort git query failed", exc_info=True)
    return None


# TTL cache for backend diff checks, keyed by (current, latest).
_backend_diff_cache: dict = {}


def _backend_diff_nonempty(current: str, latest: str) -> bool:
    """Return whether current..latest touches backend/ or backend-rs/.

    `git diff --quiet` exits 1 when the range differs, 0 when it is empty.
    Any other nonzero exit or exception fails open (True), preserving the
    pre-fix banner verdict when the diff cannot be determined.
    """
    now = time.time()
    cached = _backend_diff_cache.get((current, latest))
    if cached and now - cached[0] < _VERSION_TTL:
        return cached[1]
    try:
        result = subprocess.run(
            ["git", "diff", "--quiet", current, latest, "--", "backend", "backend-rs"],
            capture_output=True,
            cwd=str(get_repo_root()),
            timeout=5,
        )
        nonempty = result.returncode != 0
    except Exception:
        logger.debug("best-effort git query failed", exc_info=True)
        nonempty = True
    _backend_diff_cache[(current, latest)] = (now, nonempty)
    return nonempty


def is_update_available(current_version: str, latest_version: str) -> bool:
    """Return True only when the latest tag is actually ahead of this checkout."""
    if not latest_version or current_version == "dev" or latest_version == current_version:
        return False

    head_behind_latest = _git_ref_is_ancestor("HEAD", latest_version)
    if head_behind_latest is not None:
        if head_behind_latest:
            return _backend_diff_nonempty(current_version, latest_version)
        return False

    latest_behind_head = _git_ref_is_ancestor(latest_version, "HEAD")
    if latest_behind_head is True:
        return False

    # Fallback for non-git environments: preserve the old string comparison.
    return latest_version != current_version


@router.get("/api/system/maintenance-window")
async def get_maintenance_window(current_user: User = Depends(get_current_user)):
    """Whether Coinbase is in an exchange-wide maintenance window.

    Derived from the public product catalog (see
    app.services.maintenance_window); fails open to inactive when the
    catalog is unavailable.
    """
    return await maintenance_window.maintenance_status()


@router.get("/api/health")
@router.get("/api/health/version")
async def health_check():
    """Health check endpoint — returns status, version, and process uptime."""
    payload = {
        "status": "ok",
        "version": get_git_version_cached(),
        "process_role": settings.process_role,
        "single_user_mode": settings.single_user_mode,
        "started_at": _STARTUP_TIME,
    }
    if settings.process_role == "trader":
        # Starvation alarm (trader port is not publicly routed; never expose on web).
        payload.update(loop_health_snapshot())
    return payload


async def _published_stream_health() -> dict:
    """The trader-published stream health, or 503 when it is unavailable."""
    try:
        health = await read_published_stream_health(await get_redis())
    except Exception as exc:
        logger.warning("Published market stream health is unavailable: %s", exc)
        raise HTTPException(status_code=503, detail="Market stream health is unavailable")
    if health is None:
        raise HTTPException(status_code=503, detail="Market stream health is unavailable")
    return health


@router.get("/api/market-stream/health")
async def get_market_stream_health(current_user: User = Depends(require_superuser)):
    """Return the trader-published aggregate stream health to superusers."""
    return await _published_stream_health()


@router.get("/api/market-stream/warmup")
async def get_market_stream_warmup(current_user: User = Depends(require_superuser)):
    """Quote warmup progress (share of required candle history held, and a
    completion estimate) for the admin page; see market_stream/warmup.py."""
    warmup = (await _published_stream_health()).get("warmup")
    if not isinstance(warmup, dict):
        raise HTTPException(status_code=503, detail="Quote warmup progress is unavailable")
    return warmup


@router.get("/api/version")
async def get_version():
    """Get the current application version from git tags"""
    return {"version": get_git_version_cached()}


@router.post("/api/performance/client", status_code=204)
async def submit_client_performance(
    payload: ClientPerformancePayload,
    current_user: User = Depends(get_current_user),
):
    """Accept anonymous aggregate startup timings from an authenticated browser."""
    record_client_timings(payload.route, payload.timings)


@router.get("/api/performance/summary")
async def get_performance_summary(
    current_user: User = Depends(require_superuser),
):
    """Return bounded p50/p95 performance aggregates to superusers."""
    return get_performance_snapshot()


@router.get("/api/performance/capacity")
async def get_performance_capacity(
    current_user: User = Depends(require_superuser),
):
    """Return DB pool and resource-plan capacity guard data to superusers."""
    return get_pool_capacity_snapshot()


def get_sorted_tags() -> list:
    """Get all git tags sorted by version (newest first)"""
    try:
        result = subprocess.run(
            ["git", "tag", "--sort=-version:refname"],
            capture_output=True,
            text=True,
            cwd=str(get_repo_root()),
            timeout=5
        )
        if result.returncode == 0:
            return release_tags(result.stdout)
    except Exception:
        logger.debug("best-effort git query failed", exc_info=True)
    return []


# Cache for changelog data - invalidated when latest tag changes
_changelog_cache: dict = {
    "latest_tag": None,
    "versions": [],  # All versions with commits and dates
    "current_version": None,
}

_CHANGELOG_VERSION_RE = re.compile(r"^##\s+\[?(v[\d.]+)\]?(?:\s+-\s+.*)?$")


def parse_changelog_markdown(text: str) -> dict[str, list[str]]:
    """Parse Keep-a-Changelog markdown into {version: [entry, ...]}.

    Only bullet entries are kept (`###` subsection headers are skipped and
    indented continuation lines are joined to their bullet), so the result
    is plain user-facing language for the header changelog UI.
    """
    entries: dict[str, list[str]] = {}
    current: str | None = None
    current_items: list[str] = []
    current_item: list[str] | None = None

    def flush_item() -> None:
        nonlocal current_item
        if current is not None and current_item:
            current_items.append(" ".join(current_item))
        current_item = None

    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        match = _CHANGELOG_VERSION_RE.match(line)
        if match:
            flush_item()
            if current is not None:
                entries[current] = current_items
            current = match.group(1)
            current_items = []
            continue
        if current is None:
            continue
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            flush_item()
            continue
        if stripped.startswith(("- ", "* ")):
            flush_item()
            current_item = [stripped[2:].strip()]
        elif line[:1].isspace() and current_item is not None:
            current_item.append(stripped)
        else:
            flush_item()
    flush_item()
    if current is not None:
        entries[current] = current_items
    return entries


def build_changelog_cache() -> None:
    """Build the full changelog cache. Called at startup and when cache is invalid."""
    global _changelog_cache
    repo_root = str(get_repo_root())

    # Fetch latest tags from origin (only done when rebuilding cache). The
    # explicit main refspec keeps origin/main fresh alongside the tags:
    # `git fetch --tags` alone never advances origin/main, and the
    # stable-channel pointer is read from that ref.
    try:
        subprocess.run(
            ["git", "fetch", "--tags", "--quiet", "origin",
             "+refs/heads/main:refs/remotes/origin/main"],
            capture_output=True,
            cwd=repo_root,
            timeout=10
        )
    except Exception:
        logger.debug("best-effort git query failed", exc_info=True)

    tags = get_sorted_tags()
    current_version = get_git_version()

    if len(tags) < 2:
        _changelog_cache = {
            "latest_tag": effective_latest_tag(tags, current_version) if tags else None,
            "versions": [],
            "current_version": current_version
        }
        return

    versions = []

    # Single git log call for ALL commits with tag decorations and dates.
    # This replaces the previous O(T) subprocess loop (2 calls per tag) with 1 call.
    # Log is newest-to-oldest; we accumulate commits per tag and finalize when
    # the next tag is found.
    oldest_tag = tags[-1]
    try:
        result = subprocess.run(
            ["git", "log", "--format=%D|%ai|%s", f"{oldest_tag}..{tags[0]}",
             "--decorate=short", "--decorate-refs=refs/tags/"],
            capture_output=True, text=True, cwd=repo_root, timeout=30
        )
        if result.returncode == 0 and result.stdout.strip():
            tag_set = set(tags)
            current_tag_idx = 0
            current_tag = None
            current_date = ""
            current_commits = []
            seen = set()

            def _is_merge(subj):
                return subj.startswith("Merge ") and "/" in subj.split(":")[0]

            for line in result.stdout.strip().split('\n'):
                parts = line.split('|', 2)
                if len(parts) < 3:
                    continue
                decoration, date_str, subject = parts[0].strip(), parts[1].strip(), parts[2].strip()

                # Check if this commit is tagged
                found_tag = None
                if decoration:
                    for deco_part in decoration.split(','):
                        deco_part = deco_part.strip().replace('tag: ', '')
                        if deco_part in tag_set:
                            found_tag = deco_part
                            break

                if found_tag and found_tag == tags[current_tag_idx]:
                    # Finalize the PREVIOUS tag's version (if any)
                    if current_tag is not None:
                        versions.append({
                            "version": current_tag,
                            "date": current_date,
                            "commits": current_commits,
                            "is_installed": current_tag == current_version,
                        })

                    # Start accumulating for this tag
                    current_tag = found_tag
                    current_date = date_str[:16]
                    current_tag_idx += 1
                    current_commits = []
                    seen = set()

                    # Include the tagged commit's subject
                    if subject and subject not in seen and not _is_merge(subject):
                        seen.add(subject)
                        current_commits.append(subject)

                    if current_tag_idx >= len(tags):
                        break
                else:
                    if not subject or _is_merge(subject) or subject in seen:
                        continue
                    seen.add(subject)
                    current_commits.append(subject)

            # Finalize the last tag
            if current_tag is not None:
                versions.append({
                    "version": current_tag,
                    "date": current_date,
                    "commits": current_commits,
                    "is_installed": current_tag == current_version,
                })
    except Exception:
        # Fallback: build versions with empty commits if single-log approach fails
        for i in range(len(tags) - 1):
            versions.append({
                "version": tags[i], "date": "", "commits": [],
                "is_installed": tags[i] == current_version,
            })

    # Prefer the user-facing CHANGELOG.md entries over raw git subjects for
    # the header changelog UI: commit messages are internal, release notes
    # are written for users. Versions missing from CHANGELOG keep git subjects.
    try:
        changelog_text = (get_repo_root() / "CHANGELOG.md").read_text(encoding="utf-8")
        notes = parse_changelog_markdown(changelog_text)
        for version in versions:
            if notes.get(version["version"]):
                version["commits"] = notes[version["version"]]
    except Exception:
        logger.debug("CHANGELOG.md unavailable for changelog cache", exc_info=True)

    _changelog_cache = {
        "latest_tag": effective_latest_tag(tags, current_version) if tags else None,
        "versions": versions,
        "current_version": current_version
    }


@router.get("/api/changelog")
async def get_changelog(
    limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0),
    refresh: bool = False, current_user: User = Depends(get_current_user)
):
    """
    Get changelog showing commits between version tags.
    Similar to 'python3 update.py --changelog' output.
    Supports pagination with limit and offset.
    Uses caching - rebuilds cache only on first call, when refresh=true, or when new tags detected.
    """
    # Check if cache needs rebuilding
    needs_rebuild = not _changelog_cache["versions"] or refresh

    # Auto-invalidate cache if new tags are available. Local tags only: deploys fetch
    # tags on the host, and a per-page `git fetch` blocks the event loop on GitHub.
    if not needs_rebuild:
        actual_latest = get_latest_git_tag_cached()
        cached_latest = _changelog_cache["latest_tag"]
        if actual_latest != cached_latest:
            logger.info(f"New tag detected: {actual_latest} (cached: {cached_latest}), rebuilding changelog cache")
            needs_rebuild = True

    if needs_rebuild:
        # Blocking git fetch/log (up to ~10s) — keep it off the event loop.
        await asyncio.to_thread(build_changelog_cache)

    current_version = get_git_version()
    latest_tag = _changelog_cache["latest_tag"]
    all_versions = _changelog_cache["versions"]
    total_versions = len(all_versions)

    if total_versions == 0:
        return {
            "current_version": current_version,
            "latest_version": latest_tag or current_version,
            "versions": [],
            "total_versions": 0,
            "has_more": False
        }

    # Apply pagination
    start_idx = offset
    end_idx = min(offset + limit, total_versions)
    paginated_versions = all_versions[start_idx:end_idx]

    # Update is_installed flag based on current version (might change after update)
    for v in paginated_versions:
        v["is_installed"] = v["version"] == current_version

    return {
        "current_version": current_version,
        "latest_version": latest_tag or current_version,
        "update_available": is_update_available(current_version, latest_tag or current_version),
        "versions": paginated_versions,
        "total_versions": total_versions,
        "has_more": end_idx < total_versions
    }


async def get_coinbase(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> CoinbaseClient:
    """Coinbase client for the user's active real CEX account (own or shared).

    Shared memberships included: status/dashboard are read-only surfaces.
    Paper accounts excluded (no real API credentials — previously a default
    paper account shadowed the real one here and 503'd).
    """
    return await resolve_user_coinbase_client(db, current_user.id, include_shared=True)


def get_price_monitor() -> MultiBotMonitor:
    """Get price monitor - will be overridden in main.py"""
    raise NotImplementedError("Must override price_monitor dependency")


@router.get("/api/")
async def root():
    current_version = get_git_version_cached()
    latest_version = get_latest_git_tag_cached()
    brand = get_brand()
    return {
        "message": f"{brand['shortName']} Trading API",
        "status": "running",
        "version": current_version,
        "latest_version": latest_version,
        "update_available": is_update_available(current_version, latest_version),
        "startup_time": _STARTUP_TIME,
    }


@router.get("/api/brand")
async def get_brand_config():
    """Get active brand configuration. Public endpoint (needed before login)."""
    return get_brand()


@router.get("/api/brand/images/{filename}")
async def get_brand_image(filename: str, request: Request):
    """Serve a brand image. Public endpoint (needed for login page)."""
    # Reject filenames with traversal characters outright (clearer 400 for the
    # common attack shape) before the resolve-and-contain check below, which
    # also catches subtler escapes (e.g. a symlink inside images_dir pointing
    # outside it) that don't contain "/", "\", or "..".
    safe_name = filename.replace("/", "").replace("\\", "").replace("..", "")
    if not safe_name or safe_name != filename:
        raise HTTPException(status_code=400, detail="Invalid filename")

    try:
        image = get_brand_image_bytes(safe_name)
    except RuntimeError as exc:
        logger.error("Brand image storage is unavailable")
        raise HTTPException(status_code=503, detail="Brand image unavailable") from exc
    if image is None:
        raise HTTPException(status_code=404, detail="Image not found")

    image_bytes, media_type = image
    etag = f'"{hashlib.sha256(image_bytes).hexdigest()}"'
    headers = {
        "Cache-Control": "private, max-age=300",
        "ETag": etag,
        "X-Content-Type-Options": "nosniff",
    }
    supplied_etags = {tag.strip() for tag in request.headers.get("if-none-match", "").split(",")}
    if "*" in supplied_etags or etag in supplied_etags:
        return Response(status_code=304, headers=headers)
    return Response(content=image_bytes, media_type=media_type, headers=headers)


@router.get("/api/ai-providers")
async def get_ai_provider_info(current_user: User = Depends(get_current_user)):
    """Get information about AI providers and their billing URLs"""
    return {
        "providers": {
            "anthropic": {
                "name": "Anthropic (Claude)",
                "billing_url": AI_PROVIDER_BILLING_URLS["claude"],
                "has_api_key": bool(settings.anthropic_api_key),
            },
            "gemini": {
                "name": "Google Gemini",
                "billing_url": AI_PROVIDER_BILLING_URLS["gemini"],
                "has_api_key": bool(settings.gemini_api_key),
            },
            "grok": {
                "name": "xAI (Grok)",
                "billing_url": AI_PROVIDER_BILLING_URLS["grok"],
                "has_api_key": bool(settings.grok_api_key),
            },
            "groq": {
                "name": "Groq (Llama 3.1 70B)",
                "billing_url": AI_PROVIDER_BILLING_URLS["groq"],
                "has_api_key": bool(settings.groq_api_key),
                "free_tier": "14,400 RPD",
            },
            "openai": {
                "name": "OpenAI (GPT)",
                "billing_url": AI_PROVIDER_BILLING_URLS["openai"],
                "has_api_key": bool(settings.openai_api_key),
            },
        }
    }


@router.get("/api/status")
async def get_status(
    coinbase: CoinbaseClient = Depends(get_coinbase), price_monitor: MultiBotMonitor = Depends(get_price_monitor),
    current_user: User = Depends(get_current_user)
):
    """Get overall system status"""
    try:
        connection_ok = await coinbase.test_connection()
        monitor_status = await price_monitor.get_status()

        return {"api_connected": connection_ok, "monitor": monitor_status, "timestamp": utcnow().isoformat()}
    except Exception:
        logger.exception("Unhandled error — returning 500")
        raise HTTPException(status_code=500, detail="An internal error occurred")


@router.get("/api/dashboard", response_model=DashboardStats)
async def get_dashboard(
    db: AsyncSession = Depends(get_db),
    coinbase: CoinbaseClient = Depends(get_coinbase),
    price_monitor: MultiBotMonitor = Depends(get_price_monitor),
    current_user: User = Depends(get_current_user),
):
    """Get dashboard statistics"""
    try:
        # Get all account IDs accessible to this user (owned + shared)
        user_account_ids = await _acc_ids(db, current_user.id)

        # Get current position (scoped to user)
        current_position = None
        query = select(Position).where(
            Position.status == "open",
            Position.account_id.in_(user_account_ids) if user_account_ids else Position.id < 0,
        ).order_by(desc(Position.opened_at))
        result = await db.execute(query)
        pos = result.scalars().first()

        if pos:
            # Count trades for this position
            trade_count_query = select(func.count(Trade.id)).where(Trade.position_id == pos.id)
            trade_count_result = await db.execute(trade_count_query)
            trade_count = trade_count_result.scalar()

            current_position = PositionResponse.model_validate(pos)
            current_position.trade_count = trade_count

        # Total positions (scoped to user)
        total_positions_query = select(func.count(Position.id)).where(
            Position.account_id.in_(user_account_ids) if user_account_ids else Position.id < 0,
        )
        total_positions_result = await db.execute(total_positions_query)
        total_positions = total_positions_result.scalar() or 0

        # Total profit (closed positions only, scoped to user)
        profit_query = select(func.sum(Position.profit_btc)).where(
            Position.status == "closed",
            Position.account_id.in_(user_account_ids) if user_account_ids else Position.id < 0,
        )
        profit_result = await db.execute(profit_query)
        total_profit_btc = profit_result.scalar() or 0.0

        # Win rate via SQL aggregation — exclude manual closes (user intervention)
        win_rate_query = select(
            func.count(Position.id),
            func.count(case((Position.profit_btc > 0, 1))),
        ).where(
            Position.status == "closed",
            Position.account_id.in_(user_account_ids) if user_account_ids else Position.id < 0,
            or_(Position.exit_reason.is_(None), Position.exit_reason != "manual"),
        )
        wr_result = await db.execute(win_rate_query)
        total_closed, win_count = wr_result.one()
        win_rate = (win_count / total_closed * 100) if total_closed > 0 else 0.0

        # Current price
        current_price = await coinbase.get_current_price()

        # Balances
        btc_balance = await coinbase.get_btc_balance()
        eth_balance = await coinbase.get_eth_balance()

        # Monitor status
        monitor_status = await price_monitor.get_status()

        return DashboardStats(
            current_position=current_position,
            total_positions=total_positions,
            total_profit_btc=total_profit_btc,
            win_rate=win_rate,
            current_price=current_price,
            btc_balance=btc_balance,
            eth_balance=eth_balance,
            monitor_running=monitor_status["running"],
        )

    except Exception:
        logger.exception("Unhandled error — returning 500")
        raise HTTPException(status_code=500, detail="An internal error occurred")


@router.post("/api/monitor/start")
async def start_monitor(
    price_monitor: MultiBotMonitor = Depends(get_price_monitor),
    current_user: User = Depends(require_permission(Perm.SYSTEM_RESTART))
):
    """Start the price monitor (admin only)"""
    if not price_monitor.running:
        price_monitor.start()
        return {"message": "Monitor started"}
    return {"message": "Monitor already running"}


@router.post("/api/monitor/stop")
async def stop_monitor(
    price_monitor: MultiBotMonitor = Depends(get_price_monitor),
    current_user: User = Depends(require_permission(Perm.SYSTEM_RESTART))
):
    """Stop the price monitor (admin only)"""
    if price_monitor.running:
        await price_monitor.stop()
        return {"message": "Monitor stopped"}
    return {"message": "Monitor not running"}


@router.get("/api/trades", response_model=List[TradeResponse])
async def get_trades(
    limit: int = Query(100, ge=1, le=1000),
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)
):
    """Get recent trades (scoped to the user's accessible accounts — owned or shared)."""
    # Owned + shared accounts, matching the rest of the app's scoping helper.
    user_account_ids = await _acc_ids(db, current_user.id)

    # Get position IDs for those accounts
    user_position_ids_q = select(Position.id).where(
        Position.account_id.in_(user_account_ids) if user_account_ids else Position.id < 0,
    )

    query = select(Trade).where(
        Trade.position_id.in_(user_position_ids_q)
    ).order_by(desc(Trade.timestamp)).limit(limit)
    result = await db.execute(query)
    trades = result.scalars().all()

    return [TradeResponse.model_validate(t) for t in trades]


@router.get("/api/signals", response_model=List[SignalResponse])
async def get_signals(
    limit: int = Query(100, ge=1, le=1000),
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)
):
    """Get recent signals (scoped to the user's accessible accounts — owned or shared)."""
    user_account_ids = await _acc_ids(db, current_user.id)

    # Get position IDs for those accounts
    user_position_ids_q = select(Position.id).where(
        Position.account_id.in_(user_account_ids) if user_account_ids else Position.id < 0,
    )

    query = select(Signal).where(
        Signal.position_id.in_(user_position_ids_q)
    ).order_by(desc(Signal.timestamp)).limit(limit)
    result = await db.execute(query)
    signals = result.scalars().all()

    return [SignalResponse.model_validate(s) for s in signals]


@router.get("/api/market-data", response_model=List[MarketDataResponse])
async def get_market_data(
    hours: int = 24, db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Get market data for charting (global — price/indicator data is not user-specific)"""
    start_time = utcnow() - timedelta(hours=hours)
    query = select(MarketData).where(MarketData.timestamp >= start_time).order_by(MarketData.timestamp)
    result = await db.execute(query)
    data = result.scalars().all()

    return [MarketDataResponse.model_validate(d) for d in data]


# === Graceful Shutdown Endpoints ===

@router.get("/api/system/shutdown-status")
async def get_shutdown_status(current_user: User = Depends(get_current_user)):
    """Get current shutdown manager status"""
    return shutdown_manager.get_status()


@router.post("/api/system/prepare-shutdown")
async def prepare_shutdown(timeout: int = 60, current_user: User = Depends(require_permission(Perm.SYSTEM_SHUTDOWN))):
    """
    Prepare for graceful shutdown.

    This endpoint:
    1. Prevents new orders from being placed
    2. Waits for any in-flight orders to complete (up to timeout seconds)
    3. Returns when safe to stop the service

    Args:
        timeout: Maximum seconds to wait for in-flight orders (default: 60)

    Returns:
        - ready: True if safe to shutdown
        - in_flight_count: Orders still executing (if not ready)
        - waited_seconds: How long we waited
        - message: Human-readable status

    Usage from shell:
        curl -X POST http://localhost:8100/api/system/prepare-shutdown?timeout=60
    """
    logger.info(f"Prepare-shutdown requested with timeout={timeout}s")
    result = await shutdown_manager.prepare_shutdown(timeout=float(timeout))
    return result


@router.post("/api/system/cancel-shutdown")
async def cancel_shutdown(current_user: User = Depends(require_permission(Perm.SYSTEM_SHUTDOWN))):
    """
    Cancel a pending shutdown request.

    This allows new orders to be placed again.
    """
    await shutdown_manager.cancel_shutdown()
    return {"message": "Shutdown cancelled", "status": shutdown_manager.get_status()}


# === Trading Pair Monitor Endpoints ===

# Reference to the trading pair monitor (set from main.py)
_trading_pair_monitor = None


def set_trading_pair_monitor(monitor):
    """Called from main.py to inject the trading pair monitor instance"""
    global _trading_pair_monitor
    _trading_pair_monitor = monitor


@router.get("/api/system/pair-monitor/status")
async def get_pair_monitor_status(current_user: User = Depends(require_permission(Perm.SYSTEM_MONITOR))):
    """Get status of the trading pair monitor"""
    if not _trading_pair_monitor:
        raise HTTPException(status_code=503, detail="Trading pair monitor not initialized")
    return _trading_pair_monitor.get_status()


@router.post("/api/system/pair-monitor/sync")
async def trigger_pair_sync(current_user: User = Depends(require_permission(Perm.SYSTEM_RESTART))):
    """
    Manually trigger a trading pair sync.

    This will:
    1. Fetch all available products from Coinbase
    2. Remove delisted pairs from all bots
    3. Add newly listed pairs to bots with auto_add_new_pairs enabled

    Returns:
        - checked_at: Timestamp of the check
        - bots_checked: Number of bots checked
        - pairs_removed: Total pairs removed
        - pairs_added: Total pairs added
        - affected_bots: List of bots that were modified
        - new_pairs_available: New pairs that exist but aren't in any bot
        - errors: Any errors encountered
    """
    if not _trading_pair_monitor:
        raise HTTPException(status_code=503, detail="Trading pair monitor not initialized")

    logger.info("Manual pair sync triggered via API")
    result = await _trading_pair_monitor.run_once()
    return result
