"""Parity: /api/invitations/* in app/accounts_routers/account_sharing_router.py."""

import pytest

import seed


def retry_after_close(python_value, rust_value, slack: int = 1) -> bool:
    """Retry-After values from two back-to-back calls may straddle a second boundary."""
    try:
        return abs(int(python_value) - int(rust_value)) <= slack
    except (TypeError, ValueError):
        return False


def test_retry_after_close_allows_one_second_boundary_straddle():
    assert retry_after_close("3583", "3584")
    assert retry_after_close("3584", "3583")
    assert retry_after_close("60", "60")


def test_retry_after_close_rejects_real_differences_and_non_integers():
    assert not retry_after_close("3583", "3585")
    assert not retry_after_close("3583", None)
    assert not retry_after_close("soon", "3583")


PEND = "pend0000000000000000000000000001"
EXPIRED = "expi0000000000000000000000000002"
ACCEPTED = "acce0000000000000000000000000003"
REVOKED = "revo0000000000000000000000000004"
DECLINED = "decl0000000000000000000000000005"
OTHER = "othe0000000000000000000000000006"
BOGUS = "00000000000000000000000000000000"

INV_TABLES = ["auth.account_memberships", "auth.account_invitations", "auth.account_membership_events"]
INV_MASK = ["joined_at", "accepted_at", "declined_at", "created_at"]


@pytest.mark.covers("GET /api/invitations/pending")
@pytest.mark.parametrize("user_id", [seed.USER_ID, seed.ADMIN_ID])
def test_pending(pair, user_id):
    pair.call("GET", "/api/invitations/pending", token=seed.token(user_id)).assert_same()


@pytest.mark.covers("GET /api/invitations/pending")
def test_pending_requires_auth(pair):
    pair.call("GET", "/api/invitations/pending").assert_same()


@pytest.mark.covers("GET /api/invitations/preview/{token}")
def test_preview(pair):
    pair.call(
        "GET", f"/api/invitations/preview/{PEND}", token=seed.token(seed.USER_ID),
    ).assert_same()
    pair.call(
        "GET", f"/api/invitations/preview/{OTHER}", token=seed.token(seed.OTHER_ID),
    ).assert_same()


@pytest.mark.covers("GET /api/invitations/preview/{token}")
def test_preview_collapses_every_failure(pair):
    tok = seed.token(seed.USER_ID)
    for bad in (EXPIRED, ACCEPTED, REVOKED, DECLINED, BOGUS):
        pair.call("GET", f"/api/invitations/preview/{bad}", token=tok).assert_same()
    # Right token, wrong user: same generic error.
    pair.call("GET", f"/api/invitations/preview/{PEND}", token=seed.token(seed.OTHER_ID)).assert_same()
    pair.call("GET", f"/api/invitations/preview/{OTHER}", token=tok).assert_same()
    pair.call("GET", f"/api/invitations/preview/{PEND}").assert_same()


@pytest.mark.covers("POST /api/invitations/{token}/accept")
def test_accept(pair):
    pair.call(
        "POST", f"/api/invitations/{PEND}/accept", token=seed.token(seed.USER_ID),
        tables=INV_TABLES, ignore_columns=INV_MASK,
    ).assert_same()


@pytest.mark.covers("POST /api/invitations/{token}/accept")
def test_accept_errors(pair):
    pair.call(
        "POST", f"/api/invitations/{PEND}/accept", token=seed.token(seed.OTHER_ID),
    ).assert_same()  # email mismatch
    pair.call(
        "POST", f"/api/invitations/{EXPIRED}/accept", token=seed.token(seed.USER_ID),
    ).assert_same()
    pair.call(
        "POST", f"/api/invitations/{ACCEPTED}/accept", token=seed.token(seed.USER_ID),
    ).assert_same()
    pair.call("POST", f"/api/invitations/{BOGUS}/accept", token=seed.token(seed.USER_ID)).assert_same()
    pair.call("POST", f"/api/invitations/{PEND}/accept").assert_same()


@pytest.mark.covers("POST /api/invitations/{token}/decline")
def test_decline(pair):
    pair.call(
        "POST", f"/api/invitations/{PEND}/decline", token=seed.token(seed.USER_ID),
        tables=INV_TABLES, ignore_columns=INV_MASK,
    ).assert_same()


@pytest.mark.covers("POST /api/invitations/{token}/decline")
def test_decline_errors(pair):
    pair.call(
        "POST", f"/api/invitations/{PEND}/decline", token=seed.token(seed.OTHER_ID),
    ).assert_same()
    pair.call(
        "POST", f"/api/invitations/{DECLINED}/decline", token=seed.token(seed.USER_ID),
    ).assert_same()
    pair.call(
        "POST", f"/api/invitations/{BOGUS}/decline", token=seed.token(seed.USER_ID),
    ).assert_same()


@pytest.mark.covers("GET /api/invitations/preview/{token}")
def test_invitation_rate_limit(pair):
    """30 preview attempts per hour; the 31st is a 429 on both backends.

    Uses a dedicated user so no other scenario shares the bucket. Retry-After
    values can straddle a second boundary, so they are compared loosely.
    """
    tok = seed.token(seed.EXPIRED_MEMBER_ID)
    for _ in range(30):
        pair.call("GET", f"/api/invitations/preview/{BOGUS}", token=tok).assert_same()
    result = pair.call("GET", f"/api/invitations/preview/{BOGUS}", token=tok)
    assert result.py.status == result.rs.status == 429, (
        f"status: python={result.py.status} rust={result.rs.status}"
    )
    assert result.rs.json == result.py.json
    assert retry_after_close(result.py.headers.get("retry-after"), result.rs.headers.get("retry-after")), (
        f"retry-after: python={result.py.headers.get('retry-after')!r} "
        f"rust={result.rs.headers.get('retry-after')!r}"
    )
