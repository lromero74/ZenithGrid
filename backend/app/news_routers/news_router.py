"""
Crypto News Router

Fetches and caches crypto news from multiple sources.
Cache behavior:
- Checks for new content every 15 minutes
- Merges new items with existing cache (new items at top)
- Prunes items older than 7 days

News and video sources are dynamically configured in
app/news_data (news_categories.py, news_sources.py, video_sources.py)
and managed via the admin UI (Settings > News Sources).

Sub-routers:
- news_metrics_router: Market sentiment & blockchain metrics endpoints
- news_tts_router: Text-to-speech endpoints
"""

import asyncio
from app.utils.timeutil import utcnow
import json
import logging
from datetime import timedelta
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import desc, literal_column, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import async_session_maker
from app.models import (
    ContentSource, NewsArticle, User, UserContentSeenStatus,
    UserSourceSubscription, VideoArticle,
)
from app.auth.dependencies import get_current_user, require_permission, Perm
from app.news_data import (
    CACHE_FILE,
    NEWS_CACHE_CHECK_MINUTES,
    NEWS_CATEGORIES,
    NEWS_ITEM_MAX_AGE_DAYS,
    NEWS_SOURCES,
    VIDEO_CACHE_CHECK_MINUTES,
    VIDEO_SOURCES,
    ArticleContentResponse,
    NewsResponse,
    VideoResponse,
    load_video_cache,
)
from app.news_routers.news_metrics_router import router as metrics_router
from app.news_routers.news_tts_router import router as tts_router
from app.services.news_service import (
    get_article_page_from_db,
    get_matching_article_ids_from_db,
    get_news_from_db,
    get_seen_content_ids,
)
from app.services.news_fetch_service import (
    cleanup_articles_with_images,
    cleanup_old_videos,
    fetch_all_news,
    fetch_all_videos,
    get_last_news_refresh,
    get_last_video_refresh,
    get_news_sources_from_db,
    get_video_sources_from_db,
)
logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/news", tags=["news"])

# Include sub-routers (metrics + TTS)
router.include_router(metrics_router)
router.include_router(tts_router)


# ============================================================================
# VIDEO DATABASE FUNCTIONS
# ============================================================================


async def get_videos_for_user(
    db: AsyncSession,
    user_id: int,
    category: Optional[str] = None,
) -> List[VideoArticle]:
    """Get videos filtered by user's subscriptions and retention."""

    default_cutoff = utcnow() - timedelta(days=NEWS_ITEM_MAX_AGE_DAYS)

    query = (
        select(VideoArticle, UserSourceSubscription.retention_days)
        .outerjoin(
            ContentSource, VideoArticle.source_id == ContentSource.id
        )
        .outerjoin(
            UserSourceSubscription,
            (UserSourceSubscription.source_id == ContentSource.id)
            & (UserSourceSubscription.user_id == user_id),
        )
        .where(
            (VideoArticle.source_id.is_(None))
            | (
                (ContentSource.is_system.is_(True))
                & (
                    UserSourceSubscription.is_subscribed.is_(None)
                    | UserSourceSubscription.is_subscribed.is_(True)
                )
            )
            | (
                (ContentSource.is_system.is_(False))
                & (UserSourceSubscription.is_subscribed.is_(True))
            )
        )
        .where(VideoArticle.published_at >= default_cutoff)
    )

    if category:
        query = query.where(VideoArticle.category == category)

    # Apply per-user retention filter (PostgreSQL: SQL, SQLite: Python fallback)
    now = utcnow()
    use_sql_retention = db.bind.dialect.name == "postgresql" if db.bind else False

    interval_1day = literal_column("INTERVAL '1 day'")
    if use_sql_retention:
        query = query.where(
            (UserSourceSubscription.retention_days.is_(None))
            | (VideoArticle.published_at >= now - UserSourceSubscription.retention_days * interval_1day)
        )

    query = query.order_by(desc(VideoArticle.published_at))
    result = await db.execute(query)
    rows = result.all()

    if use_sql_retention:
        filtered = [video for video, _retention in rows]
    else:
        filtered = []
        for video, retention_days in rows:
            if retention_days is not None:
                cutoff = now - timedelta(days=retention_days)
                if video.published_at and video.published_at < cutoff:
                    continue
            filtered.append(video)

    return filtered


async def get_videos_from_db_list(
    db: AsyncSession, category: Optional[str] = None
) -> List[VideoArticle]:
    """Legacy: get videos without user filtering (for internal use)."""
    cutoff = utcnow() - timedelta(days=NEWS_ITEM_MAX_AGE_DAYS)
    conditions = [VideoArticle.published_at >= cutoff]
    if category:
        conditions.append(VideoArticle.category == category)

    query = select(VideoArticle)
    for condition in conditions:
        query = query.where(condition)
    query = query.order_by(desc(VideoArticle.published_at))

    result = await db.execute(query)
    return list(result.scalars().all())


def video_to_item(
    video: VideoArticle,
    sources: Optional[Dict[str, Dict]] = None,
    seen_ids: Optional[set] = None,
) -> Dict[str, Any]:
    """Convert a VideoArticle database object to a VideoItem dict for API response."""
    source_map = sources if sources else VIDEO_SOURCES
    return {
        "id": video.id,
        "title": video.title,
        "url": video.url,
        "video_id": video.video_id,
        "source": video.source,
        "source_name": source_map.get(video.source, {}).get("name", video.source),
        "channel_name": video.channel_name,
        "published": video.published_at.isoformat() + "Z" if video.published_at else None,
        "thumbnail": video.thumbnail_url,
        "description": video.description,
        "category": getattr(video, 'category', 'CryptoCurrency'),
        "is_seen": video.id in seen_ids if seen_ids else False,
    }


async def get_videos_from_db(
    category: Optional[str] = None,
    user_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Get videos from database and format for API response."""
    db_sources = await get_video_sources_from_db()
    sources_to_use = db_sources if db_sources else VIDEO_SOURCES

    async with async_session_maker() as db:
        if user_id:
            videos = await get_videos_for_user(
                db, user_id, category=category,
            )
            seen_ids = await get_seen_content_ids(db, user_id, "video")
        else:
            videos = await get_videos_from_db_list(
                db, category=category,
            )
            seen_ids = set()

    video_items = [
        video_to_item(video, sources_to_use, seen_ids) for video in videos
    ]

    sources_list = [
        {
            "id": sid, "name": cfg["name"],
            "website": cfg["website"],
            "description": cfg.get("description", ""),
            "category": cfg.get("category", "CryptoCurrency"),
        }
        for sid, cfg in sources_to_use.items()
    ]

    now = utcnow()
    return {
        "videos": video_items,
        "sources": sources_list,
        "cached_at": now.isoformat() + "Z",
        "cache_expires_at": (
            now + timedelta(minutes=VIDEO_CACHE_CHECK_MINUTES)
        ).isoformat() + "Z",
        "total_items": len(video_items),
    }


# =============================================================================
# News & Video Endpoints
# =============================================================================


def _split_csv(value: Optional[str]) -> Optional[List[str]]:
    """Split a comma-separated query param into a stripped, non-empty list."""
    if not value:
        return None
    items = [v.strip() for v in value.split(",") if v.strip()]
    return items or None


def _parse_category_filter(category: Optional[str], categories: Optional[str]) -> Optional[List[str]]:
    """`categories` (comma-separated) takes precedence over the single `category`."""
    return _split_csv(categories) or ([category] if category else None)


def _validate_seen(seen: Optional[str]) -> None:
    if seen is not None and seen not in ("seen", "unseen", "broken"):
        raise HTTPException(400, "seen must be one of: seen, unseen, broken")


@router.get("/article-page")
async def get_article_page(
    article_id: Optional[int] = None,
    url: Optional[str] = None,
    page_size: int = 50,
    category: Optional[str] = None,
    categories: Optional[str] = None,
    sources: Optional[str] = None,
    seen: Optional[str] = None,
    full_articles_only: bool = False,
    current_user: User = Depends(get_current_user),
):
    """Return which page an article is on under the given filters, looked up
    by `article_id` or `url` (playlist/hover-sync events key by URL, not ID).

    Used to jump to (and scroll to) a specific article from the TTS
    mini-player or playlist hover-sync now that the news list is paginated
    server-side and the browser no longer holds every article in memory.
    """
    if article_id is None and not url:
        raise HTTPException(400, "article_id or url is required")

    page_size = max(1, min(page_size, 200))
    _validate_seen(seen)

    if article_id is None:
        async with async_session_maker() as db:
            result = await db.execute(select(NewsArticle.id).where(NewsArticle.url == url))
            row = result.first()
        if row is None:
            raise HTTPException(404, "Article not found or excluded by current filters")
        article_id = row[0]

    page = await get_article_page_from_db(
        article_id=article_id,
        user_id=current_user.id,
        page_size=page_size,
        categories=_parse_category_filter(category, categories),
        sources=_split_csv(sources),
        seen=seen,
        full_articles_only=full_articles_only,
    )
    if page is None:
        raise HTTPException(404, "Article not found or excluded by current filters")
    return {"page": page}


@router.get("/matching-ids")
async def get_matching_article_ids_endpoint(
    category: Optional[str] = None,
    categories: Optional[str] = None,
    sources: Optional[str] = None,
    seen: Optional[str] = None,
    full_articles_only: bool = False,
    current_user: User = Depends(get_current_user),
):
    """Return EVERY article ID matching the given filters (unpaginated).

    Used by bulk actions ("mark all as seen") that need the whole filtered
    set — IDs only, not full article rows, so this stays cheap regardless
    of how many articles match (a few hundred KB even at 30k+ articles).
    """
    _validate_seen(seen)
    ids = await get_matching_article_ids_from_db(
        user_id=current_user.id,
        categories=_parse_category_filter(category, categories),
        sources=_split_csv(sources),
        seen=seen,
        full_articles_only=full_articles_only,
    )
    return {"ids": ids}


@router.get("/", response_model=NewsResponse)
async def get_news(
    force_refresh: bool = False,
    page: int = 1,
    page_size: int = 50,
    category: Optional[str] = None,
    categories: Optional[str] = None,
    sources: Optional[str] = None,
    seen: Optional[str] = None,
    full_articles_only: bool = False,
    current_user: User = Depends(get_current_user),
):
    """
    Get news from database cache with pagination.

    News is fetched from multiple sources by background service and stored in database.
    Returns immediately from database. Background refresh runs every 30 minutes.
    Use force_refresh=true to trigger immediate refresh (runs in background).

    Filtering (categories/sources/seen/full_articles_only) happens in the
    database query itself, so pagination reflects the filtered result set —
    NOT the full retention window. A page_size of 0 ("return everything,
    filter client-side") is intentionally not supported: for accounts with
    tens of thousands of articles in the retention window, that produced a
    20+ MB response on every page load.

    Args:
        category: filter by a single category (e.g. CryptoCurrency, Technology)
        categories: comma-separated categories; overrides `category` if given
        sources: comma-separated source IDs to include
        seen: "seen", "unseen", "broken", or omit for all
        full_articles_only: exclude sources that block full-article scraping
    """
    if page_size < 1:
        raise HTTPException(400, "page_size must be at least 1")
    page_size = min(page_size, 200)
    page = max(1, page)

    _validate_seen(seen)
    category_list = _parse_category_filter(category, categories)
    source_list = _split_csv(sources)

    if force_refresh:
        logger.info("Force refresh requested - triggering news fetch...")
        asyncio.create_task(fetch_all_news())

    try:
        data = await get_news_from_db(
            page=page, page_size=page_size,
            categories=category_list, sources=source_list, seen=seen,
            full_articles_only=full_articles_only, user_id=current_user.id,
        )
        if data["news"] or data["total_items"] > 0:
            logger.debug(f"Serving page {page} with {len(data['news'])} news articles from database")
            return NewsResponse(**data)
    except Exception as e:
        logger.error(f"Failed to get news from database: {e}")

    if CACHE_FILE.exists():
        try:
            with open(CACHE_FILE, "r") as f:
                stale_cache = json.load(f)
            logger.info("Serving from JSON cache (database empty)")
            return NewsResponse(**stale_cache)
        except Exception as e:
            logger.warning("Stale news JSON cache unreadable: %s", e)

    if not get_last_news_refresh():
        logger.info("No news cache available - triggering initial fetch...")
        asyncio.create_task(fetch_all_news())

    raise HTTPException(status_code=503, detail="News not yet available - please try again shortly")


@router.get("/sources")
async def get_sources(current_user: User = Depends(get_current_user)):
    """Get list of news sources with links (from database)"""
    db_sources = await get_news_sources_from_db()
    sources_to_use = db_sources if db_sources else NEWS_SOURCES
    return {
        "sources": [
            {"id": sid, "name": cfg["name"], "website": cfg["website"], "type": cfg["type"]}
            for sid, cfg in sources_to_use.items()
        ],
        "note": "TikTok is not included as it lacks a public API for content. "
                "These sources provide reliable crypto news via RSS feeds or public APIs."
    }


@router.get("/categories")
async def get_categories(current_user: User = Depends(get_current_user)):
    """Get list of available news categories."""
    return {
        "categories": NEWS_CATEGORIES,
        "default": "CryptoCurrency",
    }


@router.post("/seen")
async def mark_content_seen(
    payload: Dict[str, Any],
    current_user: User = Depends(get_current_user),
):
    """Mark a single article or video as seen/unseen."""
    content_type = payload.get("content_type")
    content_id = payload.get("content_id")
    seen = payload.get("seen", True)

    if content_type not in ("article", "video"):
        raise HTTPException(400, "content_type must be 'article' or 'video'")
    if not isinstance(content_id, int):
        raise HTTPException(400, "content_id must be an integer")

    async with async_session_maker() as db:
        if seen:
            # Check if already exists before inserting (DB-agnostic upsert)
            existing = await db.execute(
                select(UserContentSeenStatus.id).where(
                    UserContentSeenStatus.user_id == current_user.id,
                    UserContentSeenStatus.content_type == content_type,
                    UserContentSeenStatus.content_id == content_id,
                )
            )
            if not existing.scalar():
                db.add(UserContentSeenStatus(
                    user_id=current_user.id,
                    content_type=content_type,
                    content_id=content_id,
                ))
        else:
            from sqlalchemy import delete
            await db.execute(
                delete(UserContentSeenStatus).where(
                    UserContentSeenStatus.user_id == current_user.id,
                    UserContentSeenStatus.content_type == content_type,
                    UserContentSeenStatus.content_id == content_id,
                )
            )
        await db.commit()

    return {"ok": True}


@router.post("/seen/bulk")
async def bulk_mark_content_seen(
    payload: Dict[str, Any],
    current_user: User = Depends(get_current_user),
):
    """Bulk mark articles or videos as seen/unseen."""
    content_type = payload.get("content_type")
    content_ids = payload.get("content_ids", [])
    seen = payload.get("seen", True)

    if content_type not in ("article", "video"):
        raise HTTPException(400, "content_type must be 'article' or 'video'")
    if not isinstance(content_ids, list) or not content_ids:
        raise HTTPException(400, "content_ids must be a non-empty list")

    async with async_session_maker() as db:
        if seen:
            # Find already-seen IDs to avoid duplicates (DB-agnostic)
            existing_result = await db.execute(
                select(UserContentSeenStatus.content_id).where(
                    UserContentSeenStatus.user_id == current_user.id,
                    UserContentSeenStatus.content_type == content_type,
                    UserContentSeenStatus.content_id.in_(content_ids),
                )
            )
            existing_ids = {row[0] for row in existing_result.all()}
            new_records = [
                UserContentSeenStatus(
                    user_id=current_user.id,
                    content_type=content_type,
                    content_id=cid,
                )
                for cid in content_ids if cid not in existing_ids
            ]
            if new_records:
                db.add_all(new_records)
        else:
            from sqlalchemy import delete
            await db.execute(
                delete(UserContentSeenStatus).where(
                    UserContentSeenStatus.user_id == current_user.id,
                    UserContentSeenStatus.content_type == content_type,
                    UserContentSeenStatus.content_id.in_(content_ids),
                )
            )
        await db.commit()

    return {"ok": True, "count": len(content_ids)}


@router.post("/article-issue")
async def mark_article_issue(
    payload: Dict[str, Any],
    current_user: User = Depends(require_permission(Perm.NEWS_WRITE)),
):
    """Flag an article as having a playback/content issue (superuser only)."""
    article_id = payload.get("article_id")
    has_issue = payload.get("has_issue", True)

    if not isinstance(article_id, int):
        raise HTTPException(400, "article_id must be an integer")

    async with async_session_maker() as db:
        await db.execute(
            update(NewsArticle)
            .where(NewsArticle.id == article_id)
            .values(has_issue=bool(has_issue))
        )
        await db.commit()

    return {"ok": True}


@router.get("/image/{article_id}")
async def get_article_image(
    article_id: int,
):
    """
    Serve cached article thumbnail image from filesystem.

    Falls back to re-downloading from the article's original source URL and
    re-caching it if the cached file is missing (e.g. after a host migration
    that didn't carry over the image cache directory). Returns the image with
    7-day cache headers.
    """
    import aiohttp

    from app.services.news_image_cache import NEWS_IMAGES_DIR, download_and_save_image

    async with async_session_maker() as db:
        result = await db.execute(
            select(NewsArticle.cached_thumbnail_path, NewsArticle.original_thumbnail_url)
            .where(NewsArticle.id == article_id)
        )
        row = result.first()

    if not row or (not row[0] and not row[1]):
        raise HTTPException(status_code=404, detail="Image not found")

    cached_path, original_url = row
    filepath = NEWS_IMAGES_DIR / cached_path if cached_path else None
    if filepath and not filepath.resolve().is_relative_to(NEWS_IMAGES_DIR.resolve()):
        raise HTTPException(status_code=400, detail="Invalid image path")

    if not filepath or not filepath.exists():
        if not original_url:
            raise HTTPException(status_code=404, detail="Image file missing")

        async with aiohttp.ClientSession() as session:
            filename = await download_and_save_image(session, original_url, article_id)

        if not filename:
            raise HTTPException(status_code=404, detail="Image file missing and re-download failed")

        async with async_session_maker() as db:
            await db.execute(
                update(NewsArticle)
                .where(NewsArticle.id == article_id)
                .values(cached_thumbnail_path=filename)
            )
            await db.commit()

        filepath = NEWS_IMAGES_DIR / filename

    ext = filepath.suffix.lower()
    mime_map = {".webp": "image/webp", ".jpg": "image/jpeg", ".png": "image/png", ".gif": "image/gif"}
    mime_type = mime_map.get(ext, "image/webp")

    return Response(
        content=filepath.read_bytes(),
        media_type=mime_type,
        headers={
            "Cache-Control": "public, max-age=604800",
            "ETag": f'"{article_id}"',
        },
    )


@router.get("/cache-stats")
async def get_cache_stats(current_user: User = Depends(get_current_user)):
    """Get news cache statistics including database article count."""
    from sqlalchemy import func

    async with async_session_maker() as db:
        result = await db.execute(select(func.count(NewsArticle.id)))
        article_count = result.scalar() or 0

        result = await db.execute(
            select(func.count(NewsArticle.id)).where(
                NewsArticle.cached_thumbnail_path.isnot(None)
            )
        )
        articles_with_images = result.scalar() or 0

    return {
        "database": {
            "article_count": article_count,
            "articles_with_images": articles_with_images,
        },
        "last_refresh": get_last_news_refresh().isoformat() + "Z" if get_last_news_refresh() else None,
        "cache_check_interval_minutes": NEWS_CACHE_CHECK_MINUTES,
        "max_age_days": NEWS_ITEM_MAX_AGE_DAYS,
    }


@router.post("/cleanup")
async def cleanup_cache(current_user: User = Depends(require_permission(Perm.NEWS_WRITE))):
    """Manually trigger cleanup of old news articles and videos."""
    articles_deleted, image_files_deleted = await cleanup_articles_with_images()
    async with async_session_maker() as db:
        videos_deleted = await cleanup_old_videos(db)
    return {
        "articles_deleted": articles_deleted,
        "videos_deleted": videos_deleted,
        "image_files_deleted": image_files_deleted,
        "message": (
            f"Cleaned up {articles_deleted} articles, "
            f"{videos_deleted} videos, and "
            f"{image_files_deleted} image files"
        ),
    }


@router.get("/videos", response_model=VideoResponse)
async def get_videos(
    force_refresh: bool = False,
    category: Optional[str] = Query(None, description="Filter by category (e.g., CryptoCurrency)"),
    current_user: User = Depends(get_current_user),
):
    """
    Get video news from database cache.

    Videos are fetched from YouTube channels by background service and stored in database.
    Returns immediately from database. Background refresh runs every 60 minutes.
    Use force_refresh=true to trigger immediate refresh (runs in background).
    """
    if force_refresh:
        logger.info("Force refresh requested - triggering video fetch...")
        asyncio.create_task(fetch_all_videos())

    try:
        data = await get_videos_from_db(
            category=category, user_id=current_user.id,
        )
        if data["videos"]:
            logger.debug(f"Serving {len(data['videos'])} videos from database")
            return VideoResponse(**data)
    except Exception as e:
        logger.error(f"Failed to get videos from database: {e}")

    cache = load_video_cache()
    if cache and cache.get("videos"):
        logger.info("Serving videos from JSON cache (database empty)")
        return VideoResponse(**cache)

    if not get_last_video_refresh():
        logger.info("No video cache available - triggering initial fetch...")
        asyncio.create_task(fetch_all_videos())

    raise HTTPException(status_code=503, detail="Videos not yet available - please try again shortly")


@router.get("/video-sources")
async def get_video_sources(current_user: User = Depends(get_current_user)):
    """Get list of video sources (YouTube channels) with links (from database)"""
    db_sources = await get_video_sources_from_db()
    sources_to_use = db_sources if db_sources else VIDEO_SOURCES
    return {
        "sources": [
            {
                "id": sid,
                "name": cfg["name"],
                "website": cfg["website"],
                "description": cfg.get("description", ""),
            }
            for sid, cfg in sources_to_use.items()
        ],
        "note": "These are reputable crypto YouTube channels providing educational content, "
                "market analysis, and news coverage."
    }


# =============================================================================
# Article Content Extraction
# =============================================================================


@router.get("/article-content", response_model=ArticleContentResponse)
async def get_article_content(
    url: str,
    current_user: User = Depends(get_current_user),
):
    """Extract article content from a news URL (delegates to service layer)."""
    from app.services.article_content_service import fetch_article_content
    return await fetch_article_content(url, current_user.id)
