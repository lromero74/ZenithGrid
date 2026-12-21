"""
Tests for the 2026-12-17 news source refresh (from the 2026-12-16 source audit).

Covers:
- Dead/stale sources dropped from the seed, the fallback dicts, and setup.py,
  and registered in DEAD_SOURCES so live DBs delete them on the next seed run.
- Replacements present with the audited URLs (MarketWatch for Yahoo Finance,
  KFF Health News for NPR Health, FRANCE 24 English for WION) plus the UN News
  addition for the vacated World wire slot.
- Canonical URLs for feeds that moved (Blockworks, U.Today, OpenAI,
  Business Insider, Common Dreams).
- Correct YouTube website handles (AI Explained, Matt Wolfe, DW News). The
  matt_wolfe entry additionally had the wrong channel_id — it pointed at an
  unrelated channel; the audit verified feed liveness only.
- CoinDesk stays: prod fetch logs show no failures for it and its feed
  returns 200 from the prod host with the app's user-agent. VentureBeat
  (the_ai_beat) goes: prod logs show HTTP 429 on every fetch cycle.
- Seed/fallback/setup.py agreement: the fallback dicts and the setup.py raw
  list must not drift from DEFAULT_CONTENT_SOURCES again.
"""

import ast
import os

import pytest

from app.news_data.news_categories import NEWS_CATEGORIES
from app.news_data.news_sources import NEWS_SOURCES
from app.news_data.video_sources import VIDEO_SOURCES
from app.seeds.content_sources import (
    DEAD_SOURCES,
    DEFAULT_CONTENT_SOURCES,
    SOURCE_SCRAPE_POLICIES,
)

SEED = {row[0]: row for row in DEFAULT_CONTENT_SOURCES}
# Tuple field indexes: 0 key, 1 name, 2 type, 3 url, 4 website, 5 desc, 6 channel_id, 7 category

DROPPED_KEYS = [
    "watcher_guru",        # RSS discontinued at the new domain
    "the_crypto_basic",    # feed redirects to homepage
    "voa_news",            # Pangea endpoint retired ("Invalid url")
    "rferl",               # Pangea endpoint retired ("Invalid url")
    "ap_news",             # frozen Sep 2026 + unofficial full-text AP mirror (terms risk)
    "salon",               # stale since Nov 2026
    "salon_politics",      # archive shuffle, newest Jun 2025
    "salon_entertainment",  # malformed XML + stale
    "who_news",            # neglected feed (newest Oct 2026 over a 2020 archive)
    "self_wellness",       # newest item May 2026
    "pbs_arts",            # stale since Oct 2026
    "politico_economy",    # 3 items total; Business over-covered
    "the_ai_beat",         # VentureBeat: HTTP 429 on every prod fetch cycle
    "yahoo_finance_news",  # replaced by MarketWatch (Yahoo retired public RSS)
    "npr_health",          # replaced by KFF Health News (feed frozen Jan 2026)
    "wion",                # replaced by FRANCE 24 English (feed holds one commercial)
]


class TestDroppedSources:
    @pytest.mark.parametrize("key", DROPPED_KEYS)
    def test_dropped_key_absent_from_seed(self, key):
        assert key not in SEED

    @pytest.mark.parametrize("key", DROPPED_KEYS)
    def test_dropped_key_absent_from_fallback(self, key):
        assert key not in NEWS_SOURCES
        assert key not in VIDEO_SOURCES

    @pytest.mark.parametrize("key", DROPPED_KEYS)
    def test_dropped_key_in_dead_sources(self, key):
        """Live DBs only drop a source if its key is in DEAD_SOURCES."""
        assert key in DEAD_SOURCES

    @pytest.mark.parametrize("key", DROPPED_KEYS)
    def test_dropped_key_has_no_scrape_policy(self, key):
        assert key not in SOURCE_SCRAPE_POLICIES


class TestReplacements:
    def test_marketwatch_replaces_yahoo_finance(self):
        row = SEED["marketwatch_top_stories"]
        assert row[1] == "MarketWatch Top Stories"
        assert row[2] == "news"
        assert row[3] == "https://feeds.content.dowjones.io/public/rss/mw_topstories"
        assert row[7] == "Finance"

    def test_kff_replaces_npr_health(self):
        row = SEED["kff_health_news"]
        assert row[1] == "KFF Health News"
        assert row[2] == "news"
        assert row[3] == "https://kffhealthnews.org/feed/"
        assert row[7] == "Health"

    def test_france24_replaces_wion(self):
        row = SEED["france24"]
        assert row[1] == "FRANCE 24 English"
        assert row[2] == "video"
        assert row[6] == "UCQfwfsi5VrQ8yKZ-UWmAEFg"
        assert row[3] == (
            "https://www.youtube.com/feeds/videos.xml?channel_id=UCQfwfsi5VrQ8yKZ-UWmAEFg"
        )
        assert row[4] == "https://www.youtube.com/@France24_en"
        assert row[7] == "World"

    def test_un_news_added_for_world_wire_slot(self):
        row = SEED["un_news"]
        assert row[1] == "UN News"
        assert row[2] == "news"
        assert row[3] == "https://news.un.org/feed/subscribe/en/news/all/rss.xml"
        assert row[7] == "World"


class TestCanonicalUrls:
    @pytest.mark.parametrize(
        ("key", "expected_url"),
        [
            ("blockworks", "https://blockworks.com/feed"),
            ("u_today", "https://u.today/rss.php"),
            ("openai_blog", "https://openai.com/news/rss.xml"),
            ("business_insider", "https://feeds.businessinsider.com/custom/all"),
            ("common_dreams", "https://www.commondreams.org/feeds/feed.rss"),
        ],
    )
    def test_seed_url_is_canonical(self, key, expected_url):
        assert SEED[key][3] == expected_url

    def test_blockworks_website_follows_domain_move(self):
        assert SEED["blockworks"][4] == "https://blockworks.com"


class TestYouTubeHandles:
    def test_ai_explained_handle(self):
        assert SEED["ai_explained"][4] == "https://www.youtube.com/@aiexplained-official"

    def test_matt_wolfe_handle_and_channel(self):
        row = SEED["matt_wolfe"]
        assert row[4] == "https://www.youtube.com/@MattVidPro"
        # The old channel_id resolved to an unrelated channel (Leila Gharani);
        # UC5Wz4fFacYuON6IKbhSa7Zw is Matt Wolfe's actual channel (@MattVidPro).
        assert row[6] == "UC5Wz4fFacYuON6IKbhSa7Zw"
        assert row[3] == (
            "https://www.youtube.com/feeds/videos.xml?channel_id=UC5Wz4fFacYuON6IKbhSa7Zw"
        )

    def test_dw_news_handle(self):
        assert SEED["dw_news"][4] == "https://www.youtube.com/@dwnews"


class TestCoinDeskKept:
    def test_coindesk_still_configured(self):
        """Prod evidence (2026-12-17): no coindesk failures in the fetch logs
        and the configured feed returns 200 from the prod host with the app's
        user-agent, so the audit's 429 did not reflect production."""
        row = SEED["coindesk"]
        assert row[3] == "https://www.coindesk.com/arc/outboundfeeds/rss/"
        assert "coindesk" not in DEAD_SOURCES


class TestSeedFallbackAgreement:
    def test_fallback_keys_match_seed_keys(self):
        fallback_keys = set(NEWS_SOURCES) | set(VIDEO_SOURCES)
        assert fallback_keys == set(SEED)

    def test_fallback_entries_match_seed(self):
        for key, row in SEED.items():
            entry = (NEWS_SOURCES | VIDEO_SOURCES)[key]
            assert entry["name"] == row[1], key
            assert entry["url"] == row[3], key
            assert entry["website"] == row[4], key
            assert entry["category"] == row[7], key
            if row[2] == "video":
                assert entry["channel_id"] == row[6], key

    def test_categories_match_seed(self):
        assert set(NEWS_CATEGORIES) == {row[7] for row in DEFAULT_CONTENT_SOURCES}


def _setup_py_sources():
    path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "setup.py",
    )
    src = open(path).read()
    start = src.find("[", src.find("default_sources = ["))
    depth = 0
    for j in range(start, len(src)):
        if src[j] == "[":
            depth += 1
        elif src[j] == "]":
            depth -= 1
            if depth == 0:
                return {row[0]: row for row in ast.literal_eval(src[start:j + 1])}
    raise AssertionError("default_sources list not found in setup.py")


class TestSetupPyAgreement:
    def test_setup_py_entries_match_seed(self):
        """setup.py's raw list is a subset of the seed (the full-article
        additions live only in the seed/migrations); every entry it does
        carry must be identical to the seed entry."""
        for key, row in _setup_py_sources().items():
            assert key in SEED, f"setup.py carries {key}, seed does not"
            assert tuple(row) == SEED[key], key

    @pytest.mark.parametrize("key", DROPPED_KEYS)
    def test_dropped_key_absent_from_setup_py(self, key):
        assert key not in _setup_py_sources()
