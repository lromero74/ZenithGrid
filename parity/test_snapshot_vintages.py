"""Append-only snapshot vintages (trade-hold Phase 0): when an account is
captured more than once on the same day, every read must count only the
latest capture (max id) for that (account, day) — the Python semantics
PR #92 established. Before the Rust fix, the Rust reads SUMmed all
same-day vintages, so a re-captured day was double-counted.

Scenario (inserted per-test via the reset hook, never into the seed):
  user 2, account 1, 2026-09-03: capture 100 USD (id 9001), then a
      superseding capture 110 USD (id 9002)
  user 2, account 3, 2026-09-03: capture 40 USD (id 9003)
  user 1, account 4, 2026-09-03: capture 200 USD (id 9004), then a
      superseding capture 210 USD (id 9005)
Expected: user 2's day total is 110 + 40 = 150 (not 250), account 1
alone is 110 (not 210), user 1's day total is 210 (not 410), and the
two users never see each other's captures.

Coverage limits, recorded honestly: the two reports.rs sites (the
expense-coverage balance in user_trading_metrics and the
goal-snapshot backfill sums) use the same latest-capture filter but
cannot be isolated over HTTP on this branch — the coverage response
also carries the F1-F7 waterfall, which the Rust side only gains
with PR #107 (landing on main; test_list_expenses exercises that
endpoint and goes green when this branch rebases over it), and the
balance-goal trend backfill returns an identical read-only error on
both sides in the harness, so the backfill never runs there. The
system.rs sites below carry the exact-value assertions.
"""

import pytest

import pgcluster
import seed

USER = seed.USER_ID
ADMIN = seed.ADMIN_ID

VINTAGE_SQL = (
    "INSERT INTO reporting.account_value_snapshots (id, account_id, user_id, "
    "snapshot_date, total_value_btc, total_value_usd, created_at) VALUES "
    f"(9001, {seed.USER_ACCOUNT}, {USER}, '2026-09-03 00:00:00', 0.0010, 100, '2026-09-03 08:00:00'), "
    f"(9002, {seed.USER_ACCOUNT}, {USER}, '2026-09-03 00:00:00', 0.0011, 110, '2026-09-03 20:00:00'), "
    f"(9003, {seed.INACTIVE_ACCOUNT}, {USER}, '2026-09-03 00:00:00', 0.0004, 40, '2026-09-03 09:00:00'), "
    f"(9004, {seed.PROP_ACCOUNT}, {ADMIN}, '2026-09-03 00:00:00', 0.0020, 200, '2026-09-03 08:30:00'), "
    f"(9005, {seed.PROP_ACCOUNT}, {ADMIN}, '2026-09-03 00:00:00', 0.0021, 210, '2026-09-03 21:00:00')"
)


@pytest.fixture
def vintages(pair, monkeypatch):
    reset = pair.reset

    def reset_with_vintages():
        reset()
        pgcluster.psql(VINTAGE_SQL, pair.run_db)

    monkeypatch.setattr(pair, "reset", reset_with_vintages)


def _day(rows, date):
    return [r for r in rows if r["date"] == date]


@pytest.mark.covers("GET /api/account-value/history")
def test_history_aggregate_counts_latest_capture_only(pair, vintages):
    res = pair.call(
        "GET", "/api/account-value/history", token=seed.token(USER)
    ).assert_same()
    rows = _day(res.py.json, "2026-09-03")
    assert len(rows) == 1
    # 110 (account 1's latest) + 40 (account 3) — not 100 + 110 + 40 = 250.
    assert rows[0]["total_value_usd"] == pytest.approx(150.0)


@pytest.mark.covers("GET /api/account-value/history")
def test_history_single_account_counts_latest_capture_only(pair, vintages):
    res = pair.call(
        "GET", "/api/account-value/history", token=seed.token(USER),
        params={"account_id": seed.USER_ACCOUNT},
    ).assert_same()
    rows = _day(res.py.json, "2026-09-03")
    assert len(rows) == 1
    # The superseding capture only — not 100 + 110 = 210.
    assert rows[0]["total_value_usd"] == pytest.approx(110.0)


@pytest.mark.covers("GET /api/account-value/latest")
def test_latest_counts_latest_capture_only(pair, vintages):
    res = pair.call(
        "GET", "/api/account-value/latest", token=seed.token(USER)
    ).assert_same()
    body = res.py.json[0] if isinstance(res.py.json, list) else res.py.json
    assert body["date"] == "2026-09-03"
    assert body["total_value_usd"] == pytest.approx(150.0)


@pytest.mark.covers("GET /api/account-value/latest")
def test_latest_second_user_isolated(pair, vintages):
    """User 1's aggregate sees only their own accounts' latest captures:
    account 4's superseding 210 — not 200 + 210, and none of user 2's."""
    res = pair.call(
        "GET", "/api/account-value/latest", token=seed.token(ADMIN)
    ).assert_same()
    body = res.py.json[0] if isinstance(res.py.json, list) else res.py.json
    assert body["date"] == "2026-09-03"
    assert body["total_value_usd"] == pytest.approx(210.0)
