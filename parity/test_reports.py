"""Differential parity for the reports routes (Rust port of
app/routers/reports_crud_router.py + the expense/trend endpoints of
app/routers/reports_generation_router.py).

NOT covered here: POST /api/reports/preview runs the full synchronous
generation pipeline (market-data gathering, HTML render, fpdf2 PDF, AI
summary, email) and stays python-only, like automation's /test and
blacklist's /ai-review. The ledger keeps it python-side.

NOTE on POST /api/reports/generate: Python spawns a fire-and-forget asyncio
task after responding. The session-scoped test loop only resumes that task
during the NEXT test, after reset() wiped its row, so it can never affect a
snapshot — except when the next test creates a row with the same id. Hence
exactly ONE row-creating generate scenario exists and it is the LAST test in
this file; nothing after it inserts into reporting.reports.
"""

import pytest

import pgcluster
import seed

USER = seed.USER_ID  # reports:read only — writes are 403
ADMIN = seed.ADMIN_ID  # superuser — writes allowed
OTHER = seed.OTHER_ID  # no reports permissions at all

GOAL_TS = ["created_at", "updated_at", "start_date", "target_date"]
GOAL_TABLE_TS = [
    "reporting.report_goals.created_at",
    "reporting.report_goals.updated_at",
    "reporting.report_goals.start_date",
    "reporting.report_goals.target_date",
]
SCHED_TABLE_TS = [
    "reporting.report_schedules.created_at",
    "reporting.report_schedules.updated_at",
    "reporting.report_schedules.next_run_at",
]
ITEM_TABLE_TS = [
    "reporting.expense_items.created_at",
    "reporting.expense_items.updated_at",
]


def get(pair, user_id, path, **kw):
    return pair.call("GET", path, token=seed.token(user_id), **kw)


def post(pair, user_id, path, body, **kw):
    return pair.call("POST", path, token=seed.token(user_id), json_body=body, **kw)


def put(pair, user_id, path, body, **kw):
    return pair.call("PUT", path, token=seed.token(user_id), json_body=body, **kw)


def delete(pair, user_id, path, **kw):
    return pair.call("DELETE", path, token=seed.token(user_id), **kw)


@pytest.mark.covers("GET /api/reports/ai-providers")
def test_ai_providers_user(pair):
    """User 2 has claude configured; everything else unconfigured."""
    get(pair, USER, "/api/reports/ai-providers").assert_same()


@pytest.mark.covers("GET /api/reports/ai-providers")
def test_ai_providers_admin(pair):
    """Admin has no credentials: all providers unconfigured."""
    get(pair, ADMIN, "/api/reports/ai-providers").assert_same()


@pytest.mark.covers("GET /api/reports/ai-providers")
def test_ai_providers_unauth(pair):
    pair.call("GET", "/api/reports/ai-providers").assert_same()


@pytest.mark.covers("GET /api/reports/goals")
def test_list_goals(pair):
    """User 2 sees goals 4, 2, 1 (created_at DESC); goal 2's target recomputes."""
    get(pair, USER, "/api/reports/goals").assert_same()


@pytest.fixture
def linked_goals(pair, monkeypatch, request):
    reset = pair.reset
    sibling_rent = getattr(request, "param", 30)

    def reset_with_linked_goals():
        reset()
        pgcluster.psql(
            "INSERT INTO reporting.report_goals (id, user_id, account_id, name, target_type, "
            "target_currency, target_value, time_horizon_months, start_date, target_date, "
            "created_at, is_active, expense_period, link_group_id) VALUES "
            f"(201, {ADMIN}, {seed.ADMIN_ACCOUNT}, 'Linked budget', 'expenses', 'USD', 30, 12, "
            "'2026-09-01', '2027-09-01', '2026-09-01', true, 'monthly', 'budget-group'), "
            f"(202, {ADMIN}, {seed.PROP_ACCOUNT}, 'Linked budget', 'expenses', 'USD', 99, 12, "
            "'2026-09-01', '2027-09-01', '2026-09-02', true, 'monthly', 'budget-group'), "
            f"(203, {USER}, {seed.USER_ACCOUNT}, 'Unrelated budget', 'expenses', 'USD', 50, 12, "
            "'2026-09-01', '2027-09-01', '2026-09-03', true, 'monthly', 'budget-group'); "
            "INSERT INTO reporting.expense_items (id, goal_id, user_id, category, name, amount, "
            "frequency, is_active, savings_current_balance, link_group_id) VALUES "
            f"(201, 201, {ADMIN}, 'Housing', 'Rent', 30, 'monthly', true, 0, 'rent-group'), "
            f"(202, 202, {ADMIN}, 'Housing', 'Rent', {sibling_rent}, 'monthly', true, 14, 'rent-group')",
            pair.run_db,
        )

    monkeypatch.setattr(pair, "reset", reset_with_linked_goals)
    return sibling_rent == 30


@pytest.mark.covers("GET /api/reports/goals")
@pytest.mark.parametrize("linked_goals", [30, 31], indirect=True, ids=["in-sync", "expense-drift"])
def test_list_goals_link_metadata_is_owner_scoped(pair, linked_goals):
    result = get(pair, ADMIN, "/api/reports/goals", params={"account_id": seed.ADMIN_ACCOUNT}).assert_same()
    goals = {goal["id"]: goal for goal in result.rs.json}
    assert set(goals) == {3, 5, 201}
    assert goals[3]["link_group_id"] is None
    assert goals[3]["linked_account_ids"] == []
    assert goals[3]["in_sync"] is True
    assert goals[201]["link_group_id"] == "budget-group"
    assert goals[201]["linked_account_ids"] == [seed.ADMIN_ACCOUNT, seed.PROP_ACCOUNT]
    assert goals[201]["in_sync"] is linked_goals
    assert goals[201]["target_value"] == 30


@pytest.mark.covers("PUT /api/reports/goals/{goal_id}")
def test_update_goal_reports_drift_without_mutating_linked_sibling(pair, linked_goals):
    result = put(
        pair, ADMIN, "/api/reports/goals/201", {"name": "Renamed budget"},
        tables=("reporting.report_goals", "reporting.expense_items"),
        ignore_columns=["reporting.report_goals.updated_at"],
    ).assert_same()
    assert result.rs.json["link_group_id"] == "budget-group"
    assert result.rs.json["linked_account_ids"] == [seed.ADMIN_ACCOUNT, seed.PROP_ACCOUNT]
    assert result.rs.json["in_sync"] is False
    goals = {goal["id"]: goal for goal in result.rs_db["reporting.report_goals"]}
    assert goals[202]["name"] == "Linked budget"
    assert goals[203]["name"] == "Unrelated budget"


@pytest.mark.covers("GET /api/reports/goals")
def test_list_goals_account_filter(pair):
    get(pair, USER, "/api/reports/goals", params={"account_id": 1}).assert_same()


@pytest.mark.covers("GET /api/reports/goals")
def test_list_goals_admin_own(pair):
    """Admin sees only goals 3 and 5."""
    get(pair, ADMIN, "/api/reports/goals").assert_same()


@pytest.mark.covers("GET /api/reports/goals")
def test_list_goals_viewer_empty(pair):
    """Viewer owns nothing: empty list (reads need no permission)."""
    get(pair, OTHER, "/api/reports/goals").assert_same()


@pytest.mark.covers("GET /api/reports/goals")
def test_list_goals_unknown_account(pair):
    get(pair, USER, "/api/reports/goals", params={"account_id": 999}).assert_same()


@pytest.mark.covers("GET /api/reports/goals")
def test_list_goals_bad_account_param(pair):
    get(pair, USER, "/api/reports/goals", params={"account_id": "x"}).assert_same()


@pytest.mark.covers("GET /api/reports/goals")
def test_list_goals_huge_account(pair):
    """Unbounded ints are 404 (no match), never 422."""
    get(
        pair, USER, "/api/reports/goals",
        params={"account_id": "99999999999999999999"},
    ).assert_same()


@pytest.mark.covers("GET /api/reports/goals")
def test_list_goals_unauth(pair):
    pair.call("GET", "/api/reports/goals").assert_same()


@pytest.mark.covers("POST /api/reports/goals")
def test_create_goal_balance(pair):
    post(
        pair, ADMIN, "/api/reports/goals",
        {
            "name": "New balance goal",
            "target_type": "balance",
            "target_currency": "USD",
            "target_value": 25000,
            "time_horizon_months": 12,
        },
        ignore=GOAL_TS,
        tables=("reporting.report_goals",),
        ignore_columns=GOAL_TABLE_TS,
    ).assert_same()


@pytest.mark.covers("POST /api/reports/goals")
def test_create_goal_expense_full(pair):
    post(
        pair, ADMIN, "/api/reports/goals",
        {
            "name": "Budget",
            "target_type": "expenses",
            "target_value": 100,
            "expense_period": "weekly",
            "tax_withholding_pct": 15.5,
            "expense_sort_mode": "amount_desc",
            "time_horizon_months": 6,
            "account_id": 2,
            "chart_horizon": "elapsed",
            "show_minimap": False,
            "minimap_threshold_days": 30,
        },
        ignore=GOAL_TS,
        tables=("reporting.report_goals",),
        ignore_columns=GOAL_TABLE_TS,
    ).assert_same()


@pytest.mark.covers("POST /api/reports/goals")
def test_create_goal_income_missing_period(pair):
    """Model-validator 422 (income needs income_period)."""
    post(
        pair, ADMIN, "/api/reports/goals",
        {
            "name": "Pay", "target_type": "income", "target_value": 100,
            "time_horizon_months": 12,
        },
    ).assert_same()


@pytest.mark.covers("POST /api/reports/goals")
def test_create_goal_expenses_missing_period(pair):
    post(
        pair, ADMIN, "/api/reports/goals",
        {
            "name": "Spend", "target_type": "expenses", "target_value": 100,
            "time_horizon_months": 12,
        },
    ).assert_same()


@pytest.mark.covers("POST /api/reports/goals")
def test_create_goal_bad_target_type(pair):
    post(
        pair, ADMIN, "/api/reports/goals",
        {
            "name": "X", "target_type": "retire", "target_value": 100,
            "time_horizon_months": 12,
        },
    ).assert_same()


@pytest.mark.covers("POST /api/reports/goals")
def test_create_goal_target_in_past(pair):
    post(
        pair, ADMIN, "/api/reports/goals",
        {
            "name": "Late", "target_type": "balance", "target_value": 100,
            "time_horizon_months": 12, "target_date": "2020-01-01T00:00:00",
        },
    ).assert_same()


@pytest.mark.covers("POST /api/reports/goals")
def test_create_goal_viewer_forbidden(pair):
    post(
        pair, OTHER, "/api/reports/goals",
        {
            "name": "Nope", "target_type": "balance", "target_value": 100,
            "time_horizon_months": 12,
        },
    ).assert_same()


@pytest.mark.covers("POST /api/reports/goals")
def test_create_goal_viewer_bad_body(pair):
    """Discriminates permission-check vs body-validation order."""
    post(pair, OTHER, "/api/reports/goals", {}).assert_same()


@pytest.mark.covers("POST /api/reports/goals")
def test_create_goal_unmanaged_account(pair):
    """Admin manages account 2 only: creating on account 1 is 403."""
    post(
        pair, ADMIN, "/api/reports/goals",
        {
            "name": "Nope", "target_type": "balance", "target_value": 100,
            "time_horizon_months": 12, "account_id": 1,
        },
    ).assert_same()


@pytest.mark.covers("POST /api/reports/goals")
def test_create_goal_unknown_account(pair):
    post(
        pair, ADMIN, "/api/reports/goals",
        {
            "name": "Nope", "target_type": "balance", "target_value": 100,
            "time_horizon_months": 12, "account_id": 999,
        },
    ).assert_same()


@pytest.mark.covers("PUT /api/reports/goals/{goal_id}")
def test_update_goal_rename(pair):
    put(
        pair, ADMIN, "/api/reports/goals/3", {"name": "Renamed profit"},
        ignore=["updated_at"],
        tables=("reporting.report_goals",),
        ignore_columns=["reporting.report_goals.updated_at"],
    ).assert_same()


@pytest.mark.covers("PUT /api/reports/goals/{goal_id}")
def test_update_goal_horizon_recompute(pair):
    """New horizon recomputes target_date from start_date."""
    put(
        pair, ADMIN, "/api/reports/goals/3", {"time_horizon_months": 3},
        ignore=["updated_at", "target_date"],
        tables=("reporting.report_goals",),
        ignore_columns=[
            "reporting.report_goals.updated_at", "reporting.report_goals.target_date",
        ],
    ).assert_same()


@pytest.mark.covers("PUT /api/reports/goals/{goal_id}")
def test_update_goal_custom_target(pair):
    """Explicit target_date recomputes the horizon from start_date."""
    put(
        pair, ADMIN, "/api/reports/goals/3", {"target_date": "2028-06-15T00:00:00"},
        ignore=["updated_at"],
        tables=("reporting.report_goals",),
        ignore_columns=["reporting.report_goals.updated_at"],
    ).assert_same()


@pytest.mark.covers("PUT /api/reports/goals/{goal_id}")
def test_update_goal_start_in_future(pair):
    put(
        pair, ADMIN, "/api/reports/goals/3", {"start_date": "2030-01-01T00:00:00"},
    ).assert_same()


@pytest.mark.covers("PUT /api/reports/goals/{goal_id}")
def test_update_goal_bad_path_and_body(pair):
    """Path + body errors merge into one 422, path error first."""
    put(
        pair, ADMIN, "/api/reports/goals/x", {"time_horizon_months": 0},
    ).assert_same()


@pytest.mark.covers("PUT /api/reports/goals/{goal_id}")
def test_update_goal_float_path(pair):
    """Lax ints: goal '5.0' resolves to goal 5."""
    put(
        pair, ADMIN, "/api/reports/goals/5.0", {"name": "Five point oh"},
        ignore=["updated_at"],
        tables=("reporting.report_goals",),
        ignore_columns=["reporting.report_goals.updated_at"],
    ).assert_same()


@pytest.mark.covers("PUT /api/reports/goals/{goal_id}")
def test_update_goal_missing(pair):
    put(pair, ADMIN, "/api/reports/goals/999", {"name": "Ghost"}).assert_same()


@pytest.mark.covers("PUT /api/reports/goals/{goal_id}")
def test_update_goal_viewer_forbidden(pair):
    put(pair, OTHER, "/api/reports/goals/3", {"name": "Nope"}).assert_same()


@pytest.mark.covers("PUT /api/reports/goals/{goal_id}")
def test_update_goal_viewer_bad_path(pair):
    """Discriminates permission-check vs path-validation order."""
    put(pair, OTHER, "/api/reports/goals/x", {"name": "Nope"}).assert_same()


@pytest.mark.covers("PUT /api/reports/goals/{goal_id}")
def test_update_goal_member_goal_forbidden(pair):
    """Admin cannot rewrite user 2's goal (no manager membership)."""
    put(pair, ADMIN, "/api/reports/goals/1", {"name": "Nope"}).assert_same()


@pytest.mark.covers("DELETE /api/reports/goals/{goal_id}")
def test_delete_goal(pair):
    """Admin deletes own goal 3; its schedule link cascades with it."""
    delete(
        pair, ADMIN, "/api/reports/goals/3",
        tables=(
            "reporting.report_goals",
            "reporting.report_schedule_goals",
            "reporting.goal_progress_snapshots",
        ),
    ).assert_same()


@pytest.mark.covers("DELETE /api/reports/goals/{goal_id}")
def test_delete_goal_missing(pair):
    delete(pair, ADMIN, "/api/reports/goals/999").assert_same()


@pytest.mark.covers("DELETE /api/reports/goals/{goal_id}")
def test_delete_goal_member_goal_forbidden(pair):
    delete(pair, ADMIN, "/api/reports/goals/1").assert_same()


@pytest.mark.covers("DELETE /api/reports/goals/{goal_id}")
def test_delete_goal_viewer_forbidden(pair):
    delete(pair, OTHER, "/api/reports/goals/1").assert_same()


@pytest.fixture
def linked_schedules(pair, linked_goals, monkeypatch, request):
    reset = pair.reset
    sibling_goal = getattr(request, "param", 202)

    def reset_with_linked_schedules():
        reset()
        pgcluster.psql(
            "INSERT INTO reporting.report_schedules (id, user_id, account_id, name, periodicity, "
            "created_at, last_run_at, ai_provider_fallback, link_group_id) VALUES "
            f"(201, {ADMIN}, {seed.ADMIN_ACCOUNT}, 'Linked schedule', 'daily', "
            "'2026-09-02', NULL, true, 'schedule-group'), "
            f"(202, {ADMIN}, {seed.PROP_ACCOUNT}, 'Linked schedule', 'daily', "
            "'2026-09-03', '2026-09-04', true, 'schedule-group'), "
            f"(203, {USER}, {seed.USER_ACCOUNT}, 'Unrelated schedule', 'weekly', "
            "'2026-09-04', NULL, false, 'schedule-group'); "
            "INSERT INTO reporting.report_schedule_goals (schedule_id, goal_id) VALUES "
            f"(201, 201), (202, {sibling_goal}), (203, 2)",
            pair.run_db,
        )

    monkeypatch.setattr(pair, "reset", reset_with_linked_schedules)
    return sibling_goal == 202


@pytest.mark.covers("GET /api/reports/schedules")
@pytest.mark.parametrize("linked_schedules", [202, 3], indirect=True, ids=["matching-goals", "goal-drift"])
def test_list_schedules_linked_goal_drift_is_owner_scoped(pair, linked_schedules):
    result = get(pair, ADMIN, "/api/reports/schedules", params={"account_id": seed.ADMIN_ACCOUNT}).assert_same()
    schedules = {schedule["id"]: schedule for schedule in result.rs.json}
    assert set(schedules) == {2, 201}
    assert schedules[201]["link_group_id"] == "schedule-group"
    assert schedules[201]["linked_account_ids"] == [seed.ADMIN_ACCOUNT, seed.PROP_ACCOUNT]
    assert schedules[201]["in_sync"] is linked_schedules
    assert schedules[201]["goal_ids"] == [201]
    assert schedules[201]["ai_provider_fallback"] is True


@pytest.mark.covers("GET /api/reports/schedules")
def test_list_schedules(pair):
    get(pair, USER, "/api/reports/schedules").assert_same()


@pytest.mark.covers("GET /api/reports/schedules")
def test_list_schedules_admin(pair):
    get(pair, ADMIN, "/api/reports/schedules").assert_same()


@pytest.mark.covers("GET /api/reports/schedules")
def test_list_schedules_unknown_account(pair):
    get(
        pair, USER, "/api/reports/schedules", params={"account_id": 999},
    ).assert_same()


@pytest.mark.covers("POST /api/reports/schedules")
def test_create_schedule_weekly(pair):
    post(
        pair, ADMIN, "/api/reports/schedules",
        {
            "name": "Friday ping",
            "schedule_type": "weekly",
            "schedule_days": [4],
            "account_id": 2,
            "goal_ids": [3],
            "recipients": [{"email": "boss@parity.test"}],
            "ai_provider": "openai",
            "ai_provider_fallback": True,
        },
        ignore=["created_at", "updated_at", "next_run_at"],
        tables=("reporting.report_schedules", "reporting.report_schedule_goals"),
        ignore_columns=SCHED_TABLE_TS,
    ).assert_same()


@pytest.mark.covers("POST /api/reports/schedules")
def test_create_schedule_trailing(pair):
    post(
        pair, ADMIN, "/api/reports/schedules",
        {
            "name": "Trailing",
            "schedule_type": "daily",
            "period_window": "trailing",
            "lookback_value": 14,
            "account_id": 2,
        },
        ignore=["created_at", "updated_at", "next_run_at"],
        tables=("reporting.report_schedules", "reporting.report_schedule_goals"),
        ignore_columns=SCHED_TABLE_TS,
    ).assert_same()


@pytest.mark.covers("POST /api/reports/schedules")
def test_create_schedule_quarterly_default_qm(pair):
    """Quarterly without quarter_start_month stores 1."""
    post(
        pair, ADMIN, "/api/reports/schedules",
        {"name": "Quarterly", "schedule_type": "quarterly", "account_id": 2},
        ignore=["created_at", "updated_at", "next_run_at"],
        tables=("reporting.report_schedules", "reporting.report_schedule_goals"),
        ignore_columns=SCHED_TABLE_TS,
    ).assert_same()


@pytest.mark.covers("POST /api/reports/schedules")
def test_create_schedule_trailing_no_lookback(pair):
    """Model-validator 422 (trailing needs lookback_value)."""
    post(
        pair, ADMIN, "/api/reports/schedules",
        {
            "name": "Bad trailing",
            "schedule_type": "daily",
            "period_window": "trailing",
        },
    ).assert_same()


@pytest.mark.covers("POST /api/reports/schedules")
def test_create_schedule_bad_goal(pair):
    post(
        pair, ADMIN, "/api/reports/schedules",
        {"name": "Bad link", "schedule_type": "weekly", "goal_ids": [999]},
    ).assert_same()


@pytest.mark.covers("POST /api/reports/schedules")
def test_create_schedule_bad_type(pair):
    post(
        pair, ADMIN, "/api/reports/schedules",
        {"name": "X", "schedule_type": "fortnightly"},
    ).assert_same()


@pytest.mark.covers("POST /api/reports/schedules")
def test_create_schedule_bad_recipient(pair):
    post(
        pair, ADMIN, "/api/reports/schedules",
        {
            "name": "X", "schedule_type": "weekly",
            "recipients": [{"email": "x", "color_scheme": "neon"}],
        },
    ).assert_same()


@pytest.mark.covers("POST /api/reports/schedules")
def test_create_schedule_viewer_bad_body(pair):
    """Discriminates permission-check vs body-validation order."""
    post(pair, OTHER, "/api/reports/schedules", {}).assert_same()


@pytest.mark.covers("PUT /api/reports/schedules/{schedule_id}")
def test_update_schedule_rename(pair):
    put(
        pair, ADMIN, "/api/reports/schedules/2",
        {"name": "Monthly renamed", "is_enabled": False, "ai_provider_fallback": True},
        ignore=["updated_at"],
        tables=("reporting.report_schedules",),
        ignore_columns=["reporting.report_schedules.updated_at"],
    ).assert_same()


@pytest.mark.covers("PUT /api/reports/schedules/{schedule_id}")
def test_update_schedule_retype(pair):
    """Changing schedule_type recomputes periodicity + next_run."""
    put(
        pair, ADMIN, "/api/reports/schedules/2",
        {"schedule_type": "weekly", "schedule_days": [2, 4]},
        ignore=["updated_at", "next_run_at"],
        tables=("reporting.report_schedules",),
        ignore_columns=[
            "reporting.report_schedules.updated_at",
            "reporting.report_schedules.next_run_at",
        ],
    ).assert_same()


@pytest.mark.covers("PUT /api/reports/schedules/{schedule_id}")
def test_update_schedule_bad_goal_rolls_back(pair):
    """Bad goal id is 400 AND the schedule row is untouched (one commit)."""
    put(
        pair, ADMIN, "/api/reports/schedules/2",
        {"name": "Should not stick", "goal_ids": [999]},
        tables=("reporting.report_schedules", "reporting.report_schedule_goals"),
    ).assert_same()


@pytest.mark.covers("PUT /api/reports/schedules/{schedule_id}")
def test_update_schedule_missing(pair):
    put(pair, ADMIN, "/api/reports/schedules/999", {"name": "Ghost"}).assert_same()


@pytest.mark.covers("PUT /api/reports/schedules/{schedule_id}")
def test_update_schedule_viewer_forbidden(pair):
    put(pair, OTHER, "/api/reports/schedules/2", {"name": "Nope"}).assert_same()


@pytest.mark.covers("DELETE /api/reports/schedules/{schedule_id}")
def test_delete_schedule(pair):
    """Admin deletes schedule 2: links cascade, report 3 keeps a null schedule."""
    delete(
        pair, ADMIN, "/api/reports/schedules/2",
        tables=(
            "reporting.report_schedules",
            "reporting.report_schedule_goals",
            "reporting.reports",
        ),
    ).assert_same()


@pytest.mark.covers("DELETE /api/reports/schedules/{schedule_id}")
def test_delete_schedule_missing(pair):
    delete(pair, ADMIN, "/api/reports/schedules/999").assert_same()


@pytest.mark.covers("DELETE /api/reports/schedules/{schedule_id}")
def test_delete_schedule_viewer_forbidden(pair):
    delete(pair, OTHER, "/api/reports/schedules/2").assert_same()


@pytest.mark.covers("GET /api/reports/history")
def test_history(pair):
    """User 2 sees reports 2, 1, 99 (created_at DESC)."""
    get(pair, USER, "/api/reports/history").assert_same()


@pytest.mark.covers("GET /api/reports/history")
def test_history_limit(pair):
    get(pair, USER, "/api/reports/history", params={"limit": 1}).assert_same()


@pytest.mark.covers("GET /api/reports/history")
def test_history_schedule_filter(pair):
    get(
        pair, USER, "/api/reports/history", params={"schedule_id": 1},
    ).assert_same()


@pytest.mark.covers("GET /api/reports/history")
def test_history_admin(pair):
    """Admin sees only report 3."""
    get(pair, ADMIN, "/api/reports/history").assert_same()


@pytest.mark.covers("GET /api/reports/history")
def test_history_bad_limit(pair):
    get(pair, USER, "/api/reports/history", params={"limit": "x"}).assert_same()


@pytest.mark.covers("GET /api/reports/history")
def test_history_zero_limit(pair):
    get(pair, USER, "/api/reports/history", params={"limit": 0}).assert_same()


@pytest.mark.covers("GET /api/reports/history")
def test_history_float_limit(pair):
    """Strict ints: '5.0' does not parse as an integer."""
    get(pair, USER, "/api/reports/history", params={"limit": "5.0"}).assert_same()


@pytest.mark.covers("GET /api/reports/history")
def test_history_huge_schedule(pair):
    """Huge filter ids match nothing: total 0, empty page."""
    get(
        pair, USER, "/api/reports/history",
        params={"schedule_id": "99999999999999999999"},
    ).assert_same()


@pytest.mark.covers("GET /api/reports/{report_id}")
def test_get_report(pair):
    """Report 1 with html_content."""
    get(pair, USER, "/api/reports/1").assert_same()


@pytest.mark.covers("GET /api/reports/{report_id}")
def test_get_report_missing(pair):
    get(pair, USER, "/api/reports/999").assert_same()


@pytest.mark.covers("GET /api/reports/{report_id}")
def test_get_report_bad_path(pair):
    get(pair, USER, "/api/reports/x").assert_same()


@pytest.mark.covers("GET /api/reports/{report_id}")
def test_get_report_admin_other_owner(pair):
    """Admin cannot read user 2's report (no shared account)."""
    get(pair, ADMIN, "/api/reports/1").assert_same()


@pytest.mark.covers("DELETE /api/reports/{report_id}")
def test_delete_report(pair):
    delete(
        pair, USER, "/api/reports/2", tables=("reporting.reports",),
    ).assert_same()


@pytest.mark.covers("DELETE /api/reports/{report_id}")
def test_delete_report_other_owner(pair):
    delete(pair, ADMIN, "/api/reports/1").assert_same()


@pytest.mark.covers("DELETE /api/reports/{report_id}")
def test_delete_report_viewer_forbidden(pair):
    delete(pair, OTHER, "/api/reports/1").assert_same()


@pytest.mark.covers("POST /api/reports/bulk-delete")
def test_bulk_delete(pair):
    post(
        pair, USER, "/api/reports/bulk-delete", {"report_ids": [1, 2]},
        tables=("reporting.reports",),
    ).assert_same()


@pytest.mark.covers("POST /api/reports/bulk-delete")
def test_bulk_delete_empty(pair):
    post(pair, USER, "/api/reports/bulk-delete", {"report_ids": []}).assert_same()


@pytest.mark.covers("POST /api/reports/bulk-delete")
def test_bulk_delete_too_many(pair):
    post(
        pair, USER, "/api/reports/bulk-delete",
        {"report_ids": list(range(1, 102))},
    ).assert_same()


@pytest.mark.covers("POST /api/reports/bulk-delete")
def test_bulk_delete_no_match(pair):
    post(pair, USER, "/api/reports/bulk-delete", {"report_ids": [999]}).assert_same()


@pytest.mark.covers("POST /api/reports/bulk-delete")
def test_bulk_delete_missing(pair):
    post(pair, USER, "/api/reports/bulk-delete", {}).assert_same()


@pytest.mark.covers("POST /api/reports/bulk-delete")
def test_bulk_delete_viewer_forbidden(pair):
    post(pair, OTHER, "/api/reports/bulk-delete", {"report_ids": [1]}).assert_same()


@pytest.mark.covers("GET /api/reports/{report_id}/pdf")
def test_pdf_bytes(pair):
    """Fixed seed bytes compare byte-for-byte (deterministic fixture)."""
    get(pair, USER, "/api/reports/1/pdf").assert_same()


@pytest.mark.covers("GET /api/reports/{report_id}/pdf")
def test_pdf_not_available(pair):
    get(pair, USER, "/api/reports/2/pdf").assert_same()


@pytest.mark.covers("GET /api/reports/{report_id}/pdf")
def test_pdf_missing_report(pair):
    get(pair, USER, "/api/reports/999/pdf").assert_same()


@pytest.mark.covers("GET /api/reports/expense-categories")
def test_expense_categories(pair):
    """Defaults merged with the user's distinct categories, sorted."""
    get(pair, USER, "/api/reports/expense-categories").assert_same()


@pytest.mark.covers("GET /api/reports/goals/{goal_id}/expenses")
def test_list_expenses(pair):
    """Goal 2: two fixed expenses + savings target with waterfall overlay."""
    get(pair, USER, "/api/reports/goals/2/expenses").assert_same()


@pytest.mark.covers("GET /api/reports/goals/{goal_id}/expenses")
def test_list_expenses_empty(pair):
    """Goal 3 (profit, no items): empty items, zeroed summary."""
    get(pair, ADMIN, "/api/reports/goals/3/expenses").assert_same()


@pytest.mark.covers("GET /api/reports/goals/{goal_id}/expenses")
def test_list_expenses_missing(pair):
    get(pair, USER, "/api/reports/goals/999/expenses").assert_same()


@pytest.mark.covers("GET /api/reports/goals/{goal_id}/expenses")
def test_list_expenses_bad_path(pair):
    get(pair, USER, "/api/reports/goals/x/expenses").assert_same()


@pytest.mark.covers("POST /api/reports/goals/{goal_id}/expenses")
def test_create_expense(pair):
    post(
        pair, ADMIN, "/api/reports/goals/5/expenses",
        {"category": "Transportation", "name": "Bus pass", "amount": 80},
        ignore=["created_at"],
        tables=("reporting.expense_items", "reporting.report_goals"),
        ignore_columns=ITEM_TABLE_TS + ["reporting.report_goals.updated_at"],
    ).assert_same()


@pytest.mark.covers("POST /api/reports/goals/{goal_id}/expenses")
def test_create_expense_savings(pair):
    post(
        pair, ADMIN, "/api/reports/goals/5/expenses",
        {
            "category": "Savings", "name": "Rainy day",
            "item_type": "savings_target",
            "savings_target_amount": 5000,
            "savings_target_date": "2027-06-01",
        },
        ignore=["created_at"],
        tables=("reporting.expense_items", "reporting.report_goals"),
        ignore_columns=ITEM_TABLE_TS + ["reporting.report_goals.updated_at"],
    ).assert_same()


@pytest.mark.covers("POST /api/reports/goals/{goal_id}/expenses")
def test_create_expense_non_expenses_goal(pair):
    post(
        pair, ADMIN, "/api/reports/goals/3/expenses",
        {"category": "X", "name": "Y"},
    ).assert_same()


@pytest.mark.covers("POST /api/reports/goals/{goal_id}/expenses")
def test_create_expense_missing_name(pair):
    post(
        pair, ADMIN, "/api/reports/goals/5/expenses", {"category": "X"},
    ).assert_same()


@pytest.mark.covers("POST /api/reports/goals/{goal_id}/expenses")
def test_create_expense_bad_frequency(pair):
    post(
        pair, ADMIN, "/api/reports/goals/5/expenses",
        {"category": "X", "name": "Y", "frequency": "hourly"},
    ).assert_same()


@pytest.mark.covers("POST /api/reports/goals/{goal_id}/expenses")
def test_create_expense_every_n_days_no_n(pair):
    """Model-validator 422 (every_n_days needs frequency_n)."""
    post(
        pair, ADMIN, "/api/reports/goals/5/expenses",
        {"category": "X", "name": "Y", "frequency": "every_n_days"},
    ).assert_same()


@pytest.mark.covers("POST /api/reports/goals/{goal_id}/expenses")
def test_create_expense_savings_no_amount(pair):
    """Model-validator 422 (savings targets need amount + date)."""
    post(
        pair, ADMIN, "/api/reports/goals/5/expenses",
        {"category": "X", "name": "Y", "item_type": "savings_target"},
    ).assert_same()


@pytest.mark.covers("POST /api/reports/goals/{goal_id}/expenses")
def test_create_expense_viewer_forbidden(pair):
    post(
        pair, OTHER, "/api/reports/goals/5/expenses",
        {"category": "X", "name": "Y"},
    ).assert_same()


@pytest.mark.covers("PUT /api/reports/goals/{goal_id}/expenses/reorder")
def test_reorder_expenses(pair):
    put(
        pair, ADMIN, "/api/reports/goals/5/expenses/reorder",
        {"item_ids": [5, 4]},
        tables=("reporting.expense_items",),
        ignore_columns=["reporting.expense_items.updated_at"],
    ).assert_same()


@pytest.mark.covers("PUT /api/reports/goals/{goal_id}/expenses/reorder")
def test_reorder_expenses_invalid(pair):
    """Invalid ids are 400 and nothing is reordered."""
    put(
        pair, ADMIN, "/api/reports/goals/5/expenses/reorder",
        {"item_ids": [999]},
        tables=("reporting.expense_items",),
    ).assert_same()


@pytest.mark.covers("PUT /api/reports/goals/{goal_id}/expenses/{item_id}")
def test_update_expense(pair):
    put(
        pair, ADMIN, "/api/reports/goals/5/expenses/4",
        {"name": "Software plus", "amount": 120},
        ignore=["created_at"],
        tables=("reporting.expense_items", "reporting.report_goals"),
        ignore_columns=ITEM_TABLE_TS + ["reporting.report_goals.updated_at"],
    ).assert_same()


@pytest.mark.covers("PUT /api/reports/goals/{goal_id}/expenses/{item_id}")
def test_update_expense_bad_date(pair):
    """Unparseable savings_target_date is a string-detail 422."""
    put(
        pair, ADMIN, "/api/reports/goals/5/expenses/4",
        {"savings_target_date": "not-a-date"},
    ).assert_same()


@pytest.mark.covers("PUT /api/reports/goals/{goal_id}/expenses/{item_id}")
def test_update_expense_missing(pair):
    put(
        pair, ADMIN, "/api/reports/goals/5/expenses/999", {"name": "Ghost"},
    ).assert_same()


@pytest.mark.covers("PUT /api/reports/goals/{goal_id}/expenses/{item_id}")
def test_update_expense_viewer_forbidden(pair):
    put(
        pair, OTHER, "/api/reports/goals/5/expenses/4", {"name": "Nope"},
    ).assert_same()


@pytest.mark.covers("DELETE /api/reports/goals/{goal_id}/expenses/{item_id}")
def test_delete_expense(pair):
    """Delete item 5: Python recalculates before the delete flushes
    (autoflush=False), so goal 5's target still includes item 5."""
    delete(
        pair, ADMIN, "/api/reports/goals/5/expenses/5",
        tables=("reporting.expense_items", "reporting.report_goals"),
        ignore_columns=["reporting.report_goals.updated_at"],
    ).assert_same()


@pytest.mark.covers("DELETE /api/reports/goals/{goal_id}/expenses/{item_id}")
def test_delete_expense_missing(pair):
    delete(pair, ADMIN, "/api/reports/goals/5/expenses/999").assert_same()


@pytest.mark.covers("DELETE /api/reports/goals/{goal_id}/expenses/{item_id}")
def test_delete_expense_viewer_forbidden(pair):
    """Deletes are gated by reports:write here, not reports:delete."""
    delete(pair, OTHER, "/api/reports/goals/5/expenses/4").assert_same()


@pytest.mark.covers("GET /api/reports/goals/{goal_id}/trend")
def test_trend_with_data(pair):
    """Goal 1 has seeded snapshots: exact trend, no backfill."""
    get(pair, USER, "/api/reports/goals/1/trend").assert_same()


@pytest.mark.covers("GET /api/reports/goals/{goal_id}/trend")
def test_trend_backfill_expenses(pair):
    """Goal 2 has no snapshots: backfill writes them, then the trend reads."""
    get(
        pair, USER, "/api/reports/goals/2/trend",
        tables=("reporting.goal_progress_snapshots",),
        ignore_columns=["reporting.goal_progress_snapshots.created_at"],
    ).assert_same()


@pytest.mark.covers("GET /api/reports/goals/{goal_id}/trend")
def test_trend_backfill_no_data(pair):
    """Goal 3 (profit, no market snapshots): backfill finds nothing."""
    get(
        pair, ADMIN, "/api/reports/goals/3/trend",
        tables=("reporting.goal_progress_snapshots",),
    ).assert_same()


@pytest.mark.covers("GET /api/reports/goals/{goal_id}/trend")
def test_trend_income_unsupported(pair):
    get(pair, USER, "/api/reports/goals/4/trend").assert_same()


@pytest.mark.covers("GET /api/reports/goals/{goal_id}/trend")
def test_trend_bad_from_date(pair):
    get(
        pair, USER, "/api/reports/goals/1/trend",
        params={"from_date": "nope"},
    ).assert_same()


@pytest.mark.covers("GET /api/reports/goals/{goal_id}/trend")
def test_trend_missing(pair):
    get(pair, USER, "/api/reports/goals/999/trend").assert_same()


@pytest.mark.covers("POST /api/reports/generate")
def test_generate_validation(pair):
    post(pair, ADMIN, "/api/reports/generate", {}).assert_same()


@pytest.mark.covers("POST /api/reports/generate")
def test_generate_missing_schedule(pair):
    post(pair, ADMIN, "/api/reports/generate", {"schedule_id": 999}).assert_same()


@pytest.mark.covers("POST /api/reports/generate")
def test_generate_viewer_forbidden(pair):
    post(pair, OTHER, "/api/reports/generate", {"schedule_id": 2}).assert_same()


@pytest.mark.covers("POST /api/reports/generate")
def test_generate_happy_path(pair):
    """Creates the pending row AND reaps stale-pending seed report 99.

    MUST stay the last test in this file: Python's fire-and-forget
    generation task only runs during the next test's event-loop turn, after
    reset() wiped its row — except when that next test inserts a
    reporting.reports row with the same id, which nothing after this file
    does.
    """
    post(
        pair, ADMIN, "/api/reports/generate", {"schedule_id": 2},
        ignore=["created_at", "period_start", "period_end"],
        tables=("reporting.reports",),
        ignore_columns=[
            "reporting.reports.created_at",
            "reporting.reports.period_start",
            "reporting.reports.period_end",
        ],
    ).assert_same()
