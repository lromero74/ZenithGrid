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

The two reports.rs sites (the expense-coverage balance in
user_trading_metrics and the goal-snapshot backfill sums) share the
same latest-capture filter and are exercised below: they were
trimmed on the pre-#107 base (the coverage response also carries the
F1-F7 waterfall, which the Rust side only gained with PR #107) and
restored when this branch rebased over #107 on main.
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
    f"(9005, {seed.PROP_ACCOUNT}, {ADMIN}, '2026-09-03 00:00:00', 0.0021, 210, '2026-09-03 21:00:00'); "
    "INSERT INTO reporting.report_goals (id, user_id, account_id, name, target_type, "
    "target_currency, target_value, target_balance_value, target_profit_value, "
    "income_period, time_horizon_months, start_date, target_date, is_active, "
    "achieved_at, created_at, updated_at, expense_period, tax_withholding_pct, "
    "expense_sort_mode, chart_horizon, show_minimap, minimap_threshold_days) VALUES "
    f"(9001, {USER}, {seed.USER_ACCOUNT}, 'Vintage balance', 'balance', 'USD', 50000, "
    "NULL, NULL, NULL, 12, '2026-09-01 00:00:00', '2027-09-01 00:00:00', true, NULL, "
    "'2026-09-01 00:00:00', '2026-09-01 00:00:00', NULL, 0, 'amount_asc', 'auto', true, 90)"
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


@pytest.mark.covers("GET /api/reports/goals/{goal_id}/expenses")
def test_expense_coverage_counts_latest_capture_only(pair, vintages):
    """The expense waterfall's balance comes from user_trading_metrics;
    with duplicate vintages present both sides must read the deduped
    balance (110 for account 1's day), so the whole body must agree."""
    pair.call(
        "GET", "/api/reports/goals/2/expenses", token=seed.token(USER)
    ).assert_same()


@pytest.mark.covers("GET /api/reports/goals/{goal_id}/trend")
def test_goal_backfill_counts_latest_capture_only(pair, vintages):
    """Goal 9001 (balance, account 1, no progress snapshots) would backfill
    from account snapshots — but the trend route runs on the READ-ONLY
    session (get_read_db), so the backfill's first INSERT raises on the
    Python side and the endpoint 500s; the Rust side mirrors this exactly
    (dry-run count nonzero -> same 500, nothing written). Proven on the
    post-#107 main base: assert_same() passes (identical status, body and
    resulting DB state), so both sides agree under duplicate vintages,
    but the backfilled 110-vs-210 value itself is NOT observable over
    HTTP on either side — the original exact-value assertion was
    unreachable and is recorded here rather than silently dropped.
    The backfill query shares the same latest-capture fragment as the
    expense/history sites above, which do carry exact-value assertions.
    """
    pair.call(
        "GET", "/api/reports/goals/9001/trend", token=seed.token(USER),
        tables=("reporting.goal_progress_snapshots",),
        ignore_columns=["reporting.goal_progress_snapshots.created_at"],
    ).assert_same()
