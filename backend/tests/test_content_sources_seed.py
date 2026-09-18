"""
Tests for backend/app/seeds/content_sources.py — seed_default_sources().

Regression coverage for a data-integrity bug: legacy ContentSource rows
seeded by setup.py's raw SQL INSERT never populated `is_enabled`/`is_system`
(no DB-level default exists on those columns), leaving them NULL. Since
news_fetch_service filters sources with `.where(ContentSource.is_enabled.is_(True))`,
NULL rows were silently excluded from every fetch cycle — their categories
(CryptoCurrency, Finance, Business, AI, Technology, Science, Health, World)
never received new articles, and old ones aged out via retention cleanup.

seed_default_sources() already runs on every app startup and already
self-heals `category`/`url`/scrape-policy drift on existing rows — it must
also backfill NULL is_enabled/is_system so affected installs recover on
their next restart without a manual migration.
"""

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import ContentSource
from app.seeds.content_sources import seed_default_sources


@pytest.mark.parametrize(
    ("source_key", "expected_url"),
    [
        ("entrepreneur", "https://www.entrepreneur.com/rss-feed/latest"),
        ("pymnts", "https://www.pymnts.com/feed/"),
    ],
)
def test_business_news_sources_are_registered(source_key, expected_url):
    """High-value Business feeds remain available to the default catalog."""
    from app.seeds.content_sources import DEFAULT_CONTENT_SOURCES

    sources = {row[0]: row for row in DEFAULT_CONTENT_SOURCES}

    assert sources[source_key][2] == "news"
    assert sources[source_key][3] == expected_url
    assert sources[source_key][7] == "Business"


@pytest.mark.asyncio
async def test_backfills_null_is_enabled_and_is_system_on_existing_source(
    async_engine, db_session,
):
    """A pre-existing row with NULL is_enabled/is_system (the setup.py raw-insert
    bug) must be healed to True on the next seed run, so it re-enters the fetch
    loop.

    Inserted via raw SQL omitting is_enabled/is_system entirely — mirroring
    setup.py's idempotent_insert(), which bypasses the ORM's Python-side
    `default=True` (that default only fires through the ORM insert path, so a
    plain ContentSource(is_enabled=None) construction would not reproduce the
    bug here).
    """
    await db_session.execute(text(
        "INSERT INTO content_sources (source_key, name, type, url, website, category) "
        "VALUES (:source_key, :name, :type, :url, :website, :category)"
    ), {
        "source_key": "coindesk",
        "name": "CoinDesk",
        "type": "news",
        "url": "https://www.coindesk.com/arc/outboundfeeds/rss/",
        "website": "https://www.coindesk.com",
        "category": "CryptoCurrency",
    })
    await db_session.commit()

    maker = async_sessionmaker(async_engine, class_=AsyncSession, expire_on_commit=False)

    async with maker() as pre_check:
        result = await pre_check.execute(
            text("SELECT is_enabled, is_system FROM content_sources WHERE source_key = 'coindesk'")
        )
        is_enabled, is_system = result.first()
        assert is_enabled is None
        assert is_system is None

    await seed_default_sources(maker)

    async with maker() as fresh:
        result = await fresh.execute(
            text("SELECT id FROM content_sources WHERE source_key = 'coindesk'")
        )
        source_id = result.scalar_one()
        healed = await fresh.get(ContentSource, source_id)
        assert healed.is_enabled is True
        assert healed.is_system is True


@pytest.mark.asyncio
async def test_leaves_already_enabled_source_untouched(async_engine, db_session):
    """A source that already has is_enabled/is_system set correctly must not be
    altered by the backfill (no spurious writes to already-healthy rows)."""
    source = ContentSource(
        source_key="cointelegraph",
        name="CoinTelegraph",
        type="news",
        url="https://cointelegraph.com/rss",
        website="https://cointelegraph.com",
        category="CryptoCurrency",
        is_system=True,
        is_enabled=True,
    )
    db_session.add(source)
    await db_session.commit()

    maker = async_sessionmaker(async_engine, class_=AsyncSession, expire_on_commit=False)
    await seed_default_sources(maker)

    async with maker() as fresh:
        unchanged = await fresh.get(ContentSource, source.id)
        assert unchanged.is_enabled is True
        assert unchanged.is_system is True


@pytest.mark.asyncio
async def test_does_not_touch_custom_source_not_in_default_list(async_engine, db_session):
    """A user-added custom source (source_key not in DEFAULT_CONTENT_SOURCES) is
    outside the backfill loop entirely and must be left exactly as the user set it,
    including an explicitly disabled state."""
    source = ContentSource(
        source_key="my_custom_blog",
        name="My Custom Blog",
        type="news",
        url="https://example.com/feed",
        website="https://example.com",
        category="Technology",
        is_system=False,
        is_enabled=False,
        user_id=None,
    )
    db_session.add(source)
    await db_session.commit()

    maker = async_sessionmaker(async_engine, class_=AsyncSession, expire_on_commit=False)
    await seed_default_sources(maker)

    async with maker() as fresh:
        unchanged = await fresh.get(ContentSource, source.id)
        assert unchanged.is_enabled is False
        assert unchanged.is_system is False


@pytest.mark.asyncio
async def test_concurrent_seed_inserts_of_same_key_do_not_raise(tmp_path):
    """Web + trader boot together and both seed at startup. When a new default
    key is missing for both, they race to insert it — the loser must adopt the
    winner's row instead of raising IntegrityError (which crashed a prod
    startup when Entrepreneur/PYMNTS were added).

    Uses a file-backed SQLite DB (not :memory:) so the two sessions genuinely
    share state, like two processes against PostgreSQL.
    """
    import asyncio
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.models import Base

    schema_map = {s: None for s in ("auth", "trading", "reporting", "social", "content", "system")}
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path}/race.db",
        echo=False,
        execution_options={"schema_translate_map": schema_map},
    )
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        for _ in range(3):
            await asyncio.gather(seed_default_sources(maker), seed_default_sources(maker))

        async with maker() as fresh:
            result = await fresh.execute(
                text("SELECT COUNT(*) FROM content_sources WHERE source_key = 'entrepreneur'")
            )
            assert result.scalar() == 1
    finally:
        await engine.dispose()
