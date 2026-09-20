"""
News Service — business logic for news article queries and response assembly.

Extracted from news_router.py. Contains:
- Database query functions for articles and sources
- Article-to-response-dict transformation
- Paginated response assembly
"""

import logging
from app.utils.timeutil import utcnow
import math
from datetime import timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import desc, func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import async_session_maker
from app.models import (
    ContentSource, NewsArticle, UserContentSeenStatus, UserSourceSubscription,
)
from app.news_data import (
    NEWS_CACHE_CHECK_MINUTES,
    NEWS_ITEM_MAX_AGE_DAYS,
    NEWS_SOURCES,
)

logger = logging.getLogger(__name__)


# =============================================================================
# Source queries
# =============================================================================


async def get_all_sources_from_db() -> Dict[str, List[Dict]]:
    """Get all enabled sources from database for API responses."""
    async with async_session_maker() as db:
        result = await db.execute(
            select(ContentSource).where(ContentSource.is_enabled.is_(True))
        )
        sources = result.scalars().all()

    news_sources = []
    video_sources = []

    for s in sources:
        if s.type == "news":
            news_sources.append({
                "id": s.source_key,
                "name": s.name,
                "website": s.website,
                "type": "reddit" if "reddit" in s.source_key else "rss",
            })
        elif s.type == "video":
            video_sources.append({
                "id": s.source_key,
                "name": s.name,
                "website": s.website,
                "description": s.description,
            })

    return {"news": news_sources, "video": video_sources}


# =============================================================================
# Article queries
# =============================================================================


def _apply_news_filters(
    query,
    *,
    categories: Optional[List[str]] = None,
    sources: Optional[List[str]] = None,
    seen: Optional[str] = None,
    excluded_sources: Optional[List[str]] = None,
    user_id: Optional[int] = None,
):
    """Apply the shared category/source/seen/full-article filters to a
    NewsArticle query. Shared by get_articles_for_user and
    get_articles_from_db so pagination + filtering happen in ONE SQL query
    instead of fetching everything and filtering in Python (the latter
    defeats pagination entirely — see the page_size=0 regression this
    replaced: a 20.8MB payload for one News-page load).
    """
    if categories:
        query = query.where(NewsArticle.category.in_(categories))
    if sources:
        query = query.where(NewsArticle.source.in_(sources))
    if excluded_sources:
        query = query.where(NewsArticle.source.notin_(excluded_sources))
    if seen == "broken":
        query = query.where(NewsArticle.has_issue.is_(True))
    elif seen in ("seen", "unseen") and user_id is not None:
        seen_subquery = select(UserContentSeenStatus.content_id).where(
            UserContentSeenStatus.user_id == user_id,
            UserContentSeenStatus.content_type == "article",
        )
        if seen == "seen":
            query = query.where(NewsArticle.id.in_(seen_subquery))
        else:
            query = query.where(NewsArticle.id.notin_(seen_subquery))
    return query


def _build_user_articles_query(
    user_id: int,
    categories: Optional[List[str]] = None,
    sources: Optional[List[str]] = None,
    seen: Optional[str] = None,
    excluded_sources: Optional[List[str]] = None,
):
    """Build the filtered-but-unordered, unpaginated article query for a user.

    Single source of truth for "which articles is this user allowed to see,
    under these filters" — shared by get_articles_for_user (listing) and
    get_article_page_number (locating which page a specific article falls
    on). They must never diverge, or "jump to article" could compute a page
    number that doesn't actually contain the article once fetched.
    """
    default_cutoff = utcnow() - timedelta(days=NEWS_ITEM_MAX_AGE_DAYS)

    query = (
        select(NewsArticle, UserSourceSubscription.retention_days)
        .outerjoin(
            ContentSource, NewsArticle.source_id == ContentSource.id
        )
        .outerjoin(
            UserSourceSubscription,
            (UserSourceSubscription.source_id == ContentSource.id)
            & (UserSourceSubscription.user_id == user_id),
        )
        .where(
            (NewsArticle.source_id.is_(None))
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
        .where(NewsArticle.published_at >= default_cutoff)
    )

    return _apply_news_filters(
        query, categories=categories, sources=sources, seen=seen,
        excluded_sources=excluded_sources, user_id=user_id,
    )


async def get_articles_for_user(
    db: AsyncSession,
    user_id: int,
    page: int = 1,
    page_size: int = 50,
    categories: Optional[List[str]] = None,
    sources: Optional[List[str]] = None,
    seen: Optional[str] = None,
    excluded_sources: Optional[List[str]] = None,
) -> tuple[List[NewsArticle], int]:
    """Get paginated news articles filtered by user's subscriptions and retention.

    - System sources: shown unless user explicitly unsubscribed
    - Custom sources: shown only if user is subscribed
    - Per-user retention_days: applied post-query in Python for DB portability
    - user_category override applied in response layer, not here
    - categories/sources/seen/excluded_sources are applied in SQL so
      pagination reflects the filtered set, not the whole table
    """
    query = _build_user_articles_query(
        user_id, categories=categories, sources=sources, seen=seen,
        excluded_sources=excluded_sources,
    )

    now = utcnow()
    use_sql_retention = db.bind.dialect.name == "postgresql" if db.bind else False

    interval_1day = literal_column("INTERVAL '1 day'")
    if use_sql_retention:
        query = query.where(
            (UserSourceSubscription.retention_days.is_(None))
            | (NewsArticle.published_at >= now - UserSourceSubscription.retention_days * interval_1day)
        )

    # Secondary sort key: published_at alone doesn't break ties deterministically,
    # which get_article_page_number's rank computation depends on.
    query = query.order_by(desc(NewsArticle.published_at), desc(NewsArticle.id))

    if use_sql_retention:
        count_query = select(func.count()).select_from(query.subquery())
        count_result = await db.execute(count_query)
        total_count = count_result.scalar() or 0

        if page_size > 0:
            offset = (page - 1) * page_size
            query = query.offset(offset).limit(page_size)
        result = await db.execute(query)
        filtered = [article for article, _retention in result.all()]
    else:
        result = await db.execute(query)
        filtered = []
        for article, retention_days in result.all():
            if retention_days is not None:
                cutoff = now - timedelta(days=retention_days)
                if article.published_at and article.published_at < cutoff:
                    continue
            filtered.append(article)
        total_count = len(filtered)
        if page_size > 0:
            start = (page - 1) * page_size
            filtered = filtered[start:start + page_size]

    return filtered, total_count


async def get_article_page_number(
    db: AsyncSession,
    user_id: int,
    article_id: int,
    page_size: int = 50,
    categories: Optional[List[str]] = None,
    sources: Optional[List[str]] = None,
    seen: Optional[str] = None,
    excluded_sources: Optional[List[str]] = None,
) -> Optional[int]:
    """Return the 1-indexed page containing `article_id` under these filters,
    or None if the article doesn't exist or is excluded by the current
    filters (e.g. it's in a category the user just deselected).

    Lets the frontend jump to (and scroll to) a specific article — e.g. from
    the TTS mini-player or playlist hover-sync — without keeping every
    filtered article in memory just to compute its page, which is what
    page_size=0 existed for before it was removed for being a 20MB payload.
    """
    query = _build_user_articles_query(
        user_id, categories=categories, sources=sources, seen=seen,
        excluded_sources=excluded_sources,
    )

    now = utcnow()
    use_sql_retention = db.bind.dialect.name == "postgresql" if db.bind else False
    interval_1day = literal_column("INTERVAL '1 day'")
    if use_sql_retention:
        query = query.where(
            (UserSourceSubscription.retention_days.is_(None))
            | (NewsArticle.published_at >= now - UserSourceSubscription.retention_days * interval_1day)
        )

    if use_sql_retention:
        target_subq = query.where(NewsArticle.id == article_id).subquery()
        target_result = await db.execute(select(target_subq.c.published_at))
        target_row = target_result.first()
        if target_row is None:
            return None
        target_published_at = target_row[0]

        rank_query = query.where(
            (NewsArticle.published_at > target_published_at)
            | (
                (NewsArticle.published_at == target_published_at)
                & (NewsArticle.id > article_id)
            )
        )
        rank_result = await db.execute(select(func.count()).select_from(rank_query.subquery()))
        rank = rank_result.scalar() or 0
        return rank // page_size + 1

    # SQLite dev/test path: retention is filtered in Python, so rank must be
    # too — mirrors get_articles_for_user's fallback branch exactly.
    result = await db.execute(query.order_by(desc(NewsArticle.published_at), desc(NewsArticle.id)))
    ordered_ids = []
    for article, retention_days in result.all():
        if retention_days is not None:
            cutoff = now - timedelta(days=retention_days)
            if article.published_at and article.published_at < cutoff:
                continue
        ordered_ids.append(article.id)

    try:
        index = ordered_ids.index(article_id)
    except ValueError:
        return None
    return index // page_size + 1


async def get_matching_article_ids(
    db: AsyncSession,
    user_id: int,
    categories: Optional[List[str]] = None,
    sources: Optional[List[str]] = None,
    seen: Optional[str] = None,
    excluded_sources: Optional[List[str]] = None,
) -> List[int]:
    """Return EVERY article ID matching the given filters (no pagination).

    Used for "mark all as seen" — a bulk action inherently needs every
    matching ID, not one page's worth. IDs only (a few hundred KB even at
    30k+ articles) rather than full article rows, which is what made
    page_size=0 a 20MB response.
    """
    query = _build_user_articles_query(
        user_id, categories=categories, sources=sources, seen=seen,
        excluded_sources=excluded_sources,
    )

    now = utcnow()
    use_sql_retention = db.bind.dialect.name == "postgresql" if db.bind else False
    if use_sql_retention:
        interval_1day = literal_column("INTERVAL '1 day'")
        query = query.where(
            (UserSourceSubscription.retention_days.is_(None))
            | (NewsArticle.published_at >= now - UserSourceSubscription.retention_days * interval_1day)
        )
        id_subq = query.subquery()
        result = await db.execute(select(id_subq.c.id))
        return [row[0] for row in result.all()]

    result = await db.execute(query)
    ids = []
    for article, retention_days in result.all():
        if retention_days is not None:
            cutoff = now - timedelta(days=retention_days)
            if article.published_at and article.published_at < cutoff:
                continue
        ids.append(article.id)
    return ids


async def get_matching_article_ids_from_db(
    user_id: int,
    categories: Optional[List[str]] = None,
    sources: Optional[List[str]] = None,
    seen: Optional[str] = None,
    full_articles_only: bool = False,
) -> List[int]:
    """Session-management wrapper for get_matching_article_ids, mirroring
    get_article_page_from_db."""
    _sources_to_use, excluded_sources = await _resolve_news_sources_and_exclusions(
        full_articles_only
    )
    async with async_session_maker() as db:
        return await get_matching_article_ids(
            db, user_id, categories=categories, sources=sources, seen=seen,
            excluded_sources=excluded_sources,
        )


async def get_articles_from_db(
    db: AsyncSession,
    page: int = 1,
    page_size: int = 50,
    categories: Optional[List[str]] = None,
    sources: Optional[List[str]] = None,
    seen: Optional[str] = None,
    excluded_sources: Optional[List[str]] = None,
) -> tuple[List[NewsArticle], int]:
    """Get articles without user filtering (for internal use)."""

    cutoff = utcnow() - timedelta(days=NEWS_ITEM_MAX_AGE_DAYS)

    base_query = select(NewsArticle).where(NewsArticle.published_at >= cutoff)
    base_query = _apply_news_filters(
        base_query, categories=categories, sources=sources, seen=seen,
        excluded_sources=excluded_sources,
    )

    count_result = await db.execute(
        select(func.count()).select_from(base_query.subquery())
    )
    total_count = count_result.scalar() or 0

    query = base_query.order_by(desc(NewsArticle.published_at))
    if page_size > 0:
        offset = (page - 1) * page_size
        query = query.offset(offset).limit(page_size)
    result = await db.execute(query)
    return list(result.scalars().all()), total_count


async def get_seen_content_ids(
    db: AsyncSession, user_id: int, content_type: str,
) -> set:
    """Return set of content IDs the user has marked as seen."""
    result = await db.execute(
        select(UserContentSeenStatus.content_id).where(
            UserContentSeenStatus.user_id == user_id,
            UserContentSeenStatus.content_type == content_type,
        )
    )
    return {row[0] for row in result.all()}


# =============================================================================
# Transformation / assembly
# =============================================================================


def article_to_news_item(
    article: "NewsArticle",
    sources: Optional[Dict[str, Dict]] = None,
    seen_ids: Optional[set] = None,
) -> Dict[str, Any]:
    """Convert a NewsArticle database object to a NewsItem dict for API response."""
    source_map = sources if sources else NEWS_SOURCES
    if article.cached_thumbnail_path:
        thumbnail = f"/api/news/image/{article.id}"
    else:
        thumbnail = article.original_thumbnail_url
    return {
        "id": article.id,
        "title": article.title,
        "url": article.url,
        "source": article.source,
        "source_name": source_map.get(
            article.source, {}
        ).get("name", article.source),
        "published": (
            article.published_at.isoformat() + "Z"
            if article.published_at else None
        ),
        "summary": article.summary,
        "thumbnail": thumbnail,
        "category": getattr(article, 'category', 'CryptoCurrency'),
        "content_scrape_allowed": source_map.get(
            article.source, {}
        ).get("content_scrape_allowed", True),
        "is_seen": article.id in seen_ids if seen_ids else False,
        "has_issue": bool(getattr(article, 'has_issue', False)),
    }


def build_news_response(
    news_items: List[Dict],
    sources: Dict[str, Dict],
    total_count: int,
    page: int,
    page_size: int,
) -> Dict[str, Any]:
    """Assemble the paginated news API response dict."""
    sources_list = [
        {
            "id": sid, "name": cfg["name"],
            "website": cfg["website"],
            "category": cfg.get("category", "CryptoCurrency"),
        }
        for sid, cfg in sources.items()
    ]

    total_pages = (
        1 if page_size == 0
        else math.ceil(total_count / page_size) if total_count > 0
        else 1
    )

    now = utcnow()
    return {
        "news": news_items,
        "sources": sources_list,
        "cached_at": now.isoformat() + "Z",
        "cache_expires_at": (
            now + timedelta(minutes=NEWS_CACHE_CHECK_MINUTES)
        ).isoformat() + "Z",
        "total_items": total_count,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "retention_days": NEWS_ITEM_MAX_AGE_DAYS,
    }


async def get_news_from_db(
    page: int = 1,
    page_size: int = 50,
    categories: Optional[List[str]] = None,
    sources: Optional[List[str]] = None,
    seen: Optional[str] = None,
    full_articles_only: bool = False,
    user_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Get paginated news articles from database and format for API response.

    categories/sources/seen/full_articles_only are applied in SQL, alongside
    the page/page_size pagination — the frontend's active filter selections
    must be sent here rather than fetched-then-filtered client-side, or
    pagination against the filtered set is wrong (page 2 of "unseen" would
    otherwise skip items the client filtered out of page 1).
    """
    sources_to_use, excluded_sources = await _resolve_news_sources_and_exclusions(
        full_articles_only
    )

    async with async_session_maker() as db:
        if user_id:
            articles, total_count = await get_articles_for_user(
                db, user_id, page=page, page_size=page_size,
                categories=categories, sources=sources, seen=seen,
                excluded_sources=excluded_sources,
            )
            seen_ids = await get_seen_content_ids(db, user_id, "article")
        else:
            articles, total_count = await get_articles_from_db(
                db, page=page, page_size=page_size,
                categories=categories, sources=sources, seen=seen,
                excluded_sources=excluded_sources,
            )
            seen_ids = set()

    news_items = [
        article_to_news_item(article, sources_to_use, seen_ids)
        for article in articles
    ]

    return build_news_response(
        news_items=news_items,
        sources=sources_to_use,
        total_count=total_count,
        page=page,
        page_size=page_size,
    )


async def _resolve_news_sources_and_exclusions(
    full_articles_only: bool,
) -> tuple[Dict[str, Dict], Optional[List[str]]]:
    """Return (sources_to_use, excluded_sources) — the configured news
    sources and, when full_articles_only is set, the source keys that block
    full-article scraping. Shared by get_news_from_db and
    get_article_page_from_db so both apply the identical exclusion set.
    """
    from app.services.news_fetch_service import get_news_sources_from_db

    db_sources = await get_news_sources_from_db()
    sources_to_use = db_sources if db_sources else NEWS_SOURCES

    excluded_sources = None
    if full_articles_only:
        excluded_sources = [
            key for key, meta in sources_to_use.items()
            if not meta.get("content_scrape_allowed", True)
        ]
    return sources_to_use, excluded_sources


async def get_article_page_from_db(
    article_id: int,
    user_id: int,
    page_size: int = 50,
    categories: Optional[List[str]] = None,
    sources: Optional[List[str]] = None,
    seen: Optional[str] = None,
    full_articles_only: bool = False,
) -> Optional[int]:
    """Resolve which page `article_id` falls on for a user's current filters.

    Mirrors get_news_from_db's session + exclusion-resolution setup so the
    lookup always agrees with what get_news_from_db would actually paginate.
    """
    _sources_to_use, excluded_sources = await _resolve_news_sources_and_exclusions(
        full_articles_only
    )
    async with async_session_maker() as db:
        return await get_article_page_number(
            db, user_id, article_id, page_size=page_size,
            categories=categories, sources=sources, seen=seen,
            excluded_sources=excluded_sources,
        )
