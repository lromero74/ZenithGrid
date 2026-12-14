"""Differential parity for the permission gates on four mutating routes.

  POST   /api/transfers                  (Python: require_permission orders:write)
  DELETE /api/transfers/{transfer_id}    (orders:write)
  POST   /api/sessions/terminate         (preferences:write)
  POST   /api/sessions/terminate-others  (preferences:write)

Until this file landed the routes were pinned to Python because the Rust
handlers had no `require_permission`. Every scenario here compares the
response AND the whole resulting table (a stray write fails the test).

What Python does, and Rust must reproduce:
- The permission dependency resolves BEFORE body validation, path validation
  and the handler's 404: a caller without the permission gets
  403 `Permission required: <perm>` for a garbage body, a bad or missing id,
  or an id that exists, and nothing changes.
- Superusers bypass the permission (they hold no role at all in the seed) but
  NOT ownership: transfers stay scoped to the caller, sessions too.
- orders:write and preferences:write are distinct: a user holding only one of
  them is refused on the other pair of routes.
- Create needs an account the caller OWNS (404 `Account not found` for members
  with the permission, strangers, and superusers); delete is user_id-scoped
  (404 `Transfer not found` for another user's row, even on the caller's own
  account); sessions only ever touch the caller's own rows and silently skip
  the caller's current session, foreign ids and unknown ids.

Fixture (applied on top of the shared seed, for every test in this file):
  user 4 (OTHER)  viewer + PrefsOnly group: preferences:write, NOT orders:write
  user 6          OrdersOnly group: orders:write, NOT preferences:write; owns
                  accounts 20 and 22; ACTIVE manager member of account 1
  user 7          no group at all: owns account 21, holds neither permission
  user 1 (ADMIN)  superuser with no role: owns the sessions below
"""

import dataclasses
from datetime import datetime

import pytest

import harness
import pgcluster
import seed

ADMIN, USER, OTHER = seed.ADMIN_ID, seed.USER_ID, seed.OTHER_ID
ORDERS_ONLY = seed.EXPIRED_MEMBER_ID  # user 6
NO_ROLE = seed.BLOCKED_TARGET_ID  # user 7

TR_CREATE = "POST /api/transfers"
TR_DELETE = "DELETE /api/transfers/{transfer_id}"
SESS_TERM = "POST /api/sessions/terminate"
SESS_TERM_OTHERS = "POST /api/sessions/terminate-others"

TRANSFERS = ["reporting.account_transfers"]
SESSIONS = ["auth.active_sessions"]
MISSING = harness.MISSING

T0 = seed.T0.strftime("%Y-%m-%d %H:%M:%S")
FAR = seed.FAR_FUTURE.strftime("%Y-%m-%d %H:%M:%S")
PAST = seed.PAST.strftime("%Y-%m-%d %H:%M:%S")


def _sid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012x}"


# Sessions added by the fixture (the shared seed keeps USER's three and
# OTHER's 010/011).
A_CUR, A_NULL, A_ENDED, A_STALE = _sid(0xA1), _sid(0xA2), _sid(0xA3), _sid(0xA4)  # ADMIN
B1, B2 = _sid(0xB1), _sid(0xB2)  # user 6
C1, C2 = _sid(0xC1), _sid(0xC2)  # user 7
O10, O11 = "00000000-0000-4000-8000-000000000010", "00000000-0000-4000-8000-000000000011"  # OTHER

GATE_SQL = f"""
INSERT INTO auth.roles (id, name, description, is_system, requires_mfa, created_at) VALUES
  (20, 'orders-only', NULL, false, false, '{T0}'), (21, 'prefs-only', NULL, false, false, '{T0}');
INSERT INTO auth.groups (id, name, description, is_system, created_at) VALUES
  (20, 'OrdersOnly', NULL, false, '{T0}'), (21, 'PrefsOnly', NULL, false, '{T0}');
INSERT INTO auth.role_permissions (role_id, permission_id) VALUES (20, 9), (21, 8);
INSERT INTO auth.group_roles (group_id, role_id) VALUES (20, 20), (21, 21);
INSERT INTO auth.user_groups (user_id, group_id) VALUES ({ORDERS_ONLY}, 20), ({OTHER}, 21);
UPDATE auth.account_memberships SET expires_at = NULL WHERE id = 2;
INSERT INTO trading.accounts (id, user_id, name, type, is_default, is_active, exchange, created_at,
  updated_at, is_paper_trading) VALUES
  (20, {ORDERS_ONLY}, 'Orders CB', 'cex', true, true, 'coinbase', '{T0}', '{T0}', false),
  (22, {ORDERS_ONLY}, 'Orders CB 2', 'cex', false, true, 'coinbase', '{T0}', '{T0}', false),
  (21, {NO_ROLE}, 'NoRole CB', 'cex', true, true, 'coinbase', '{T0}', '{T0}', false);
INSERT INTO reporting.account_transfers (id, user_id, account_id, transfer_type, amount, currency,
  amount_usd, occurred_at, source, created_at) VALUES
  (20, {ORDERS_ONLY}, 20, 'deposit', 20.0, 'USD', 20.0, '2026-09-03 12:00:00', 'manual', '{T0}'),
  (22, {ORDERS_ONLY}, 22, 'deposit', 22.0, 'USD', 22.0, '2026-09-03 13:00:00', 'manual', '{T0}'),
  (21, {NO_ROLE}, 21, 'deposit', 21.0, 'USD', 21.0, '2026-09-03 14:00:00', 'manual', '{T0}'),
  (30, {USER}, {seed.INACTIVE_ACCOUNT}, 'withdrawal', 30.0, 'USD', 30.0, '2026-09-04 12:00:00', 'manual', '{T0}'),
  (40, {ADMIN}, {seed.USER_ACCOUNT}, 'deposit', 40.0, 'USD', 40.0, '2026-09-05 12:00:00', 'manual', '{T0}'),
  (50, {ADMIN}, {seed.ADMIN_ACCOUNT}, 'deposit', 50.0, 'USD', 50.0, '2026-09-06 12:00:00', 'manual', '{T0}');
INSERT INTO auth.active_sessions (id, user_id, session_id, ip_address, user_agent, created_at, expires_at,
  ended_at, is_active) VALUES
  (101, {ADMIN}, '{A_CUR}', NULL, NULL, '2026-09-10 10:00:00', '{FAR}', NULL, true),
  (102, {ADMIN}, '{A_NULL}', NULL, NULL, '2026-09-10 11:00:00', NULL, NULL, true),
  (103, {ADMIN}, '{A_ENDED}', NULL, NULL, '2026-09-10 12:00:00', '{FAR}', '2026-09-11 00:00:00', false),
  (104, {ADMIN}, '{A_STALE}', NULL, NULL, '2026-09-10 13:00:00', '{PAST}', NULL, true),
  (111, {ORDERS_ONLY}, '{B1}', NULL, NULL, '2026-09-10 10:00:00', '{FAR}', NULL, true),
  (112, {ORDERS_ONLY}, '{B2}', NULL, NULL, '2026-09-10 11:00:00', '{FAR}', NULL, true),
  (121, {NO_ROLE}, '{C1}', NULL, NULL, '2026-09-10 10:00:00', '{FAR}', NULL, true),
  (122, {NO_ROLE}, '{C2}', NULL, NULL, '2026-09-10 11:00:00', '{FAR}', NULL, true);
"""


@pytest.fixture(autouse=True)
def gate_seed(pair, monkeypatch):
    reset = pair.reset

    def reset_with_gate_rows():
        reset()
        pgcluster.psql(GATE_SQL, pair.run_db)

    monkeypatch.setattr(pair, "reset", reset_with_gate_rows)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def tok(user, sid=None):
    return None if user is None else seed.token(user, session_id=sid)


def _is_recent(ts: str) -> bool:
    from app.utils.timeutil import utcnow

    return abs((utcnow() - datetime.fromisoformat(ts)).total_seconds()) < 86400


def _norm_sessions(db):
    """ended_at stamped with the wall clock differs per side: keep only whether
    it was set to "now"; fixed values (the stale-expiry rows copy expires_at,
    fixtures carry constants) stay exact so a wrong timestamp still fails."""
    if db is None:
        return None
    rows = []
    for row in db["auth.active_sessions"]:
        row = dict(row)
        if row["ended_at"] is not None and _is_recent(row["ended_at"]):
            row["ended_at"] = "<now>"
        rows.append(row)
    return {"auth.active_sessions": sorted(rows, key=lambda r: r["id"])}


def sess_call(pair, method, path, user, sid=None, **kw):
    res = pair.call(method, path, token=tok(user, sid), tables=SESSIONS, **kw)
    return dataclasses.replace(res, py_db=_norm_sessions(res.py_db), rs_db=_norm_sessions(res.rs_db))


def assert_unchanged(pair, res, tables, mask=(), norm=lambda d: d):
    """Both backends left the tables exactly as the fixture seeded them."""
    pair.reset()
    base = norm(harness.snapshot(pair.run_db, tables, mask))
    assert res.py_db == base, "python changed rows"
    assert res.rs_db == base, "rust changed rows"


def assert_denied(res, perm):
    res.assert_same()
    assert res.py.status == 403
    assert res.py.json == {"detail": f"Permission required: {perm}"}


def assert_detail(res, status, detail):
    res.assert_same()
    assert res.py.status == status
    assert res.py.json == {"detail": detail}


def rows(db, table, key="id"):
    return {r[key]: r for r in db[table]}


# Valid-JSON bodies that fail (or pass) validation: the gate must win over all.
GARBAGE_BODIES = [
    pytest.param({}, id="empty-object"),
    pytest.param({"account_id": "abc"}, id="bad-account-id"),
    pytest.param([], id="array"),
    pytest.param("text", id="string"),
    pytest.param(None, id="json-null"),
    pytest.param(MISSING, id="no-body"),
    pytest.param({"account_id": 1, "transfer_type": "x", "amount": -1, "currency": "",
                  "occurred_at": "bogus"}, id="every-field-invalid"),
]

GOOD = {"account_id": seed.USER_ACCOUNT, "transfer_type": "deposit", "amount": 100.0,
        "currency": "USD", "amount_usd": 100.0, "occurred_at": "2026-09-01T00:00:00"}

TR_MASK = ["created_at"]


def create_transfer(pair, user, body=MISSING):
    return pair.call("POST", "/api/transfers", token=tok(user), json_body=body, tables=TRANSFERS,
                     ignore={"created_at"}, ignore_columns=TR_MASK)


def delete_transfer(pair, user, tid):
    return pair.call("DELETE", f"/api/transfers/{tid}", token=tok(user), tables=TRANSFERS,
                     ignore_columns=TR_MASK)


def new_ids(res):
    base_ids = {1, 2, 20, 21, 22, 30, 40, 50}
    py_new = {r["id"] for r in res.py_db["reporting.account_transfers"]} - base_ids
    rs_new = {r["id"] for r in res.rs_db["reporting.account_transfers"]} - base_ids
    assert py_new == rs_new
    return py_new


# ---------------------------------------------------------------------------
# POST /api/transfers
# ---------------------------------------------------------------------------

@pytest.mark.covers(TR_CREATE)
@pytest.mark.parametrize("user,account", [
    pytest.param(USER, seed.USER_ACCOUNT, id="trader-role"),
    pytest.param(ORDERS_ONLY, 20, id="orders-only-group"),
    pytest.param(ORDERS_ONLY, 22, id="orders-only-second-account"),
    pytest.param(USER, seed.INACTIVE_ACCOUNT, id="trader-second-account-inactive"),
    pytest.param(ADMIN, seed.ADMIN_ACCOUNT, id="superuser-bypass"),
])
def test_create_permitted(pair, user, account):
    res = create_transfer(pair, user, dict(GOOD, account_id=account))
    res.assert_same()
    assert res.py.status == 200
    assert res.py.json["account_id"] == account and res.py.json["source"] == "manual"
    (new_id,) = new_ids(res)
    created = rows(res.py_db, TRANSFERS[0])[new_id]
    assert created["user_id"] == user and created["account_id"] == account


@pytest.mark.covers(TR_CREATE)
@pytest.mark.parametrize("user", [
    pytest.param(OTHER, id="prefs-only-viewer"),
    pytest.param(NO_ROLE, id="owner-without-role"),
])
@pytest.mark.parametrize("body", [pytest.param("owned", id="valid-body")] + GARBAGE_BODIES)
def test_create_denied_whatever_the_body(pair, user, body):
    if body == "owned":
        # A perfectly valid request: user 7's own account, member account 1 for OTHER.
        body = dict(GOOD, account_id=21 if user == NO_ROLE else seed.USER_ACCOUNT)
    res = create_transfer(pair, user, body)
    assert_denied(res, "orders:write")
    assert_unchanged(pair, res, TRANSFERS, TR_MASK)


@pytest.mark.covers(TR_CREATE)
@pytest.mark.parametrize("account", [999, 20, 21])
def test_create_denied_precedes_account_404(pair, account):
    res = create_transfer(pair, NO_ROLE, dict(GOOD, account_id=account))
    assert_denied(res, "orders:write")
    assert_unchanged(pair, res, TRANSFERS, TR_MASK)


@pytest.mark.covers(TR_CREATE)
@pytest.mark.parametrize("user,account,why", [
    pytest.param(ORDERS_ONLY, seed.USER_ACCOUNT, "active manager member with orders:write", id="manager-member"),
    pytest.param(USER, seed.ADMIN_ACCOUNT, "stranger", id="stranger-trader"),
    pytest.param(ADMIN, seed.USER_ACCOUNT, "superuser bypasses the permission, not ownership", id="superuser"),
    pytest.param(ORDERS_ONLY, 21, "another user's account", id="foreign-account"),
    pytest.param(USER, 20, "another user's account", id="foreign-account-2"),
    pytest.param(USER, 999, "missing account", id="missing-account"),
    pytest.param(USER, 0, "account id 0", id="account-zero"),
    pytest.param(USER, -1, "negative account id", id="account-negative"),
])
def test_create_requires_owned_account(pair, user, account, why):
    res = create_transfer(pair, user, dict(GOOD, account_id=account))
    assert_detail(res, 404, "Account not found")
    assert_unchanged(pair, res, TRANSFERS, TR_MASK)


@pytest.mark.covers(TR_CREATE)
def test_create_body_validation_precedes_ownership(pair):
    """Body errors (422) come before the handler's account check (404)."""
    res = create_transfer(pair, USER, dict(GOOD, account_id=seed.ADMIN_ACCOUNT, amount=-1))
    res.assert_same()
    assert res.py.status == 422
    assert_unchanged(pair, res, TRANSFERS, TR_MASK)


@pytest.mark.covers(TR_CREATE)
@pytest.mark.parametrize("body", [
    pytest.param({**GOOD, "amount_usd": None}, id="amount-usd-null"),
    pytest.param({k: v for k, v in GOOD.items() if k != "amount_usd"}, id="amount-usd-omitted"),
    pytest.param({**GOOD, "amount_usd": 0}, id="amount-usd-zero"),
    pytest.param({**GOOD, "amount_usd": 0.0000001}, id="amount-usd-tiny"),
    pytest.param({**GOOD, "amount": 1e-9}, id="amount-tiny"),
    pytest.param({**GOOD, "amount": 123456789.123456789}, id="amount-large"),
    pytest.param({**GOOD, "currency": "X"}, id="currency-one-char"),
    pytest.param({**GOOD, "currency": "ABCDEFGHIJ"}, id="currency-ten-chars"),
    pytest.param({**GOOD, "currency": "usd"}, id="currency-lowercase-kept"),
    pytest.param({**GOOD, "transfer_type": "withdrawal"}, id="withdrawal"),
    pytest.param({**GOOD, "occurred_at": "2026-09-01"}, id="date-only"),
    pytest.param({**GOOD, "occurred_at": "2026-09-01 12:30:45"}, id="space-separated"),
    pytest.param({**GOOD, "occurred_at": "2026-09-01T12:30:45.123456"}, id="microseconds"),
    pytest.param({**GOOD, "occurred_at": "2026-09-01T12:30:45Z"}, id="utc-z-aware"),
    pytest.param({**GOOD, "occurred_at": "2026-09-01T12:30:45+02:00"}, id="offset-aware"),
    pytest.param({**GOOD, "occurred_at": 1725148800}, id="unix-int"),
    pytest.param({**GOOD, "occurred_at": 1725148800.5}, id="unix-float"),
    pytest.param({**GOOD, "occurred_at": 1725148800123}, id="unix-milliseconds"),
    pytest.param({**GOOD, "extra_field": 1}, id="unknown-field-ignored"),
])
def test_create_field_variants(pair, body):
    res = create_transfer(pair, USER, body)
    res.assert_same()
    assert res.py.status == 200
    (new_id,) = new_ids(res)
    assert rows(res.py_db, TRANSFERS[0])[new_id]["user_id"] == USER


@pytest.mark.covers(TR_CREATE)
@pytest.mark.parametrize("raw", [
    pytest.param(None, id="null"),
    pytest.param([], id="array"),
    pytest.param({}, id="object"),
    pytest.param(True, id="bool-true"),
    pytest.param(False, id="bool-false"),
    pytest.param("", id="empty-string"),
    pytest.param("2026-13-45", id="bad-month"),
    pytest.param("x", id="short-garbage"),
])
def test_create_invalid_occurred_at_is_422(pair, raw):
    res = create_transfer(pair, USER, {**GOOD, "occurred_at": raw})
    res.assert_same()
    assert res.py.status == 422
    assert_unchanged(pair, res, TRANSFERS, TR_MASK)


@pytest.mark.covers(TR_CREATE)
@pytest.mark.parametrize("raw,stored", [
    pytest.param("2026-09-01T12:30:45+02:00", "2026-09-01T10:30:45", id="offset"),
    pytest.param("2026-09-01T12:30:45-05:00", "2026-09-01T17:30:45", id="negative-offset"),
    pytest.param("2026-09-01T12:30:45Z", "2026-09-01T12:30:45", id="zulu"),
    pytest.param(1725148800, "2024-09-01T00:00:00", id="unix"),
    pytest.param("2026-09-01T12:30:45", "2026-09-01T12:30:45", id="naive-unchanged"),
])
def test_create_stores_naive_utc(pair, raw, stored):
    """Aware inputs are converted to UTC, not 500 (Python bug fixed in both backends)."""
    res = create_transfer(pair, USER, {**GOOD, "occurred_at": raw})
    res.assert_same()
    assert res.py.status == 200 and res.py.json["occurred_at"] == stored
    (new_id,) = new_ids(res)
    assert rows(res.py_db, TRANSFERS[0])[new_id]["occurred_at"] == stored


@pytest.mark.covers(TR_CREATE)
@pytest.mark.parametrize("account", [99999999999999999999, 2 ** 31, 2 ** 40, -(2 ** 31) - 1])
def test_create_account_id_beyond_int4_is_a_generic_500(pair, account):
    """Both backends fail at the integer-column bind (asyncpg int4 overflow); nothing is written."""
    res = create_transfer(pair, USER, dict(GOOD, account_id=account))
    res.assert_same()
    assert res.py.status == 500
    assert_unchanged(pair, res, TRANSFERS, TR_MASK)


@pytest.mark.covers(TR_CREATE)
@pytest.mark.parametrize("body", [pytest.param(GOOD, id="valid"), pytest.param({}, id="garbage")])
def test_create_requires_auth(pair, body):
    res = create_transfer(pair, None, body)
    res.assert_same()
    assert_unchanged(pair, res, TRANSFERS, TR_MASK)


# ---------------------------------------------------------------------------
# DELETE /api/transfers/{transfer_id}
# ---------------------------------------------------------------------------

@pytest.mark.covers(TR_DELETE)
@pytest.mark.parametrize("user,tid", [
    pytest.param(USER, 1, id="trader-role"),
    pytest.param(ORDERS_ONLY, 20, id="orders-only-group"),
    pytest.param(ORDERS_ONLY, 22, id="orders-only-second-account"),
    pytest.param(USER, 30, id="trader-second-account-inactive"),
    pytest.param(ADMIN, 50, id="superuser-bypass-own-row"),
    pytest.param(ADMIN, 40, id="superuser-own-row-on-foreign-account"),
])
def test_delete_permitted(pair, user, tid):
    res = delete_transfer(pair, user, tid)
    assert_detail(res, 200, "Transfer deleted")
    pair.reset()
    before = {r["id"] for r in harness.snapshot(pair.run_db, TRANSFERS, TR_MASK)[TRANSFERS[0]]}
    for db in (res.py_db, res.rs_db):
        after = {r["id"] for r in db[TRANSFERS[0]]}
        assert before - after == {tid}, "exactly the requested row is gone"
        assert after - before == set()


@pytest.mark.covers(TR_DELETE)
@pytest.mark.parametrize("user", [
    pytest.param(OTHER, id="prefs-only-viewer"),
    pytest.param(NO_ROLE, id="owner-without-role"),
])
@pytest.mark.parametrize("tid", [
    pytest.param("21", id="own-row"),
    pytest.param("1", id="foreign-row"),
    pytest.param("999", id="missing-row"),
    pytest.param("abc", id="non-numeric-id"),
    pytest.param("0", id="zero"),
    pytest.param("-1", id="negative"),
    pytest.param("1.5", id="float-id"),
    pytest.param("99999999999999999999", id="beyond-int4"),
])
def test_delete_denied_whatever_the_id(pair, user, tid):
    res = delete_transfer(pair, user, tid)
    assert_denied(res, "orders:write")
    assert_unchanged(pair, res, TRANSFERS, TR_MASK)


@pytest.mark.covers(TR_DELETE)
@pytest.mark.parametrize("user,tid,why", [
    pytest.param(USER, 40, "ADMIN's row sitting on USER's own account", id="foreign-row-on-own-account"),
    pytest.param(ADMIN, 1, "superuser bypasses the permission, not row scoping", id="superuser"),
    pytest.param(ORDERS_ONLY, 1, "another user's row", id="orders-only-foreign"),
    pytest.param(ORDERS_ONLY, 21, "another user's row", id="orders-only-foreign-2"),
    pytest.param(USER, 20, "another user's row", id="trader-foreign"),
    pytest.param(USER, 22, "same owner as 20 but not ours", id="trader-foreign-second-account"),
    pytest.param(USER, 999, "missing row", id="missing"),
    pytest.param(USER, 0, "id 0", id="zero"),
    pytest.param(USER, -1, "negative id", id="negative"),
])
def test_delete_is_scoped_to_the_callers_rows(pair, user, tid, why):
    res = delete_transfer(pair, user, tid)
    assert_detail(res, 404, "Transfer not found")
    assert_unchanged(pair, res, TRANSFERS, TR_MASK)


@pytest.mark.covers(TR_DELETE)
@pytest.mark.parametrize("tid,status", [
    ("abc", 422), ("1.5", 422), ("1e3", 422),
    # Beyond int4: asyncpg overflows at the bind, the route answers the generic 500 (Rust mirrors).
    ("99999999999999999999", 500), ("2147483648", 500), ("-2147483649", 500),
])
def test_delete_bad_ids_for_a_permitted_caller(pair, tid, status):
    res = delete_transfer(pair, USER, tid)
    res.assert_same()
    assert res.py.status == status
    assert_unchanged(pair, res, TRANSFERS, TR_MASK)


@pytest.mark.covers(TR_DELETE)
def test_delete_requires_auth(pair):
    res = delete_transfer(pair, None, 1)
    res.assert_same()
    assert res.py.status == 401
    assert_unchanged(pair, res, TRANSFERS, TR_MASK)


# ---------------------------------------------------------------------------
# POST /api/sessions/terminate
# ---------------------------------------------------------------------------

def terminate(pair, user, sid, ids):
    return sess_call(pair, "POST", "/api/sessions/terminate", user, sid, json_body=ids)


def ended_sids(db):
    return {r["session_id"] for r in db["auth.active_sessions"] if r["is_active"] is False and r["ended_at"] == "<now>"}


@pytest.mark.covers(SESS_TERM)
@pytest.mark.parametrize("user,sid,ids,expected", [
    pytest.param(OTHER, O11, [O10], {O10}, id="prefs-only-ends-one"),
    pytest.param(OTHER, O11, [O10, O10], {O10}, id="duplicate-id-counted-once"),
    pytest.param(OTHER, O11, [O11, "no-such-session", O10], {O10}, id="mixed-own-unknown-valid"),
    pytest.param(ADMIN, A_CUR, [A_NULL], {A_NULL}, id="superuser-null-expiry"),
    pytest.param(ADMIN, A_CUR, [A_STALE], {A_STALE}, id="superuser-stale-but-active-row"),
    pytest.param(ADMIN, A_CUR, [A_ENDED], set(), id="already-inactive-not-counted"),
    pytest.param(ADMIN, A_CUR, [A_NULL, A_STALE, A_ENDED, A_CUR], {A_NULL, A_STALE}, id="superuser-mixed"),
    pytest.param(USER, None, [seed.SESSION_OK], {seed.SESSION_OK}, id="trader-sidless-token"),
    pytest.param(USER, None, [seed.SESSION_EXPIRED], {seed.SESSION_EXPIRED}, id="trader-expired-active-row"),
    pytest.param(USER, None, [seed.SESSION_ENDED], set(), id="trader-inactive-row"),
    pytest.param(USER, None, [], set(), id="empty-list"),
    pytest.param(USER, None, [""], set(), id="empty-string-id"),
])
def test_terminate_permitted(pair, user, sid, ids, expected):
    res = terminate(pair, user, sid, {"session_ids": ids})
    res.assert_same()
    assert res.py.status == 200 and res.py.json == {"terminated": len(expected)}
    assert ended_sids(res.py_db) == ended_sids(res.rs_db) == expected


@pytest.mark.covers(SESS_TERM)
@pytest.mark.parametrize("user,sid,ids", [
    pytest.param(OTHER, O11, [O11], id="own-current-session-skipped"),
    pytest.param(OTHER, O11, [seed.SESSION_OK], id="other-users-session-skipped"),
    pytest.param(OTHER, O11, [B1, C1, A_CUR], id="three-other-users-sessions-skipped"),
    pytest.param(OTHER, O11, ["no-such-session"], id="unknown-skipped"),
    pytest.param(ADMIN, A_CUR, [A_CUR], id="superuser-own-current-skipped"),
    pytest.param(ADMIN, A_CUR, [seed.SESSION_OK, O10, B2], id="superuser-cannot-end-others-sessions"),
])
def test_terminate_never_touches_current_or_foreign_sessions(pair, user, sid, ids):
    res = terminate(pair, user, sid, {"session_ids": ids})
    res.assert_same()
    assert res.py.status == 200 and res.py.json == {"terminated": 0}
    assert_unchanged(pair, res, SESSIONS, norm=_norm_sessions)


@pytest.mark.covers(SESS_TERM)
@pytest.mark.parametrize("user,sid,ids", [
    pytest.param(ORDERS_ONLY, B1, [B2], id="orders-only-own-other-session"),
    pytest.param(NO_ROLE, C1, [C2], id="no-role-own-other-session"),
    pytest.param(ORDERS_ONLY, B1, [seed.SESSION_OK, C2, O10], id="foreign-ids"),
    pytest.param(NO_ROLE, C1, ["no-such-session"], id="unknown-id"),
    pytest.param(NO_ROLE, C1, [C1], id="own-current-session"),
    pytest.param(NO_ROLE, C1, [], id="empty-list"),
])
def test_terminate_denied_without_preferences_write(pair, user, sid, ids):
    res = terminate(pair, user, sid, {"session_ids": ids})
    assert_denied(res, "preferences:write")
    assert_unchanged(pair, res, SESSIONS, norm=_norm_sessions)


@pytest.mark.covers(SESS_TERM)
@pytest.mark.parametrize("user,sid", [(ORDERS_ONLY, B1), (NO_ROLE, C1)])
@pytest.mark.parametrize("body", [
    pytest.param({}, id="empty-object"),
    pytest.param({"session_ids": "x"}, id="string-not-list"),
    pytest.param({"session_ids": [1]}, id="int-item"),
    pytest.param({"session_ids": None}, id="null"),
    pytest.param([], id="array"),
    pytest.param("text", id="string"),
    pytest.param(None, id="json-null"),
    pytest.param(MISSING, id="no-body"),
])
def test_terminate_denied_precedes_body_validation(pair, user, sid, body):
    res = terminate(pair, user, sid, body)
    assert_denied(res, "preferences:write")
    assert_unchanged(pair, res, SESSIONS, norm=_norm_sessions)


@pytest.mark.covers(SESS_TERM)
@pytest.mark.parametrize("body", [
    pytest.param({}, id="empty-object"),
    pytest.param({"session_ids": "x"}, id="string-not-list"),
    pytest.param({"session_ids": [1]}, id="int-item"),
    pytest.param({"session_ids": None}, id="null"),
    pytest.param([], id="array"),
    pytest.param(None, id="json-null"),
    pytest.param(MISSING, id="no-body"),
])
def test_terminate_validation_for_a_permitted_caller(pair, body):
    res = terminate(pair, OTHER, O11, body)
    res.assert_same()
    assert res.py.status == 422
    assert_unchanged(pair, res, SESSIONS, norm=_norm_sessions)


@pytest.mark.covers(SESS_TERM)
@pytest.mark.parametrize("body", [
    pytest.param({"session_ids": [O10]}, id="valid"),
    pytest.param({}, id="garbage"),
])
def test_terminate_requires_auth(pair, body):
    res = terminate(pair, None, None, body)
    res.assert_same()
    assert_unchanged(pair, res, SESSIONS, norm=_norm_sessions)


# ---------------------------------------------------------------------------
# POST /api/sessions/terminate-others
# ---------------------------------------------------------------------------

def terminate_others(pair, user, sid, **kw):
    return sess_call(pair, "POST", "/api/sessions/terminate-others", user, sid, **kw)


@pytest.mark.covers(SESS_TERM_OTHERS)
@pytest.mark.parametrize("user,sid,expected", [
    pytest.param(OTHER, O11, {O10}, id="prefs-only-keeps-current"),
    pytest.param(OTHER, O10, {O11}, id="prefs-only-other-current"),
    pytest.param(ADMIN, A_CUR, {A_NULL}, id="superuser-null-expiry-ended-stale-expired"),
    pytest.param(ADMIN, A_NULL, {A_CUR}, id="superuser-null-expiry-is-current"),
    pytest.param(USER, None, {seed.SESSION_OK}, id="trader-sidless-token"),
])
def test_terminate_others_permitted(pair, user, sid, expected):
    res = terminate_others(pair, user, sid)
    res.assert_same()
    assert res.py.status == 200 and res.py.json == {"terminated": len(expected)}
    assert ended_sids(res.py_db) == ended_sids(res.rs_db)
    assert expected <= ended_sids(res.py_db)
    mine = {r["session_id"] for r in res.py_db["auth.active_sessions"] if r["user_id"] == user}
    # Only the caller's rows changed: every other user's row equals the fixture.
    pair.reset()
    base = _norm_sessions(harness.snapshot(pair.run_db, SESSIONS))
    for db in (res.py_db, res.rs_db):
        for row, before in zip(db["auth.active_sessions"], base["auth.active_sessions"]):
            if row["session_id"] not in mine:
                assert row == before, f"foreign session changed: {row['session_id']}"


@pytest.mark.covers(SESS_TERM_OTHERS)
def test_terminate_others_persists_expiry_for_the_superuser(pair):
    """ADMIN's stale-but-active row is closed with ended_at = its expiry (PAST)."""
    res = terminate_others(pair, ADMIN, A_CUR)
    res.assert_same()
    stale = rows(res.py_db, "auth.active_sessions", "session_id")[A_STALE]
    assert stale["is_active"] is False and stale["ended_at"] == stale["expires_at"]
    assert rows(res.rs_db, "auth.active_sessions", "session_id")[A_STALE] == stale


@pytest.mark.covers(SESS_TERM_OTHERS)
@pytest.mark.parametrize("user,sid", [
    pytest.param(ORDERS_ONLY, B1, id="orders-only-group"),
    pytest.param(NO_ROLE, C1, id="no-role"),
])
@pytest.mark.parametrize("body", [
    pytest.param(MISSING, id="no-body"),
    pytest.param({"anything": 1}, id="ignored-body"),
])
def test_terminate_others_denied_without_preferences_write(pair, user, sid, body):
    res = terminate_others(pair, user, sid, json_body=body)
    assert_denied(res, "preferences:write")
    assert_unchanged(pair, res, SESSIONS, norm=_norm_sessions)


@pytest.mark.covers(SESS_TERM_OTHERS)
def test_terminate_others_requires_auth(pair):
    res = terminate_others(pair, None, None)
    res.assert_same()
    assert_unchanged(pair, res, SESSIONS, norm=_norm_sessions)


# ---------------------------------------------------------------------------
# The two permissions are distinct (swap check across both route pairs)
# ---------------------------------------------------------------------------

@pytest.mark.covers(TR_CREATE, TR_DELETE, SESS_TERM, SESS_TERM_OTHERS)
def test_each_pair_demands_its_own_permission(pair):
    # OTHER holds preferences:write only; user 6 holds orders:write only.
    sess_ok = terminate(pair, OTHER, O11, {"session_ids": [O10]})
    sess_ok.assert_same()
    assert sess_ok.py.status == 200
    transfers_denied = create_transfer(pair, OTHER, dict(GOOD))
    assert_denied(transfers_denied, "orders:write")
    sess_denied = terminate(pair, ORDERS_ONLY, B1, {"session_ids": [B2]})
    assert_denied(sess_denied, "preferences:write")
    transfers_ok = create_transfer(pair, ORDERS_ONLY, dict(GOOD, account_id=20))
    transfers_ok.assert_same()
    assert transfers_ok.py.status == 200
