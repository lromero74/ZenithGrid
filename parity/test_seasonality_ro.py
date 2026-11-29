"""Parity: GET /api/seasonality + GET /api/seasonality/check-bot served by Rust.

The sandbox blocks outbound network, so both backends degrade to the same
fetcher-failure defaults (Fear & Greed 50, no ATH data, dominance 50) as long
as no metric cache files exist — the fixture below moves the three cache
files aside for the whole module, restoring them afterwards. The non-default
indicator math is pinned by Rust unit tests in
`backend-rs/src/routes/seasonality.rs` (values verified against the real
Python `season_detector`).

What varies here, and is compared bit-for-bit: the `seasonality_enabled` /
`seasonality_last_transition` settings matrix, the auth gate, and the
check-bot allow/block messages (mode + season + progress interpolation).
POST /api/seasonality stays Python-side (writes).
"""

import pytest

import pgcluster
import seed

GET = "GET /api/seasonality"
CHECK = "GET /api/seasonality/check-bot"

CACHES = ("fear_greed_cache.json", "ath_cache.json", "btc_dominance_cache.json")


@pytest.fixture(scope="module", autouse=True)
def no_metric_caches(database):
    """Move the three metric caches aside so both backends use defaults."""
    from conftest import ROOT

    moved = []
    for name in CACHES:
        path = ROOT / name
        if path.exists():
            aside = path.with_name(name + ".parity-aside")
            path.rename(aside)
            moved.append((aside, path))
    yield
    for aside, path in moved:
        aside.rename(path)


@pytest.fixture()
def seasonality_enabled(database):
    pgcluster.psql(
        "INSERT INTO system.settings (id, key, value, value_type) VALUES "
        "(101, 'seasonality_enabled', 'true', 'bool'), "
        "(102, 'seasonality_last_transition', '2026-01-02T03:04:05', 'string')",
        db="zenith_parity_seed",
    )
    yield
    pgcluster.psql(
        "DELETE FROM system.settings WHERE key LIKE 'seasonality%'",
        db="zenith_parity_seed",
    )


def get(pair, path, user_id=seed.USER_ID, **kw):
    return pair.call("GET", path, token=seed.token(user_id), **kw)


# ---------------------------------------------------------------------------
# GET /api/seasonality
# ---------------------------------------------------------------------------


@pytest.mark.covers(GET)
def test_get_disabled_by_default(pair):
    r = get(pair, "/api/seasonality").assert_same()
    assert r.py.json["enabled"] is False
    assert r.py.json["btc_bots_allowed"] is True
    assert r.py.json["usd_bots_allowed"] is True
    assert r.py.json["last_transition"] is None


@pytest.mark.covers(GET)
def test_get_enabled_reads_settings(pair, seasonality_enabled):
    r = get(pair, "/api/seasonality").assert_same()
    assert r.py.json["enabled"] is True
    assert r.py.json["last_transition"] == "2026-01-02T03:04:05"
    mode = r.py.json["mode"]
    assert mode in ("risk_on", "risk_off")
    assert r.py.json["btc_bots_allowed"] == (mode == "risk_on")
    assert r.py.json["usd_bots_allowed"] == (mode == "risk_off")


@pytest.mark.covers(GET)
def test_get_requires_auth(pair):
    pair.call("GET", "/api/seasonality").assert_same()


# ---------------------------------------------------------------------------
# GET /api/seasonality/check-bot
# ---------------------------------------------------------------------------


@pytest.mark.covers(CHECK)
@pytest.mark.parametrize("bot_type", ["btc", "usd", "eth", "BTC"])
def test_check_bot_disabled_allows_all(pair, bot_type):
    r = get(pair, "/api/seasonality/check-bot", params={"bot_type": bot_type}).assert_same()
    assert r.py.json == {"allowed": True, "reason": None}


@pytest.mark.covers(CHECK)
@pytest.mark.parametrize("bot_type", ["btc", "usd", "eth", "BTC"])
def test_check_bot_enabled_matches_mode(pair, seasonality_enabled, bot_type):
    mode = get(pair, "/api/seasonality").py.json["mode"]
    r = get(pair, "/api/seasonality/check-bot", params={"bot_type": bot_type}).assert_same()
    if bot_type.lower() == "btc":
        assert r.py.json["allowed"] == (mode == "risk_on")
        if mode == "risk_off":
            assert "BTC bots are blocked" in r.py.json["reason"]
            assert mode.replace("_", "-") in r.py.json["reason"]
    elif bot_type.lower() == "usd":
        assert r.py.json["allowed"] == (mode == "risk_off")
        if mode == "risk_on":
            assert "USD bots are blocked" in r.py.json["reason"]
    else:
        assert r.py.json == {"allowed": True, "reason": None}


@pytest.mark.covers(CHECK)
def test_check_bot_requires_auth(pair):
    pair.call("GET", "/api/seasonality/check-bot", params={"bot_type": "btc"}).assert_same()


@pytest.mark.covers(CHECK)
def test_check_bot_missing_param_is_fastapi_422(pair):
    # Live-smoke regression (rust-0.9.62 rollback): Rust answered a plain
    # 400; both sides must answer FastAPI's 422 missing shape.
    r = get(pair, "/api/seasonality/check-bot").assert_same()
    assert r.py.status == 422
    assert r.py.json == {
        "detail": [
            {"type": "missing", "loc": ["query", "bot_type"], "msg": "Field required", "input": None}
        ]
    }


@pytest.mark.covers(CHECK)
def test_check_bot_duplicate_param_last_wins(pair):
    r = pair.call(
        "GET",
        "/api/seasonality/check-bot?bot_type=eth&bot_type=usd",
        token=seed.token(seed.USER_ID),
    ).assert_same()
    s = get(pair, "/api/seasonality/check-bot", params={"bot_type": "usd"}).assert_same()
    assert r.py.json == s.py.json
