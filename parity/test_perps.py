"""Parity: app/position_routers/perps_router.py (INTX perpetuals surface).

The sandbox has no exchange credentials and no outbound network, so the
live-exchange success paths stay unreachable on both sides: products and
portfolio 503 at client resolution, close/modify-tp-sl 503 at the
position's account (or 404 before that). What parity pins is everything
around the money moves — auth, positions:write, path/body validation,
account_id scoping, the DB-only positions list shape, and exact error
bodies — so a wrong-broker or wrong-account regression diverges here.
"""

import pytest

import seed
from harness import MISSING

PRODUCTS = "GET /api/perps/products"
PORTFOLIO = "GET /api/perps/portfolio"
POSITIONS = "GET /api/perps/positions"
CLOSE = "POST /api/perps/positions/{position_id}/close"
MODIFY = "POST /api/perps/positions/{position_id}/modify-tp-sl"

HUGE_ID = "99999999999999999999"


def close(pair, user_id, position_id, body=MISSING):
    kw = {} if body is MISSING else {"json_body": body}
    token = None if user_id is None else seed.token(user_id)
    return pair.call("POST", f"/api/perps/positions/{position_id}/close", token=token, **kw)


def modify(pair, user_id, position_id, body=MISSING):
    kw = {} if body is MISSING else {"json_body": body}
    token = None if user_id is None else seed.token(user_id)
    return pair.call("POST", f"/api/perps/positions/{position_id}/modify-tp-sl", token=token, **kw)


# ---------------------------------------------------------------------------
# GET /api/perps/products (needs the caller's own live CEX client)
# ---------------------------------------------------------------------------


@pytest.mark.covers(PRODUCTS)
def test_products_keyless_account_503(pair):
    # User 2 owns an active real CEX account with no API keys staged.
    res = pair.call("GET", "/api/perps/products", token=seed.token(seed.USER_ID)).assert_same()
    assert res.py.status == 503


@pytest.mark.covers(PRODUCTS)
def test_products_superuser_503(pair):
    res = pair.call("GET", "/api/perps/products", token=seed.token(seed.ADMIN_ID)).assert_same()
    assert res.py.status == 503


@pytest.mark.covers(PRODUCTS)
def test_products_no_account_503(pair):
    # User 4 owns no accounts at all (shadow on account 1 does not count:
    # client resolution is owner-only).
    res = pair.call("GET", "/api/perps/products", token=seed.token(seed.OTHER_ID)).assert_same()
    assert res.py.status == 503


@pytest.mark.covers(PRODUCTS)
def test_products_requires_auth(pair):
    pair.call("GET", "/api/perps/products").assert_same()


# ---------------------------------------------------------------------------
# GET /api/perps/portfolio (client first, then the linked INTX uuid)
# ---------------------------------------------------------------------------


@pytest.mark.covers(PORTFOLIO)
def test_portfolio_keyless_account_503(pair):
    res = pair.call("GET", "/api/perps/portfolio", token=seed.token(seed.USER_ID)).assert_same()
    assert res.py.status == 503


@pytest.mark.covers(PORTFOLIO)
def test_portfolio_superuser_503(pair):
    res = pair.call("GET", "/api/perps/portfolio", token=seed.token(seed.ADMIN_ID)).assert_same()
    assert res.py.status == 503


@pytest.mark.covers(PORTFOLIO)
def test_portfolio_requires_auth(pair):
    pair.call("GET", "/api/perps/portfolio").assert_same()


# ---------------------------------------------------------------------------
# GET /api/perps/positions (DB-only: open futures on accessible accounts)
# ---------------------------------------------------------------------------


@pytest.mark.covers(POSITIONS)
def test_positions_keyless_account_503(pair):
    # The unused get_coinbase dependency resolves before the DB read, so a
    # keyless caller 503s without ever listing (the seed stages no keys).
    res = pair.call("GET", "/api/perps/positions", token=seed.token(seed.USER_ID)).assert_same()
    assert res.py.status == 503


@pytest.mark.covers(POSITIONS)
def test_positions_superuser_503(pair):
    res = pair.call("GET", "/api/perps/positions", token=seed.token(seed.ADMIN_ID)).assert_same()
    assert res.py.status == 503


@pytest.mark.covers(POSITIONS)
def test_positions_no_account_503(pair):
    # User 4 owns no accounts (shadowing account 1 does not count:
    # client resolution is owner-only).
    res = pair.call("GET", "/api/perps/positions", token=seed.token(seed.OTHER_ID)).assert_same()
    assert res.py.status == 503


@pytest.mark.covers(POSITIONS)
def test_positions_requires_auth(pair):
    pair.call("GET", "/api/perps/positions").assert_same()


# ---------------------------------------------------------------------------
# POST /api/perps/positions/{position_id}/close
# ---------------------------------------------------------------------------


@pytest.mark.covers(CLOSE)
def test_close_requires_auth(pair):
    close(pair, None, 99999, {"reason": "manual"}).assert_same()


@pytest.mark.covers(CLOSE)
def test_close_requires_positions_write(pair):
    # The viewer (user 4) holds no positions:write grant; the trader does (v3.60.0 seed).
    res = close(pair, seed.OTHER_ID, 99999, {"reason": "manual"}).assert_same()
    assert res.py.status == 403


@pytest.mark.covers(CLOSE)
def test_close_not_found(pair):
    res = close(pair, seed.ADMIN_ID, 99999, {"reason": "manual"}).assert_same()
    assert res.py.status == 404
    assert res.py.json == {"detail": "Open perps position not found"}


@pytest.mark.covers(CLOSE)
def test_close_spot_position_is_not_perps(pair):
    # 101 is an open spot position on an account the admin cannot manage:
    # the future/open/managed filters must all agree it is invisible.
    res = close(pair, seed.ADMIN_ID, 101, {"reason": "manual"}).assert_same()
    assert res.py.status == 404
    assert res.py.json == {"detail": "Open perps position not found"}


@pytest.mark.covers(CLOSE)
def test_close_bad_id(pair):
    close(pair, seed.ADMIN_ID, "abc", {"reason": "manual"}).assert_same()


@pytest.mark.covers(CLOSE)
def test_close_huge_id_500s_like_asyncpg(pair):
    res = close(pair, seed.ADMIN_ID, HUGE_ID, {"reason": "manual"}).assert_same()
    assert res.py.status == 500


@pytest.mark.covers(CLOSE)
def test_close_missing_body(pair):
    res = close(pair, seed.ADMIN_ID, 99999).assert_same()
    assert res.py.status == 422


@pytest.mark.covers(CLOSE)
def test_close_reason_must_be_string(pair):
    res = close(pair, seed.ADMIN_ID, 99999, {"reason": 5}).assert_same()
    assert res.py.status == 422


@pytest.mark.covers(CLOSE)
def test_close_reason_null_rejected(pair):
    res = close(pair, seed.ADMIN_ID, 99999, {"reason": None}).assert_same()
    assert res.py.status == 422


# ---------------------------------------------------------------------------
# POST /api/perps/positions/{position_id}/modify-tp-sl
# ---------------------------------------------------------------------------


@pytest.mark.covers(MODIFY)
def test_modify_requires_auth(pair):
    modify(pair, None, 99999, {}).assert_same()


@pytest.mark.covers(MODIFY)
def test_modify_requires_positions_write(pair):
    res = modify(pair, seed.OTHER_ID, 99999, {}).assert_same()
    assert res.py.status == 403


@pytest.mark.covers(MODIFY)
def test_modify_not_found(pair):
    res = modify(pair, seed.ADMIN_ID, 99999, {}).assert_same()
    assert res.py.status == 404
    assert res.py.json == {"detail": "Open perps position not found"}


@pytest.mark.covers(MODIFY)
def test_modify_spot_position_is_not_perps(pair):
    res = modify(pair, seed.ADMIN_ID, 101, {"tp_price": 3000.0}).assert_same()
    assert res.py.status == 404
    assert res.py.json == {"detail": "Open perps position not found"}


@pytest.mark.covers(MODIFY)
def test_modify_bad_id(pair):
    modify(pair, seed.ADMIN_ID, "abc", {}).assert_same()


@pytest.mark.covers(MODIFY)
def test_modify_huge_id_500s_like_asyncpg(pair):
    res = modify(pair, seed.ADMIN_ID, HUGE_ID, {}).assert_same()
    assert res.py.status == 500


@pytest.mark.covers(MODIFY)
def test_modify_missing_body(pair):
    res = modify(pair, seed.ADMIN_ID, 99999).assert_same()
    assert res.py.status == 422


@pytest.mark.covers(MODIFY)
def test_modify_tp_must_be_numeric(pair):
    res = modify(pair, seed.ADMIN_ID, 99999, {"tp_price": "abc"}).assert_same()
    assert res.py.status == 422


@pytest.mark.covers(MODIFY)
def test_modify_sl_must_be_numeric(pair):
    res = modify(pair, seed.ADMIN_ID, 99999, {"sl_price": [1]}).assert_same()
    assert res.py.status == 422


@pytest.mark.covers(MODIFY)
def test_modify_null_brackets_pass_validation(pair):
    # Explicit nulls mean "leave unchanged": validation passes, so the
    # missing position (not the body) is what 404s.
    res = modify(pair, seed.ADMIN_ID, 99999, {"tp_price": None, "sl_price": None}).assert_same()
    assert res.py.status == 404
