"""Parity: app/news_routers/{news_router,news_metrics_router,news_tts_router}.py.

All 37 `/api/news/*` routes. Reads run against module-seeded `content.*`
rows (fresh clone per side); writes also snapshot the touched tables.
Volatile timestamps (`cached_at`, `seen_at`, ...) are ignored/masked.

Known gaps (documented, not covered):
- metric live-fetch fallback (both sides 503/stale under blocked network),
- `article-content` live-scrape miss path (client-specific error text),
- TTS audio generation itself (`edge-tts`): a cache miss is a 500 here
  (`TTS generation failed` / `TTS preparation failed`) because the blocked
  connection error is non-retryable upstream too; success paths need network,
- `image` re-download fallback (both sides 404 under blocked network),
- `cleanup` filesystem deletion (shared fs: py deletes before rs runs).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import seed

ROOT = Path(__file__).resolve().parent.parent
IMG_DIR = ROOT / "backend" / "news_images"
TTS_DIR = ROOT / "backend" / "tts_cache"

LIST = "GET /api/news/"
PAGE = "GET /api/news/article-page"
IDS = "GET /api/news/matching-ids"
SOURCES = "GET /api/news/sources"
CATEGORIES = "GET /api/news/categories"
STATS = "GET /api/news/cache-stats"
VIDEOS = "GET /api/news/videos"
VIDEO_SOURCES = "GET /api/news/video-sources"
CONTENT = "GET /api/news/article-content"
IMAGE = "GET /api/news/image/{article_id}"
SEEN = "POST /api/news/seen"
SEEN_BULK = "POST /api/news/seen/bulk"
ISSUE = "POST /api/news/article-issue"
CLEANUP = "POST /api/news/cleanup"
HISTORY = "GET /api/news/metric-history/{metric_name}"
DEBT_HIST = "GET /api/news/debt-ceiling-history"
TTS_VOICES = "GET /api/news/tts/voices"
TTS_SYNC = "POST /api/news/tts-sync"
TTS_PREPARE = "POST /api/news/tts/prepare"
TTS_AVOICES = "GET /api/news/tts/article/{article_id}/voices"
TTS_HISTORY = "GET /api/news/tts/history/{article_id}"
TTS_AUDIO = "GET /api/news/tts/audio/{article_id}/{voice_id}"
TTS_SUBS = "GET /api/news/tts/voice-subscriptions"
TTS_SUBS_PUT = "PUT /api/news/tts/voice-subscriptions"

METRICS_503 = [
    ("GET /api/news/fear-greed", "/api/news/fear-greed"),
    ("GET /api/news/btc-block-height", "/api/news/btc-block-height"),
    ("GET /api/news/us-debt", "/api/news/us-debt"),
    ("GET /api/news/btc-dominance", "/api/news/btc-dominance"),
    ("GET /api/news/altseason-index", "/api/news/altseason-index"),
    ("GET /api/news/stablecoin-mcap", "/api/news/stablecoin-mcap"),
    ("GET /api/news/total-market-cap", "/api/news/total-market-cap"),
    ("GET /api/news/btc-supply", "/api/news/btc-supply"),
    ("GET /api/news/mempool", "/api/news/mempool"),
    ("GET /api/news/hash-rate", "/api/news/hash-rate"),
    ("GET /api/news/lightning", "/api/news/lightning"),
    ("GET /api/news/ath", "/api/news/ath"),
    ("GET /api/news/btc-rsi", "/api/news/btc-rsi"),
]

SEEN_TABLES = ("content.user_content_seen_status",)
SEEN_TS = ("content.user_content_seen_status.seen_at",)
NEWS_TABLES = ("content.news_articles", "content.video_articles")
HIST_TABLES = ("content.user_article_tts_history",)
HIST_TS = ("content.user_article_tts_history.last_played_at",)
SUB_TABLES = ("content.user_voice_subscriptions",)
SUB_TS = ("content.user_voice_subscriptions.created_at",)
NOW_IGNORE = ("cached_at", "cache_expires_at")


def get(pair, path, user_id=seed.USER_ID, **kw):
    return pair.call("GET", path, token=seed.token(user_id), **kw)


@pytest.fixture(scope="module", autouse=True)
def seed_news(database):
    import pgcluster

    pgcluster.psql(
        """
        INSERT INTO content.news_articles
          (id,title,url,source,published_at,summary,author,original_thumbnail_url,
           cached_thumbnail_path,category,source_id,fetched_at,created_at,
           content,content_fetch_failed,has_issue) VALUES
        (9001,'BTC hits new high','https://www.coindesk.com/a1','coindesk',
         now()-interval '2 hours','sum1','auth1','https://img/x.png',NULL,
         'CryptoCurrency',NULL,now(),now(),NULL,false,false),
        (9002,'ETH upgrade','https://cointelegraph.com/a2','cointelegraph',
         now()-interval '3 hours','sum2',NULL,NULL,NULL,
         'Technology',NULL,now(),now(),'Full content here',false,false),
        (9003,'Old story','https://decrypt.co/a3','decrypt',
         now()-interval '20 days','sum3',NULL,NULL,NULL,
         'CryptoCurrency',NULL,now()-interval '20 days',now()-interval '20 days',
         NULL,false,false),
        (9004,'Broken player','https://decrypt.co/a4','decrypt',
         now()-interval '4 hours','sum4',NULL,NULL,'shot.webp',
         'CryptoCurrency',NULL,now(),now(),NULL,false,true),
        (9005,'Failed scrape','https://decrypt.co/a5','decrypt',
         now()-interval '5 hours','sum5',NULL,NULL,NULL,
         'Finance',NULL,now(),now(),NULL,true,false),
        (9006,'Cleanup target','https://decrypt.co/a6','decrypt',
         now()-interval '21 days','sum6',NULL,NULL,NULL,
         'CryptoCurrency',NULL,now()-interval '21 days',now()-interval '21 days',
         NULL,false,false);
        INSERT INTO content.video_articles
          (id,title,url,video_id,source,channel_name,published_at,description,
           thumbnail_url,category,source_id,fetched_at,created_at) VALUES
        (9101,'CB market update','https://youtube.com/watch?v=aaa','aaa',
         'coin_bureau','Coin Bureau',now()-interval '1 hour','desc1',
         'https://thumb','CryptoCurrency',NULL,now(),now()),
        (9102,'AI news','https://youtube.com/watch?v=bbb','bbb',
         'coin_bureau','Coin Bureau',now()-interval '2 hours','desc2',
         NULL,'AI',NULL,now(),now());
        INSERT INTO content.user_content_seen_status
          (user_id,content_type,content_id,seen_at) VALUES
        (2,'article',9001,'2026-01-02T03:04:05');
        INSERT INTO content.article_tts
          (article_id,voice_id,audio_path,word_timings,file_size_bytes,
           content_hash,created_by_user_id) VALUES
        (9002,'aria','9002/aria.mp3',
         '[{\"text\":\"hi\",\"startTime\":0.0,\"endTime\":0.5}]',10,'5eb63bbb',2);
        INSERT INTO content.user_voice_subscriptions
          (user_id,voice_id,is_enabled) VALUES
        (2,'aria',true),(2,'guy',false);
        INSERT INTO content.user_article_tts_history
          (user_id,article_id,last_voice_id,last_played_at) VALUES
        (2,9002,'guy','2026-03-04T05:06:07');
        INSERT INTO reporting.metric_snapshots (metric_name,value,recorded_at)
        SELECT 'fear_greed', 50 + (g % 10), now()-interval '10 days' + g*interval '6 hours'
        FROM generate_series(0,39) g;
        """,
        db="zenith_parity_seed",
    )
    IMG_DIR.mkdir(parents=True, exist_ok=True)
    (IMG_DIR / "shot.webp").write_bytes(b"RIFF....WEBP")
    audio_dir = TTS_DIR / "9002"
    audio_dir.mkdir(parents=True, exist_ok=True)
    (audio_dir / "aria.mp3").write_bytes(b"MP3DATA123")
    yield
    for f in (IMG_DIR / "shot.webp", TTS_DIR / "9002" / "aria.mp3"):
        try:
            f.unlink()
        except OSError:
            pass
    try:
        (TTS_DIR / "9002").rmdir()
    except OSError:
        pass
    for name in (
        "fear_greed_cache.json",
        "block_height_cache.json",
        "us_debt_cache.json",
        "btc_dominance_cache.json",
    ):
        try:
            (ROOT / name).unlink()
        except OSError:
            pass


def write_cache(name, payload):
    (ROOT / name).write_text(json.dumps(payload))


# ---------------------------------------------------------------------------
# News listing
# ---------------------------------------------------------------------------


@pytest.mark.covers(LIST)
def test_list_default(pair):
    get(pair, "/api/news/", ignore=NOW_IGNORE).assert_same()


@pytest.mark.covers(LIST)
def test_list_pagination(pair):
    get(pair, "/api/news/", params={"page": 2, "page_size": 2}, ignore=NOW_IGNORE).assert_same()


@pytest.mark.covers(LIST)
def test_list_seen_filters(pair):
    get(pair, "/api/news/", params={"seen": "seen"}, ignore=NOW_IGNORE).assert_same()
    get(pair, "/api/news/", params={"seen": "unseen"}, ignore=NOW_IGNORE).assert_same()
    get(pair, "/api/news/", params={"seen": "broken"}, ignore=NOW_IGNORE).assert_same()


@pytest.mark.covers(LIST)
def test_list_category_source_filters(pair):
    get(pair, "/api/news/", params={"category": "Technology"}, ignore=NOW_IGNORE).assert_same()
    get(
        pair, "/api/news/",
        params={"categories": "CryptoCurrency,Finance", "sources": "decrypt,coindesk"},
        ignore=NOW_IGNORE,
    ).assert_same()
    get(pair, "/api/news/", params={"full_articles_only": "true"}, ignore=NOW_IGNORE).assert_same()


@pytest.mark.covers(LIST)
def test_list_other_user_sees_unseen(pair):
    get(pair, "/api/news/", user_id=seed.OTHER_ID, ignore=NOW_IGNORE).assert_same()


@pytest.mark.covers(LIST)
def test_list_requires_auth(pair):
    pair.call("GET", "/api/news/").assert_same()


@pytest.mark.covers(LIST)
def test_list_validation(pair):
    get(pair, "/api/news/", params={"page_size": 0}).assert_same()
    get(pair, "/api/news/", params={"page_size": "abc"}).assert_same()
    get(pair, "/api/news/", params={"page": "1.5"}).assert_same()
    get(pair, "/api/news/", params={"seen": "bogus"}).assert_same()
    get(pair, "/api/news/", params={"full_articles_only": "maybe"}).assert_same()


# ---------------------------------------------------------------------------
# Article page / matching ids / sources / categories / stats
# ---------------------------------------------------------------------------


@pytest.mark.covers(PAGE)
def test_article_page(pair):
    get(pair, "/api/news/article-page", params={"article_id": 9001}).assert_same()
    get(
        pair, "/api/news/article-page",
        params={"url": "https://cointelegraph.com/a2", "page_size": 1},
    ).assert_same()
    get(pair, "/api/news/article-page").assert_same()
    get(pair, "/api/news/article-page", params={"article_id": 99999}).assert_same()
    get(pair, "/api/news/article-page", params={"article_id": "abc"}).assert_same()
    get(
        pair, "/api/news/article-page",
        params={"url": "https://nope.example/x"},
    ).assert_same()


@pytest.mark.covers(IDS)
def test_matching_ids(pair):
    get(pair, "/api/news/matching-ids", unordered=("ids",)).assert_same()
    get(
        pair, "/api/news/matching-ids",
        params={"seen": "unseen", "categories": "CryptoCurrency"},
        unordered=("ids",),
    ).assert_same()
    get(pair, "/api/news/matching-ids", params={"seen": "bogus"}).assert_same()


@pytest.mark.covers(SOURCES)
def test_sources(pair):
    get(pair, "/api/news/sources").assert_same()
    pair.call("GET", "/api/news/sources").assert_same()


@pytest.mark.covers(CATEGORIES)
def test_categories(pair):
    get(pair, "/api/news/categories").assert_same()


@pytest.mark.covers(STATS)
def test_cache_stats(pair):
    get(pair, "/api/news/cache-stats").assert_same()


# ---------------------------------------------------------------------------
# Videos
# ---------------------------------------------------------------------------


@pytest.mark.covers(VIDEOS)
def test_videos(pair):
    get(pair, "/api/news/videos", ignore=NOW_IGNORE).assert_same()
    get(pair, "/api/news/videos", params={"category": "AI"}, ignore=NOW_IGNORE).assert_same()
    get(pair, "/api/news/videos", user_id=seed.OTHER_ID, ignore=NOW_IGNORE).assert_same()
    pair.call("GET", "/api/news/videos").assert_same()


@pytest.mark.covers(VIDEO_SOURCES)
def test_video_sources(pair):
    get(pair, "/api/news/video-sources").assert_same()


# ---------------------------------------------------------------------------
# Article content
# ---------------------------------------------------------------------------


@pytest.mark.covers(CONTENT)
def test_article_content(pair):
    get(pair, "/api/news/article-content", params={"url": "https://cointelegraph.com/a2"}).assert_same()
    get(pair, "/api/news/article-content", params={"url": "https://decrypt.co/a5"}).assert_same()
    get(pair, "/api/news/article-content").assert_same()
    get(pair, "/api/news/article-content", params={"url": "notaurl"}).assert_same()
    get(pair, "/api/news/article-content", params={"url": "https://example.com/x"}).assert_same()
    pair.call("GET", "/api/news/article-content").assert_same()


# ---------------------------------------------------------------------------
# Image
# ---------------------------------------------------------------------------


@pytest.mark.covers(IMAGE)
def test_image(pair):
    # No auth on this route; file served from the shared fixture.
    pair.call("GET", "/api/news/image/9004").assert_same()
    pair.call("GET", "/api/news/image/9001").assert_same()
    pair.call("GET", "/api/news/image/99999").assert_same()
    pair.call("GET", "/api/news/image/abc").assert_same()


# ---------------------------------------------------------------------------
# Seen / bulk / issue / cleanup (writes snapshot the tables)
# ---------------------------------------------------------------------------


@pytest.mark.covers(SEEN)
def test_seen_write_readback(pair):
    pair.call(
        "POST", "/api/news/seen", token=seed.token(seed.USER_ID),
        json_body={"content_type": "article", "content_id": 9002},
        tables=SEEN_TABLES, ignore_columns=SEEN_TS,
    ).assert_same()
    pair.call(
        "POST", "/api/news/seen", token=seed.token(seed.USER_ID),
        json_body={"content_type": "article", "content_id": 9001, "seen": False},
        tables=SEEN_TABLES, ignore_columns=SEEN_TS,
    ).assert_same()
    # Seeded seen state surfaces in the listing.
    get(pair, "/api/news/", params={"seen": "seen"}, ignore=NOW_IGNORE).assert_same()


@pytest.mark.covers(SEEN)
def test_seen_validation(pair):
    pair.call(
        "POST", "/api/news/seen", token=seed.token(seed.USER_ID),
        json_body={"content_type": "podcast", "content_id": 9001},
    ).assert_same()
    pair.call(
        "POST", "/api/news/seen", token=seed.token(seed.USER_ID),
        json_body={"content_type": "article", "content_id": "x"},
    ).assert_same()
    pair.call("POST", "/api/news/seen", token=seed.token(seed.USER_ID)).assert_same()
    pair.call("POST", "/api/news/seen").assert_same()


@pytest.mark.covers(SEEN_BULK)
def test_seen_bulk(pair):
    pair.call(
        "POST", "/api/news/seen/bulk", token=seed.token(seed.USER_ID),
        json_body={"content_type": "video", "content_ids": [9101, 9102]},
        tables=SEEN_TABLES, ignore_columns=SEEN_TS,
    ).assert_same()
    pair.call(
        "POST", "/api/news/seen/bulk", token=seed.token(seed.USER_ID),
        json_body={"content_type": "video", "content_ids": [9101], "seen": False},
        tables=SEEN_TABLES, ignore_columns=SEEN_TS,
    ).assert_same()
    pair.call(
        "POST", "/api/news/seen/bulk", token=seed.token(seed.USER_ID),
        json_body={"content_type": "video", "content_ids": []},
    ).assert_same()
    pair.call(
        "POST", "/api/news/seen/bulk", token=seed.token(seed.USER_ID),
        json_body={"content_type": "nope", "content_ids": [1]},
    ).assert_same()


@pytest.mark.covers(ISSUE)
def test_article_issue(pair):
    pair.call(
        "POST", "/api/news/article-issue", token=seed.token(seed.ADMIN_ID),
        json_body={"article_id": 9002}, tables=("content.news_articles",),
    ).assert_same()
    pair.call(
        "POST", "/api/news/article-issue", token=seed.token(seed.USER_ID),
        json_body={"article_id": 9002},
    ).assert_same()
    pair.call(
        "POST", "/api/news/article-issue", token=seed.token(seed.ADMIN_ID),
        json_body={"article_id": "x"},
    ).assert_same()


@pytest.mark.covers(CLEANUP)
def test_cleanup(pair):
    pair.call(
        "POST", "/api/news/cleanup", token=seed.token(seed.ADMIN_ID),
        tables=NEWS_TABLES,
    ).assert_same()
    pair.call("POST", "/api/news/cleanup", token=seed.token(seed.USER_ID)).assert_same()


# ---------------------------------------------------------------------------
# Metric 503s (no cache files) + debt history + metric history
# ---------------------------------------------------------------------------


@pytest.mark.covers(*[m[0] for m in METRICS_503])
def test_metrics_unavailable_without_cache(pair):
    for _, path in METRICS_503:
        get(pair, path).assert_same()


@pytest.mark.covers(DEBT_HIST)
def test_debt_ceiling_history(pair):
    get(pair, "/api/news/debt-ceiling-history").assert_same()
    get(pair, "/api/news/debt-ceiling-history", params={"limit": 2}).assert_same()
    get(pair, "/api/news/debt-ceiling-history", params={"limit": 0}).assert_same()
    get(pair, "/api/news/debt-ceiling-history", params={"limit": 2000}).assert_same()
    get(pair, "/api/news/debt-ceiling-history", params={"limit": "abc"}).assert_same()


@pytest.mark.covers(HISTORY)
def test_metric_history(pair):
    get(pair, "/api/news/metric-history/fear_greed").assert_same()
    get(
        pair, "/api/news/metric-history/fear_greed",
        params={"days": 10, "max_points": 5},
    ).assert_same()
    get(pair, "/api/news/metric-history/nope").assert_same()
    get(pair, "/api/news/metric-history/fear_greed", params={"days": 0}).assert_same()
    get(pair, "/api/news/metric-history/fear_greed", params={"max_points": "x"}).assert_same()


# ---------------------------------------------------------------------------
# Fresh-cache metric files (written to the shared repo root, removed after)
# ---------------------------------------------------------------------------


@pytest.mark.covers("GET /api/news/fear-greed")
def test_fear_greed_fresh_cache(pair):
    import datetime

    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    write_cache("fear_greed_cache.json", {
        "data": {"value": 72, "value_classification": "Greed",
                 "timestamp": "2026-01-01T00:00:00", "time_until_update": "5h"},
        "cached_at": now, "cache_expires_at": now,
    })
    try:
        get(pair, "/api/news/fear-greed").assert_same()
    finally:
        (ROOT / "fear_greed_cache.json").unlink()


@pytest.mark.covers("GET /api/news/fear-greed")
def test_fear_greed_expired_cache(pair):
    write_cache("fear_greed_cache.json", {
        "data": {"value": 10, "value_classification": "Extreme Fear",
                 "timestamp": "2020-01-01T00:00:00"},
        "cached_at": "2020-01-01T00:00:00", "cache_expires_at": "2020-01-01T01:00:00",
    })
    try:
        get(pair, "/api/news/fear-greed").assert_same()
    finally:
        (ROOT / "fear_greed_cache.json").unlink()


@pytest.mark.covers("GET /api/news/btc-supply")
@pytest.mark.covers("GET /api/news/btc-block-height")
@pytest.mark.covers("GET /api/news/total-market-cap")
def test_supply_and_total_mcap_from_cache(pair):
    import datetime

    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    write_cache("block_height_cache.json", {
        "height": 850000, "timestamp": "2026-09-01T00:00:00", "cached_at": now,
    })
    write_cache("btc_dominance_cache.json", {
        "btc_dominance": 57.5, "total_market_cap": 2_000_000_000_000, "cached_at": now,
    })
    try:
        get(pair, "/api/news/btc-supply").assert_same()
        get(pair, "/api/news/btc-block-height").assert_same()
        get(pair, "/api/news/total-market-cap").assert_same()
    finally:
        (ROOT / "block_height_cache.json").unlink()
        (ROOT / "btc_dominance_cache.json").unlink()


@pytest.mark.covers("GET /api/news/us-debt")
def test_us_debt_fresh_cache(pair):
    import datetime

    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    write_cache("us_debt_cache.json", {
        "total_debt": 36_100_000_000_000.0, "debt_per_second": 100000.0,
        "gdp": 29_000_000_000_000.0, "debt_to_gdp_ratio": 124.5,
        "record_date": "2025-01-02", "cached_at": now, "cache_expires_at": now,
    })
    try:
        get(pair, "/api/news/us-debt").assert_same()
    finally:
        (ROOT / "us_debt_cache.json").unlink()


# ---------------------------------------------------------------------------
# TTS
# ---------------------------------------------------------------------------


@pytest.mark.covers(TTS_VOICES)
def test_tts_voices(pair):
    get(pair, "/api/news/tts/voices").assert_same()
    pair.call("GET", "/api/news/tts/voices").assert_same()


@pytest.mark.covers(TTS_SYNC)
def test_tts_sync_cached(pair):
    pair.call(
        "POST", "/api/news/tts-sync", token=seed.token(seed.USER_ID),
        json_body={"text": "hello world", "voice": "aria", "article_id": 9002},
        tables=HIST_TABLES, ignore_columns=HIST_TS,
    ).assert_same()
    # Cache-buster hash is deterministic; words come from the DB row.
    r = pair.call(
        "POST", "/api/news/tts-sync", token=seed.token(seed.USER_ID),
        json_body={"text": "hello world", "voice": "aria", "article_id": 9002},
    ).assert_same()
    assert r.py.json["audio_url"].endswith("?v=" + hashlib.md5(b"hello world").hexdigest()[:8])


@pytest.mark.covers(TTS_SYNC)
def test_tts_sync_busy_and_validation(pair):
    pair.call(
        "POST", "/api/news/tts-sync", token=seed.token(seed.USER_ID),
        json_body={"text": "hello world", "voice": "aria", "article_id": 9001},
    ).assert_same()
    pair.call(
        "POST", "/api/news/tts-sync", token=seed.token(seed.USER_ID),
        json_body={"text": "hello world", "voice": "aria"},
    ).assert_same()
    pair.call(
        "POST", "/api/news/tts-sync", token=seed.token(seed.USER_ID),
        json_body={"text": "x", "voice": "nope", "article_id": 9002},
    ).assert_same()
    pair.call(
        "POST", "/api/news/tts-sync", token=seed.token(seed.USER_ID),
        json_body={"voice": "aria"},
    ).assert_same()
    pair.call(
        "POST", "/api/news/tts-sync", token=seed.token(seed.USER_ID),
        json_body={"text": "", "voice": "aria"},
    ).assert_same()
    pair.call("POST", "/api/news/tts-sync").assert_same()


@pytest.mark.covers(TTS_PREPARE)
def test_tts_prepare(pair):
    pair.call(
        "POST", "/api/news/tts/prepare", token=seed.token(seed.USER_ID),
        json_body={"text": "prefetch me", "voice": "aria", "article_id": 9002},
    ).assert_same()
    pair.call(
        "POST", "/api/news/tts/prepare", token=seed.token(seed.USER_ID),
        json_body={"text": "prefetch me", "voice": "aria", "article_id": 9001},
    ).assert_same()
    pair.call(
        "POST", "/api/news/tts/prepare", token=seed.token(seed.USER_ID),
        json_body={"text": "prefetch me", "voice": "aria"},
    ).assert_same()


@pytest.mark.covers(TTS_AVOICES)
def test_tts_article_voices(pair):
    get(pair, "/api/news/tts/article/9002/voices").assert_same()
    get(pair, "/api/news/tts/article/9001/voices").assert_same()
    get(pair, "/api/news/tts/article/abc/voices").assert_same()


@pytest.mark.covers(TTS_HISTORY)
def test_tts_history(pair):
    get(pair, "/api/news/tts/history/9002").assert_same()
    get(pair, "/api/news/tts/history/9002", user_id=seed.OTHER_ID).assert_same()
    get(pair, "/api/news/tts/history/abc").assert_same()


@pytest.mark.covers(TTS_AUDIO)
def test_tts_audio(pair):
    get(pair, "/api/news/tts/audio/9002/aria").assert_same()
    get(pair, "/api/news/tts/audio/9001/aria").assert_same()
    get(pair, "/api/news/tts/audio/9002/guy").assert_same()
    pair.call("GET", "/api/news/tts/audio/9002/aria").assert_same()


@pytest.mark.covers(TTS_SUBS)
@pytest.mark.covers(TTS_SUBS_PUT)
def test_voice_subscriptions(pair):
    get(pair, "/api/news/tts/voice-subscriptions").assert_same()
    get(pair, "/api/news/tts/voice-subscriptions", user_id=seed.OTHER_ID).assert_same()
    pair.call(
        "PUT", "/api/news/tts/voice-subscriptions", token=seed.token(seed.USER_ID),
        json_body={"voices": {"aria": False, "guy": "yes", "nope": True}},
        tables=SUB_TABLES, ignore_columns=SUB_TS,
    ).assert_same()
    pair.call(
        "PUT", "/api/news/tts/voice-subscriptions", token=seed.token(seed.USER_ID),
        json_body={"voices": {"aria": "maybe"}},
    ).assert_same()
    pair.call(
        "PUT", "/api/news/tts/voice-subscriptions", token=seed.token(seed.USER_ID),
        json_body={},
    ).assert_same()
    pair.call("PUT", "/api/news/tts/voice-subscriptions").assert_same()
