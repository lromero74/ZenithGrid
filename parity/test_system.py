"""Parity: system/account batch.

Covers the offline-capable routes ported to backend-rs/src/routes/system.rs:
version/changelog/brand-image (system_router.py), account-value history/latest/
activity (account_value_router.py), transfers CRUD + summaries (transfers_router.py),
paper-trading balances (paper_trading_router.py), and the DB-only PropGuard
routes (prop_guard_router.py: status/reset/history).

Held python-side (ledger PYTHON_ONLY) and NOT covered here: anything needing a
live signed exchange client (account balances/aggregate/portfolio, reservations,
capture, transfers sync, PropGuard kill with its live liquidation attempt,
status/dashboard), the in-process shutdown manager + pair monitor, and the
process-local portfolio-conversion task registry behind sell-portfolio-to-base.

Offline notes (parity blocks Python's network; seed rows carry no credentials):
- Changelog builds from the same worktree git metadata on both sides; the
  `git fetch` inside a rebuild is best-effort with a timeout, so offline runs
  keep local tags. First call per process is slow (fetch timeout), later calls
  use the process-global cache.
- Paper balance reads backfill NULL rows with the defaults on both sides
  (updated_at masked, stored TEXT compared exactly).
- recent-summary's 30-day cutoff is wall-clock on both sides; seed transfers
  age out identically for the two backends.
"""

import pytest

import seed
from harness import RBAC_GAP

VERSION = "GET /api/version"
CHANGELOG = "GET /api/changelog"
BRAND_IMAGE = "GET /api/brand/images/{filename}"
AV_HISTORY = "GET /api/account-value/history"
AV_LATEST = "GET /api/account-value/latest"
AV_ACTIVITY = "GET /api/account-value/activity"
TR_LIST = "GET /api/transfers"
TR_CREATE = "POST /api/transfers"
TR_DELETE = "DELETE /api/transfers/{transfer_id}"
TR_SUMMARY = "GET /api/transfers/summary"
TR_RECENT = "GET /api/transfers/recent-summary"
PAPER_BAL = "GET /api/paper-trading/balance"
PAPER_DEP = "POST /api/paper-trading/deposit"
PAPER_RESET = "POST /api/paper-trading/reset"
PAPER_WD = "POST /api/paper-trading/withdraw"
PG_STATUS = "GET /api/propguard/{account_id}/status"
PG_RESET = "POST /api/propguard/{account_id}/reset"
PG_HIST = "GET /api/propguard/{account_id}/history"

ADMIN = seed.token(seed.ADMIN_ID)
USER = seed.token(seed.USER_ID)
OTHER = seed.token(seed.OTHER_ID)

TRANSFERS = ["reporting.account_transfers"]
ACCOUNTS = ["trading.accounts"]
RESET_TABLES = ["trading.accounts", "trading.positions", "trading.pending_orders",
                "trading.trades", "trading.signals"]
PROPSTATE = ["reporting.prop_firm_state"]
TS = ["created_at", "updated_at"]

GOOD_TRANSFER = {"account_id": 1, "transfer_type": "deposit", "amount": 100.0,
                 "currency": "USD", "amount_usd": 100.0,
                 "occurred_at": "2026-09-01T00:00:00"}


# ---------------------------------------------------------------------------
# GET /api/health, /api/health/version, /api/, /api/brand (pre-existing)
# ---------------------------------------------------------------------------

@pytest.mark.covers("GET /api/health", "GET /api/health/version")
@pytest.mark.parametrize("path", ["/api/health", "/api/health/version"])
def test_health(pair, path):
    pair.call("GET", path, ignore={"started_at"}).assert_same()


@pytest.mark.covers("GET /api/")
def test_root(pair):
    pair.call("GET", "/api/", ignore={"startup_time"}).assert_same()


@pytest.mark.covers("GET /api/brand")
def test_brand(pair):
    pair.call("GET", "/api/brand").assert_same()


# ---------------------------------------------------------------------------
# GET /api/version
# ---------------------------------------------------------------------------

@pytest.mark.covers(VERSION)
def test_version_public(pair):
    pair.call("GET", "/api/version").assert_same()


@pytest.mark.covers(VERSION)
def test_version_authed(pair):
    pair.call("GET", "/api/version", token=USER).assert_same()


# ---------------------------------------------------------------------------
# GET /api/changelog
# ---------------------------------------------------------------------------

@pytest.mark.covers(CHANGELOG)
def test_changelog_default(pair):
    pair.call("GET", "/api/changelog", token=USER).assert_same()


@pytest.mark.covers(CHANGELOG)
def test_changelog_pagination(pair):
    pair.call("GET", "/api/changelog", token=USER,
              params={"limit": 2, "offset": 1}).assert_same()


@pytest.mark.covers(CHANGELOG)
def test_changelog_refresh(pair):
    pair.call("GET", "/api/changelog", token=USER,
              params={"refresh": True}).assert_same()


@pytest.mark.covers(CHANGELOG)
def test_changelog_requires_auth(pair):
    pair.call("GET", "/api/changelog").assert_same()


@pytest.mark.covers(CHANGELOG)
@pytest.mark.parametrize("params", [{"limit": "0"}, {"limit": "abc"}, {"offset": "-1"}])
def test_changelog_bad_params(pair, params):
    pair.call("GET", "/api/changelog", token=USER, params=params).assert_same()


# ---------------------------------------------------------------------------
# GET /api/brand/images/{filename}
# ---------------------------------------------------------------------------

@pytest.mark.covers(BRAND_IMAGE)
def test_brand_image_missing(pair):
    pair.call("GET", "/api/brand/images/nope.png").assert_same()


@pytest.mark.covers(BRAND_IMAGE)
@pytest.mark.parametrize("filename", ["..", "x..y", ".hidden"])
def test_brand_image_traversal(pair, filename):
    pair.call("GET", f"/api/brand/images/{filename}").assert_same()


@pytest.mark.covers(BRAND_IMAGE)
def test_brand_image_nested_path_misses_route(pair):
    # A nested path matches neither the {filename} route nor any Rust map
    # regex, so nginx keeps it on Python, where the SPA fallback answers
    # 200 with index.html. Assert that contract directly instead of
    # assert_same (Rust has no SPA mount and honestly 404s).
    res = pair.call("GET", "/api/brand/images/sub/f.png")
    assert res.py.status == 200
    assert res.rs.status == 404


# ---------------------------------------------------------------------------
# GET /api/account-value/history
# ---------------------------------------------------------------------------

@pytest.mark.covers(AV_HISTORY)
def test_av_history_default(pair):
    pair.call("GET", "/api/account-value/history", token=USER).assert_same()


@pytest.mark.covers(AV_HISTORY)
def test_av_history_pinned_account(pair):
    pair.call("GET", "/api/account-value/history", token=USER,
              params={"account_id": seed.USER_ACCOUNT}).assert_same()


@pytest.mark.covers(AV_HISTORY)
def test_av_history_member_resolves_owner(pair):
    """OTHER shadows account 1: history resolves through the owner (user 2)."""
    pair.call("GET", "/api/account-value/history", token=OTHER,
              params={"account_id": seed.USER_ACCOUNT}).assert_same()


@pytest.mark.covers(AV_HISTORY)
def test_av_history_empty_account(pair):
    pair.call("GET", "/api/account-value/history", token=ADMIN,
              params={"account_id": seed.ADMIN_ACCOUNT}).assert_same()


@pytest.mark.covers(AV_HISTORY)
def test_av_history_unknown_account(pair):
    pair.call("GET", "/api/account-value/history", token=USER,
              params={"account_id": 999}).assert_same()


@pytest.mark.covers(AV_HISTORY)
def test_av_history_no_access(pair):
    """USER cannot see the admin's paper account snapshots."""
    pair.call("GET", "/api/account-value/history", token=USER,
              params={"account_id": seed.ADMIN_ACCOUNT}).assert_same()


@pytest.mark.covers(AV_HISTORY)
@pytest.mark.parametrize("params", [{"days": "0"}, {"days": "abc"}, {"account_id": "abc"}])
def test_av_history_bad_params(pair, params):
    pair.call("GET", "/api/account-value/history", token=USER,
              params=params).assert_same()


@pytest.mark.covers(AV_HISTORY)
def test_av_history_requires_auth(pair):
    pair.call("GET", "/api/account-value/history").assert_same()


# ---------------------------------------------------------------------------
# GET /api/account-value/latest
# ---------------------------------------------------------------------------

@pytest.mark.covers(AV_LATEST)
def test_av_latest(pair):
    pair.call("GET", "/api/account-value/latest", token=USER).assert_same()


@pytest.mark.covers(AV_LATEST)
def test_av_latest_empty(pair):
    pair.call("GET", "/api/account-value/latest", token=ADMIN).assert_same()


@pytest.mark.covers(AV_LATEST)
def test_av_latest_include_paper(pair):
    pair.call("GET", "/api/account-value/latest", token=USER,
              params={"include_paper_trading": True}).assert_same()


@pytest.mark.covers(AV_LATEST)
def test_av_latest_requires_auth(pair):
    pair.call("GET", "/api/account-value/latest").assert_same()


# ---------------------------------------------------------------------------
# GET /api/account-value/activity
# ---------------------------------------------------------------------------

@pytest.mark.covers(AV_ACTIVITY)
def test_av_activity(pair):
    pair.call("GET", "/api/account-value/activity", token=USER).assert_same()


@pytest.mark.covers(AV_ACTIVITY)
def test_av_activity_pinned(pair):
    pair.call("GET", "/api/account-value/activity", token=USER,
              params={"account_id": seed.USER_ACCOUNT, "days": 30}).assert_same()


@pytest.mark.covers(AV_ACTIVITY)
@pytest.mark.parametrize("params", [{"days": "0"}, {"days": "bogus"}, {"account_id": "999"}])
def test_av_activity_bad_params(pair, params):
    pair.call("GET", "/api/account-value/activity", token=USER,
              params=params).assert_same()


@pytest.mark.covers(AV_ACTIVITY)
def test_av_activity_requires_auth(pair):
    pair.call("GET", "/api/account-value/activity").assert_same()


# ---------------------------------------------------------------------------
# GET /api/transfers
# ---------------------------------------------------------------------------

@pytest.mark.covers(TR_LIST)
def test_transfers_list(pair):
    pair.call("GET", "/api/transfers", token=USER).assert_same()


@pytest.mark.covers(TR_LIST)
def test_transfers_list_pinned_and_paged(pair):
    pair.call("GET", "/api/transfers", token=USER,
              params={"account_id": seed.USER_ACCOUNT, "limit": 1,
                      "offset": 1}).assert_same()


@pytest.mark.covers(TR_LIST)
def test_transfers_list_date_window(pair):
    pair.call("GET", "/api/transfers", token=USER,
              params={"start": "2026-09-02T00:00:00",
                      "end": "2026-09-02T23:59:59"}).assert_same()


@pytest.mark.covers(TR_LIST)
def test_transfers_list_other_user_empty(pair):
    pair.call("GET", "/api/transfers", token=ADMIN).assert_same()


@pytest.mark.covers(TR_LIST)
@pytest.mark.parametrize("params", [{"limit": "0"}, {"limit": "501"}, {"limit": "abc"},
                                    {"offset": "-1"}, {"start": "bogus"},
                                    {"end": "bogus"}, {"account_id": "abc"}])
def test_transfers_list_bad_params(pair, params):
    pair.call("GET", "/api/transfers", token=USER, params=params).assert_same()


@pytest.mark.covers(TR_LIST)
def test_transfers_list_requires_auth(pair):
    pair.call("GET", "/api/transfers").assert_same()


# ---------------------------------------------------------------------------
# POST /api/transfers
# ---------------------------------------------------------------------------

@pytest.mark.covers(TR_CREATE)
def test_transfers_create_ok(pair):
    pair.call("POST", "/api/transfers", token=USER, json_body=dict(GOOD_TRANSFER),
              tables=TRANSFERS, ignore={"created_at"},
              ignore_columns=TS).assert_same()


@pytest.mark.covers(TR_CREATE)
def test_transfers_create_unix_timestamp(pair):
    """pydantic datetimes accept Unix timestamps."""
    body = dict(GOOD_TRANSFER, account_id=seed.ADMIN_ACCOUNT,
                occurred_at=1725148800)
    pair.call("POST", "/api/transfers", token=ADMIN, json_body=body,
              tables=TRANSFERS, ignore={"created_at"},
              ignore_columns=TS).assert_same()


@pytest.mark.covers(TR_CREATE)
@pytest.mark.parametrize("user", [OTHER, ADMIN])
def test_transfers_create_not_owned(pair, user):
    """Members and strangers get the same 404: the account must be OWNED."""
    res = pair.call("POST", "/api/transfers", token=user,
                    json_body=dict(GOOD_TRANSFER))
    # v3.60.0: the viewer (OTHER) is denied by orders:write on Python (RBAC gap).
    res.assert_rbac_gap(RBAC_GAP) if user == OTHER else res.assert_same()


@pytest.mark.covers(TR_CREATE)
def test_transfers_create_unknown_account(pair):
    pair.call("POST", "/api/transfers", token=USER,
              json_body=dict(GOOD_TRANSFER, account_id=999)).assert_same()


@pytest.mark.covers(TR_CREATE)
@pytest.mark.parametrize("body", [
    {**GOOD_TRANSFER, "transfer_type": "x"},
    {**GOOD_TRANSFER, "transfer_type": 5},
    {**GOOD_TRANSFER, "amount": 0},
    {**GOOD_TRANSFER, "amount": -5},
    {**GOOD_TRANSFER, "amount": None},
    {**GOOD_TRANSFER, "currency": ""},
    {**GOOD_TRANSFER, "currency": "TOOLONGCURR"},
    {**GOOD_TRANSFER, "amount_usd": -1},
    {**GOOD_TRANSFER, "occurred_at": "bogus"},
    {k: v for k, v in GOOD_TRANSFER.items() if k != "occurred_at"},
    {k: v for k, v in GOOD_TRANSFER.items() if k != "account_id"},
    {**GOOD_TRANSFER, "account_id": "abc"},
])
def test_transfers_create_validation(pair, body):
    pair.call("POST", "/api/transfers", token=USER,
              json_body=body).assert_same()


@pytest.mark.covers(TR_CREATE)
def test_transfers_create_empty_body(pair):
    pair.call("POST", "/api/transfers", token=USER).assert_same()


@pytest.mark.covers(TR_CREATE)
def test_transfers_create_requires_auth(pair):
    pair.call("POST", "/api/transfers", json_body=dict(GOOD_TRANSFER)).assert_same()


# ---------------------------------------------------------------------------
# DELETE /api/transfers/{transfer_id}
# ---------------------------------------------------------------------------

@pytest.mark.covers(TR_DELETE)
def test_transfers_delete_ok(pair):
    pair.call("DELETE", "/api/transfers/1", token=USER,
              tables=TRANSFERS).assert_same()


@pytest.mark.covers(TR_DELETE)
def test_transfers_delete_missing(pair):
    pair.call("DELETE", "/api/transfers/999", token=USER).assert_same()


@pytest.mark.covers(TR_DELETE)
def test_transfers_delete_other_user(pair):
    pair.call("DELETE", "/api/transfers/1", token=ADMIN).assert_same()


@pytest.mark.covers(TR_DELETE)
def test_transfers_delete_bad_id(pair):
    pair.call("DELETE", "/api/transfers/abc", token=USER).assert_same()


@pytest.mark.covers(TR_DELETE)
def test_transfers_delete_requires_auth(pair):
    pair.call("DELETE", "/api/transfers/1").assert_same()


# ---------------------------------------------------------------------------
# GET /api/transfers/summary + /recent-summary
# ---------------------------------------------------------------------------

@pytest.mark.covers(TR_SUMMARY)
def test_transfers_summary(pair):
    pair.call("GET", "/api/transfers/summary", token=USER).assert_same()


@pytest.mark.covers(TR_SUMMARY)
def test_transfers_summary_empty(pair):
    pair.call("GET", "/api/transfers/summary", token=ADMIN).assert_same()


@pytest.mark.covers(TR_SUMMARY)
@pytest.mark.parametrize("params", [{"start": "bogus"}, {"end": "bogus"},
                                    {"account_id": "abc"}])
def test_transfers_summary_bad_params(pair, params):
    pair.call("GET", "/api/transfers/summary", token=USER,
              params=params).assert_same()


@pytest.mark.covers(TR_RECENT)
def test_transfers_recent_summary(pair):
    pair.call("GET", "/api/transfers/recent-summary", token=USER).assert_same()


@pytest.mark.covers(TR_RECENT)
def test_transfers_recent_summary_empty(pair):
    pair.call("GET", "/api/transfers/recent-summary", token=ADMIN).assert_same()


@pytest.mark.covers(TR_RECENT)
def test_transfers_recent_summary_requires_auth(pair):
    pair.call("GET", "/api/transfers/recent-summary").assert_same()


# ---------------------------------------------------------------------------
# Paper trading
# ---------------------------------------------------------------------------

@pytest.mark.covers(PAPER_BAL)
def test_paper_balance_backfill(pair):
    """NULL paper_balances backfills defaults (stored TEXT compared exactly)."""
    pair.call("GET", "/api/paper-trading/balance", token=ADMIN,
              tables=ACCOUNTS, ignore_columns=["updated_at"]).assert_same()


@pytest.mark.covers(PAPER_BAL)
def test_paper_balance_missing(pair):
    pair.call("GET", "/api/paper-trading/balance", token=USER).assert_same()


@pytest.mark.covers(PAPER_BAL)
def test_paper_balance_requires_auth(pair):
    pair.call("GET", "/api/paper-trading/balance").assert_same()


@pytest.mark.covers(PAPER_DEP)
def test_paper_deposit_ok(pair):
    pair.call("POST", "/api/paper-trading/deposit", token=ADMIN,
              params={"currency": "usd", "amount": 10},
              tables=ACCOUNTS, ignore_columns=["updated_at"]).assert_same()


@pytest.mark.covers(PAPER_DEP)
@pytest.mark.parametrize("user", [USER, OTHER])
def test_paper_deposit_forbidden(pair, user):
    pair.call("POST", "/api/paper-trading/deposit", token=user,
              params={"currency": "USD", "amount": 10}).assert_same()


@pytest.mark.covers(PAPER_DEP)
@pytest.mark.parametrize("params", [{"currency": "XXX", "amount": 10},
                                    {"currency": "USD", "amount": 0},
                                    {"currency": "USD", "amount": -3}])
def test_paper_deposit_rejected(pair, params):
    pair.call("POST", "/api/paper-trading/deposit", token=ADMIN,
              params=params).assert_same()


@pytest.mark.covers(PAPER_DEP)
@pytest.mark.parametrize("params", [{"currency": "USD"}, {"amount": "10"},
                                    {"currency": "USD", "amount": "abc"}])
def test_paper_deposit_bad_params(pair, params):
    pair.call("POST", "/api/paper-trading/deposit", token=ADMIN,
              params=params).assert_same()


@pytest.mark.covers(PAPER_WD)
def test_paper_withdraw_ok(pair):
    pair.call("POST", "/api/paper-trading/withdraw", token=ADMIN,
              params={"currency": "USD", "amount": 5},
              tables=ACCOUNTS, ignore_columns=["updated_at"]).assert_same()


@pytest.mark.covers(PAPER_WD)
def test_paper_withdraw_insufficient(pair):
    pair.call("POST", "/api/paper-trading/withdraw", token=ADMIN,
              params={"currency": "USD", "amount": 999999999}).assert_same()


@pytest.mark.covers(PAPER_WD)
def test_paper_withdraw_forbidden(pair):
    pair.call("POST", "/api/paper-trading/withdraw", token=USER,
              params={"currency": "USD", "amount": 5}).assert_same()


@pytest.mark.covers(PAPER_RESET)
def test_paper_reset_ok(pair):
    pair.call("POST", "/api/paper-trading/reset", token=ADMIN,
              tables=RESET_TABLES, ignore_columns=TS).assert_same()


@pytest.mark.covers(PAPER_RESET)
def test_paper_reset_missing(pair):
    pair.call("POST", "/api/paper-trading/reset", token=USER).assert_same()


@pytest.mark.covers(PAPER_RESET)
def test_paper_reset_forbidden(pair):
    pair.call("POST", "/api/paper-trading/reset", token=OTHER).assert_same()


# ---------------------------------------------------------------------------
# PropGuard
# ---------------------------------------------------------------------------

@pytest.mark.covers(PG_STATUS)
def test_propguard_status(pair):
    pair.call("GET", f"/api/propguard/{seed.PROP_ACCOUNT}/status",
              token=ADMIN).assert_same()


@pytest.mark.covers(PG_STATUS)
def test_propguard_status_not_initialized(pair):
    pair.call("GET", f"/api/propguard/{seed.PROP_NOSTATE_ACCOUNT}/status",
              token=ADMIN).assert_same()


@pytest.mark.covers(PG_STATUS)
def test_propguard_status_not_prop(pair):
    pair.call("GET", f"/api/propguard/{seed.ADMIN_ACCOUNT}/status",
              token=ADMIN).assert_same()


@pytest.mark.covers(PG_STATUS)
@pytest.mark.parametrize("user", [USER, OTHER])
def test_propguard_status_not_owner(pair, user):
    """Membership grants do not pass: owner-only lookup."""
    pair.call("GET", f"/api/propguard/{seed.PROP_ACCOUNT}/status",
              token=user).assert_same()


@pytest.mark.covers(PG_STATUS)
def test_propguard_status_missing(pair):
    pair.call("GET", "/api/propguard/999/status", token=ADMIN).assert_same()


@pytest.mark.covers(PG_STATUS)
def test_propguard_status_bad_id(pair):
    pair.call("GET", "/api/propguard/abc/status", token=ADMIN).assert_same()


@pytest.mark.covers(PG_STATUS)
def test_propguard_status_requires_auth(pair):
    pair.call("GET", f"/api/propguard/{seed.PROP_ACCOUNT}/status").assert_same()


@pytest.mark.covers(PG_RESET)
def test_propguard_reset_ok(pair):
    pair.call("POST", f"/api/propguard/{seed.PROP_ACCOUNT}/reset", token=ADMIN,
              tables=PROPSTATE,
              ignore_columns=["updated_at", "daily_start_timestamp"]).assert_same()


@pytest.mark.covers(PG_RESET)
def test_propguard_reset_not_active(pair):
    pair.call("POST", f"/api/propguard/{seed.PROP_CALM_ACCOUNT}/reset",
              token=ADMIN).assert_same()


@pytest.mark.covers(PG_RESET)
def test_propguard_reset_no_state(pair):
    """Prop account without state: 404."""
    pair.call("POST", f"/api/propguard/{seed.PROP_NOSTATE_ACCOUNT}/reset",
              token=ADMIN).assert_same()


@pytest.mark.covers(PG_RESET)
def test_propguard_reset_unknown_account(pair):
    pair.call("POST", "/api/propguard/999/reset", token=ADMIN).assert_same()


@pytest.mark.covers(PG_RESET)
def test_propguard_reset_not_prop(pair):
    pair.call("POST", f"/api/propguard/{seed.ADMIN_ACCOUNT}/reset",
              token=ADMIN).assert_same()


@pytest.mark.covers(PG_HIST)
def test_propguard_history(pair):
    pair.call("GET", f"/api/propguard/{seed.PROP_ACCOUNT}/history",
              token=ADMIN).assert_same()


@pytest.mark.covers(PG_HIST)
def test_propguard_history_empty(pair):
    pair.call("GET", f"/api/propguard/{seed.PROP_NOSTATE_ACCOUNT}/history",
              token=ADMIN).assert_same()


@pytest.mark.covers(PG_HIST)
def test_propguard_history_not_prop(pair):
    pair.call("GET", f"/api/propguard/{seed.ADMIN_ACCOUNT}/history",
              token=ADMIN).assert_same()


@pytest.mark.covers(PG_HIST)
@pytest.mark.parametrize("params", [{"hours": "0"}, {"hours": "200"}, {"hours": "abc"}])
def test_propguard_history_bad_params(pair, params):
    pair.call("GET", f"/api/propguard/{seed.PROP_ACCOUNT}/history", token=ADMIN,
              params=params).assert_same()


@pytest.mark.covers(PG_HIST)
def test_propguard_history_requires_auth(pair):
    pair.call("GET", f"/api/propguard/{seed.PROP_ACCOUNT}/history").assert_same()
