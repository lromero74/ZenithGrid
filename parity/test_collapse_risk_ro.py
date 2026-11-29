"""Parity: GET /api/blacklist/collapse-risk served by Rust.

One JSON row in system.settings (coin_collapse_risk) feeds both backends.
Python keeps a 60 s in-process payload cache and the parity app is
session-scoped, so this module seeds ONE fixed payload and never changes it:
varying payloads (missing/malformed/stale) are pinned by Rust unit tests in
`backend-rs/src/routes/blacklist.rs` instead.
"""

from datetime import datetime, timedelta, timezone

import pytest

import pgcluster
import seed

ROUTE = "GET /api/blacklist/collapse-risk"


def _payload() -> str:
    import json

    computed_at = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    return json.dumps(
        {
            "computed_at": computed_at,
            "coins": {
                "btc": {"score": 7, "signals": ["s1"], "reasons": ["r1"]},
                "eth": {"score": 4, "signals": [], "reasons": []},
                "bad": {"score": "high", "signals": [], "reasons": []},
            },
        }
    )


@pytest.fixture(scope="module", autouse=True)
def seeded_payload(database):
    pgcluster.psql(
        "INSERT INTO system.settings (id, key, value, value_type) VALUES "
        f"(201, 'coin_collapse_risk', '{_payload()}', 'json')",
        db="zenith_parity_seed",
    )
    yield
    pgcluster.psql(
        "DELETE FROM system.settings WHERE key = 'coin_collapse_risk'",
        db="zenith_parity_seed",
    )


def get(pair, user_id=seed.USER_ID, **kw):
    return pair.call("GET", "/api/blacklist/collapse-risk", token=seed.token(user_id), **kw)


@pytest.mark.covers(ROUTE)
def test_collapse_risk_matches_python(pair):
    r = get(pair).assert_same()
    assert r.py.json == {
        "block_score": 5,
        "coins": {
            "BTC": {"score": 7, "signals": ["s1"], "reasons": ["r1"], "blocking": True},
            "ETH": {"score": 4, "signals": [], "reasons": [], "blocking": False},
        },
    }


@pytest.mark.covers(ROUTE)
def test_collapse_risk_requires_auth(pair):
    pair.call("GET", "/api/blacklist/collapse-risk").assert_same()
