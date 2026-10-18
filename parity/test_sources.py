"""Parity: sources batch (content sources + market-data DB reads).

Covers the 7 portable routes. Deliberately NOT covered (stay Python-side,
see parity/ledger.py PYTHON_ONLY):
- POST /api/sources/add + POST /api/sources/check-robots (live robots.txt
  fetch; parity blocks network and Rust has no fetch counterpart — a Rust
  copy would silently allow what robots.txt blocks in production)
- GET /api/ticker/{product_id}, GET /api/prices/batch, GET /api/candles,
  GET /api/products, GET /api/coins, GET /api/orderbook/{product_id},
  GET /api/market/btc-usd-price, GET /api/market/eth-usd-price (live
  signed/public exchange client; parity has no network so green proves
  nothing live)
- GET /api/coin-icons/{symbol} (live CoinCap fetch + disk cache)
- GET /api/market-stream/health + /warmup (Redis-published trader state;
  backend-rs has no Redis client)
- GET /api/product-precision/{product_id} (runtime-mutated JSON file
  product_precision.json; a Rust copy goes stale like /api/settings)
- GET /api/account/portfolio, GET /api/accounts/{account_id}/portfolio,
  GET /api/accounts/{account_id}/account-value-summary,
  GET /api/accounts/{account_id}/speculative-bucket,
  GET /api/accounts/{account_id}/rebalance-status,
  GET /api/accounts/{account_id}/dust-sweep-settings,
  GET /api/account-value/reservations (read-only per-account aggregation
  over live exchange balances/prices; parity has no network so green
  proves nothing live — T-cert-account-reads)

Reads run against module-seeded rows (fresh clone per side); writes also
snapshot the touched tables. Seed inserts are deliberately out of id order
so the explicit ORDER BY on both sides is load-bearing.
"""

import pytest

import seed

LIST = "GET /api/sources/"
SUB = "GET /api/sources/subscribed"
SUBSC = "POST /api/sources/{source_id}/subscribe"
UNSUB = "POST /api/sources/{source_id}/unsubscribe"
SETT = "PUT /api/sources/{source_id}/settings"
DEL = "DELETE /api/sources/{source_id}"
MD = "GET /api/market-data"

SRC_TABLES = ("content.content_sources", "content.user_source_subscriptions")
SUB_TABLES = ("content.user_source_subscriptions",)
SUB_TS = ("content.user_source_subscriptions.created_at",)

USER_TOK = seed.token(seed.USER_ID)
OTHER_TOK = seed.token(seed.OTHER_ID)


@pytest.fixture(scope="module", autouse=True)
def seed_sources(database):
    import pgcluster

    pgcluster.psql(
        """
        INSERT INTO content.content_sources
          (id,source_key,name,type,url,website,description,channel_id,
           is_system,is_enabled,category,content_scrape_allowed,
           crawl_delay_seconds,user_id) VALUES
        (9003,'sys-video','Zebra Videos','video','https://example.com/v',
         NULL,NULL,NULL,true,true,'CryptoCurrency',true,0,NULL),
        (9001,'sys-news-a','Alpha News','news','https://example.com/a',
         NULL,NULL,NULL,true,true,'CryptoCurrency',true,0,NULL),
        (9005,'sys-off','Offline News','news','https://example.com/off',
         NULL,NULL,NULL,true,false,'CryptoCurrency',true,0,NULL),
        (9002,'sys-news-b','Beta News','news','https://example.com/b',
         NULL,NULL,NULL,true,true,'CryptoCurrency',true,0,NULL),
        (9004,'sys-news-c','Gamma News','news','https://example.com/c',
         NULL,NULL,NULL,true,true,'CryptoCurrency',true,0,NULL),
        (9007,'custom-solo','Solo Feed','news','https://example.com/solo',
         NULL,NULL,NULL,false,true,'CryptoCurrency',true,0,2),
        (9006,'custom-x','Custom Feed','news','https://example.com/x',
         NULL,NULL,NULL,false,true,'Technology',true,0,2);
        SELECT setval('content.content_sources_id_seq', 9100);
        INSERT INTO content.user_source_subscriptions
          (id,user_id,source_id,is_subscribed,user_category,retention_days) VALUES
        (92,2,9006,true,'Tech',7),
        (90,2,9004,false,NULL,NULL),
        (91,2,9007,true,NULL,NULL),
        (93,4,9006,true,NULL,NULL);
        SELECT setval('content.user_source_subscriptions_id_seq', 9100);
        INSERT INTO system.market_data
          (id,timestamp,price,macd_value,macd_signal,macd_histogram,volume) VALUES
        (9503,now()-interval '23 hours',48000,1,2,-1,800),
        (9501,now()-interval '1 hour',50000,10,5,5,1000),
        (9504,now()-interval '30 hours',47000,0,0,0,700),
        (9502,now()-interval '5 hours',49000,NULL,NULL,NULL,900);
        SELECT setval('system.market_data_id_seq', 9600);
        """,
        db="zenith_parity_seed",
    )
    yield


def get(pair, path, token=USER_TOK, **kw):
    return pair.call("GET", path, token=token, **kw)


# ---------------------------------------------------------------------------
# GET /api/sources/
# ---------------------------------------------------------------------------


@pytest.mark.covers(LIST)
def test_list_happy(pair):
    get(pair, "/api/sources/").assert_same()


@pytest.mark.covers(LIST)
def test_list_type_news(pair):
    get(pair, "/api/sources/", params={"type": "news"}).assert_same()


@pytest.mark.covers(LIST)
def test_list_type_video(pair):
    get(pair, "/api/sources/", params={"type": "video"}).assert_same()


@pytest.mark.covers(LIST)
def test_list_type_unknown(pair):
    get(pair, "/api/sources/", params={"type": "nope"}).assert_same()


@pytest.mark.covers(LIST)
def test_list_other_user_defaults(pair):
    get(pair, "/api/sources/", token=OTHER_TOK).assert_same()


@pytest.mark.covers(LIST)
def test_list_requires_auth(pair):
    pair.call("GET", "/api/sources/").assert_same()


# ---------------------------------------------------------------------------
# GET /api/sources/subscribed
# ---------------------------------------------------------------------------


@pytest.mark.covers(SUB)
def test_subscribed_happy(pair):
    get(pair, "/api/sources/subscribed").assert_same()


@pytest.mark.covers(SUB)
def test_subscribed_other_user(pair):
    get(pair, "/api/sources/subscribed", token=OTHER_TOK).assert_same()


@pytest.mark.covers(SUB)
def test_subscribed_type_news(pair):
    get(pair, "/api/sources/subscribed", params={"type": "news"}).assert_same()


@pytest.mark.covers(SUB)
def test_subscribed_requires_auth(pair):
    pair.call("GET", "/api/sources/subscribed").assert_same()


# ---------------------------------------------------------------------------
# POST /api/sources/{source_id}/subscribe
# ---------------------------------------------------------------------------


@pytest.mark.covers(SUBSC)
def test_subscribe_resubscribe(pair):
    pair.call("POST", "/api/sources/9004/subscribe", token=USER_TOK,
              tables=SUB_TABLES, ignore_columns=SUB_TS).assert_same()


@pytest.mark.covers(SUBSC)
def test_subscribe_implicit(pair):
    pair.call("POST", "/api/sources/9001/subscribe", token=USER_TOK,
              tables=SUB_TABLES, ignore_columns=SUB_TS).assert_same()


@pytest.mark.covers(SUBSC)
def test_subscribe_not_found(pair):
    pair.call("POST", "/api/sources/999999/subscribe", token=USER_TOK,
              tables=SUB_TABLES).assert_same()


@pytest.mark.covers(SUBSC)
def test_subscribe_bad_id(pair):
    pair.call("POST", "/api/sources/abc/subscribe", token=USER_TOK).assert_same()


@pytest.mark.covers(SUBSC)
def test_subscribe_requires_auth(pair):
    pair.call("POST", "/api/sources/9001/subscribe").assert_same()


# ---------------------------------------------------------------------------
# POST /api/sources/{source_id}/unsubscribe
# ---------------------------------------------------------------------------


@pytest.mark.covers(UNSUB)
def test_unsubscribe_happy(pair):
    pair.call("POST", "/api/sources/9001/unsubscribe", token=USER_TOK,
              tables=SUB_TABLES, ignore_columns=SUB_TS).assert_same()


@pytest.mark.covers(UNSUB)
def test_unsubscribe_idempotent(pair):
    pair.call("POST", "/api/sources/9004/unsubscribe", token=USER_TOK,
              tables=SUB_TABLES, ignore_columns=SUB_TS).assert_same()


@pytest.mark.covers(UNSUB)
def test_unsubscribe_not_found(pair):
    pair.call("POST", "/api/sources/999999/unsubscribe", token=USER_TOK,
              tables=SUB_TABLES).assert_same()


@pytest.mark.covers(UNSUB)
def test_unsubscribe_requires_auth(pair):
    pair.call("POST", "/api/sources/9001/unsubscribe").assert_same()


# ---------------------------------------------------------------------------
# PUT /api/sources/{source_id}/settings
# ---------------------------------------------------------------------------


@pytest.mark.covers(SETT)
def test_settings_set_both(pair):
    pair.call("PUT", "/api/sources/9001/settings", token=USER_TOK,
              json_body={"user_category": "DeFi", "retention_days": 30},
              tables=SUB_TABLES, ignore_columns=SUB_TS).assert_same()


@pytest.mark.covers(SETT)
def test_settings_reset_both(pair):
    pair.call("PUT", "/api/sources/9006/settings", token=USER_TOK,
              json_body={"user_category": None, "retention_days": None},
              tables=SUB_TABLES, ignore_columns=SUB_TS).assert_same()


@pytest.mark.covers(SETT)
def test_settings_absent_fields_unchanged(pair):
    pair.call("PUT", "/api/sources/9006/settings", token=USER_TOK,
              json_body={"user_category": "X"},
              tables=SUB_TABLES, ignore_columns=SUB_TS).assert_same()


@pytest.mark.covers(SETT)
@pytest.mark.parametrize("days", [0, 91, "abc", 2.5])
def test_settings_bad_retention(pair, days):
    pair.call("PUT", "/api/sources/9001/settings", token=USER_TOK,
              json_body={"retention_days": days},
              tables=SUB_TABLES).assert_same()


@pytest.mark.covers(SETT)
def test_settings_missing_body(pair):
    pair.call("PUT", "/api/sources/9001/settings", token=USER_TOK,
              tables=SUB_TABLES).assert_same()


@pytest.mark.covers(SETT)
def test_settings_not_found(pair):
    pair.call("PUT", "/api/sources/999999/settings", token=USER_TOK,
              json_body={"user_category": "X"},
              tables=SUB_TABLES).assert_same()


@pytest.mark.covers(SETT)
def test_settings_requires_auth(pair):
    pair.call("PUT", "/api/sources/9001/settings",
              json_body={"user_category": "X"}).assert_same()


# ---------------------------------------------------------------------------
# DELETE /api/sources/{source_id}
# ---------------------------------------------------------------------------


@pytest.mark.covers(DEL)
def test_delete_orphan(pair):
    pair.call("DELETE", "/api/sources/9007", token=USER_TOK,
              tables=SRC_TABLES, ignore_columns=SUB_TS).assert_same()


@pytest.mark.covers(DEL)
def test_delete_shared_stays(pair):
    pair.call("DELETE", "/api/sources/9006", token=USER_TOK,
              tables=SRC_TABLES, ignore_columns=SUB_TS).assert_same()


@pytest.mark.covers(DEL)
def test_delete_system_400(pair):
    pair.call("DELETE", "/api/sources/9001", token=USER_TOK,
              tables=SRC_TABLES).assert_same()


@pytest.mark.covers(DEL)
def test_delete_not_found(pair):
    pair.call("DELETE", "/api/sources/999999", token=USER_TOK,
              tables=SRC_TABLES).assert_same()


@pytest.mark.covers(DEL)
def test_delete_requires_auth(pair):
    pair.call("DELETE", "/api/sources/9007").assert_same()


# ---------------------------------------------------------------------------
# GET /api/market-data
# ---------------------------------------------------------------------------


@pytest.mark.covers(MD)
def test_market_data_default(pair):
    get(pair, "/api/market-data").assert_same()


@pytest.mark.covers(MD)
@pytest.mark.parametrize("hours,rows", [("1", 1), ("48", 4), ("0", 0), ("-5", 0)])
def test_market_data_hours(pair, hours, rows):
    get(pair, "/api/market-data", params={"hours": hours}).assert_same()


@pytest.mark.covers(MD)
def test_market_data_bad_hours(pair):
    get(pair, "/api/market-data", params={"hours": "abc"}).assert_same()


@pytest.mark.covers(MD)
def test_market_data_requires_auth(pair):
    pair.call("GET", "/api/market-data").assert_same()
