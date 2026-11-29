"""Parity: PUT /api/positions/soft-block-config served by Rust.

DB-only upsert on trading.soft_block_config: manager scoping (owner or
manager member, no extra permission), lax body parsing with field defaults,
422 on negative n, ORM-style no-op semantics (updated_at moves only on real
change; masked in snapshots).
"""

import pytest

import seed

PUT = "PUT /api/positions/soft-block-config"
TABLES = ("trading.soft_block_config",)
TS = ("updated_at",)


def req(pair, params, user_id=None, **kw):
    token = seed.token(user_id) if user_id is not None else None
    return pair.call("PUT", "/api/positions/soft-block-config", token=token,
                     params=params, **kw)


@pytest.mark.covers(PUT)
def test_put_owner_upsert(pair):
    r = req(pair, {"account_id": seed.USER_ACCOUNT}, seed.USER_ID,
            json_body={"enabled": True, "n": 3},
            tables=TABLES, ignore_columns=TS).assert_same()
    assert r.py.json == {"account_id": seed.USER_ACCOUNT, "enabled": True, "n": 3}
    # Same values again: still 200 and identical shape.
    r = req(pair, {"account_id": seed.USER_ACCOUNT}, seed.USER_ID,
            json_body={"enabled": True, "n": 3}).assert_same()
    assert r.py.json == {"account_id": seed.USER_ACCOUNT, "enabled": True, "n": 3}


@pytest.mark.covers(PUT)
def test_put_defaults_when_body_empty(pair):
    r = req(pair, {"account_id": seed.USER_ACCOUNT}, seed.USER_ID,
            json_body={},
            tables=TABLES, ignore_columns=TS).assert_same()
    assert r.py.json == {"account_id": seed.USER_ACCOUNT, "enabled": False, "n": 0}


@pytest.mark.covers(PUT)
def test_put_lax_coercions(pair):
    r = req(pair, {"account_id": seed.USER_ACCOUNT}, seed.USER_ID,
            json_body={"enabled": "yes", "n": "2"}).assert_same()
    assert r.py.json == {"account_id": seed.USER_ACCOUNT, "enabled": True, "n": 2}


@pytest.mark.covers(PUT)
def test_put_requires_auth(pair):
    req(pair, {"account_id": seed.USER_ACCOUNT},
        json_body={"enabled": True, "n": 1}).assert_same()


@pytest.mark.covers(PUT)
def test_put_forbidden_for_outsider(pair):
    req(pair, {"account_id": seed.USER_ACCOUNT}, seed.OTHER_ID,
        json_body={"enabled": True, "n": 1}).assert_same()


@pytest.mark.covers(PUT)
@pytest.mark.parametrize("account_id", [999, "x"])
def test_put_missing_or_bad_account(pair, account_id):
    req(pair, {"account_id": account_id}, seed.USER_ID,
        json_body={"enabled": True, "n": 1}).assert_same()


@pytest.mark.covers(PUT)
def test_put_missing_account_id(pair):
    req(pair, {}, seed.USER_ID, json_body={"enabled": True, "n": 1}).assert_same()


@pytest.mark.covers(PUT)
@pytest.mark.parametrize(
    "body",
    [
        {"enabled": True, "n": -1},
        {"enabled": [True], "n": 1},
        {"enabled": True, "n": "lots"},
        {"enabled": True, "n": 1.5},
    ],
)
def test_put_bad_body(pair, body):
    req(pair, {"account_id": seed.USER_ACCOUNT}, seed.USER_ID,
        json_body=body).assert_same()


@pytest.mark.covers(PUT)
def test_put_auth_check_precedes_value_validation(pair):
    # NO-GO fix (T-rust-softblock-put): an outsider sending n=-1 gets the
    # manager 403, not the value 422 (Python checks scope first).
    r = req(pair, {"account_id": seed.USER_ACCOUNT}, seed.OTHER_ID,
            json_body={"enabled": True, "n": -1}).assert_same()
    assert r.py.status == 403
