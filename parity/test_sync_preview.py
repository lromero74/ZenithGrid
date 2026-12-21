"""Differential parity for the three read-only linked-sync preview routes.

  GET /api/bots/{bot_id}/sync-preview
  GET /api/reports/goals/{goal_id}/sync-preview
  GET /api/reports/schedules/{schedule_id}/sync-preview

Each fixture builds a link group owned by USER (id 2) spanning two accounts
(USER_ACCOUNT readable by the OTHER shadow member, INACTIVE_ACCOUNT not), plus
a same-group row owned by ADMIN that must never appear (owner scoping, rule 12).
"""

import pytest

import pgcluster
import seed

USER, OTHER, ADMIN = seed.USER_ID, seed.OTHER_ID, seed.ADMIN_ID

BOT_PATH = "GET /api/bots/{bot_id}/sync-preview"
GOAL_PATH = "GET /api/reports/goals/{goal_id}/sync-preview"
SCHED_PATH = "GET /api/reports/schedules/{schedule_id}/sync-preview"

BOT_GROUP = "parity-sync-bots"
SIB_BOT, SIB_BOT2, FOREIGN_BOT, SHADOW_OWNED_BOT = 1010, 1011, 1012, 1013


def get(pair, user_id, path, **kw):
    return pair.call("GET", path, token=seed.token(user_id), **kw)


# ---------------------------------------------------------------------------
# Bots
# ---------------------------------------------------------------------------

@pytest.fixture
def sync_bots(pair, monkeypatch):
    reset = pair.reset
    cols = ("description, strategy_type, strategy_config, product_id, product_ids, "
            "split_budget_across_pairs, budget_percentage, exchange_type, market_type, "
            "check_interval_seconds, bot_rebalancer_enabled, bot_rebalancer_target_pct, "
            "is_active, reserved_btc_balance, reserved_usd_balance, created_at, updated_at, "
            "link_group_id")

    def clone(new_id, user_id, account_id, name):
        return (
            f"INSERT INTO trading.bots (id, user_id, account_id, name, {cols}) "
            f"SELECT {new_id}, {user_id}, {account_id}, '{name}', {cols} "
            f"FROM trading.bots WHERE id = {seed.USER_BOT}; "
        )

    def reset_with_sync_bots():
        reset()
        pgcluster.psql(
            f"UPDATE trading.bots SET link_group_id = '{BOT_GROUP}', description = 'src', "
            "strategy_config = '{\"a\": 1, \"b\": [1.5, 2]}', budget_percentage = 10.5, "
            "product_ids = '[\"ETH-USD\", \"BTC-USD\"]', product_id = 'ETH-USD' "
            f"WHERE id = {seed.USER_BOT}; "
            + clone(SIB_BOT, USER, seed.INACTIVE_ACCOUNT, "Sibling A")
            + clone(SIB_BOT2, USER, seed.USER_ACCOUNT, "Sibling B")
            + clone(FOREIGN_BOT, ADMIN, seed.ADMIN_ACCOUNT, "Foreign")
            # Same group, different OWNER, on an account the viewers can read:
            # siblings must share the source's owner, so this never appears.
            + clone(SHADOW_OWNED_BOT, OTHER, seed.USER_ACCOUNT, "Other-owned")
            # Sibling A drifts on several config fields and on products.
            + f"UPDATE trading.bots SET description = 'other', budget_percentage = 20, "
            "chain_id = 5, wallet_address = '0xabc', "
            "strategy_config = '{\"a\": 2, \"b\": [1.5, 2]}' "
            f"WHERE id = {SIB_BOT}; "
            # Sibling B is identical config but different products.
            "INSERT INTO trading.bot_products (bot_id, product_id) VALUES "
            f"({seed.USER_BOT}, 'BTC-USD'), ({seed.USER_BOT}, 'ETH-USD'), "
            f"({SIB_BOT}, 'SOL-USD'), ({SIB_BOT}, 'ETH-USD'), "
            f"({SIB_BOT2}, 'BTC-USD'), ({FOREIGN_BOT}, 'DOGE-USD');",
            pair.run_db,
        )

    monkeypatch.setattr(pair, "reset", reset_with_sync_bots)


def bot_url(bot_id):
    return f"/api/bots/{bot_id}/sync-preview"


@pytest.mark.covers(BOT_PATH)
@pytest.mark.parametrize("params", [
    None,
    {"scope": "all"},
    {"scope": "definition"},
    {"target_bot_id": SIB_BOT},
    {"target_bot_id": SIB_BOT2, "scope": "definition"},
])
def test_bot_preview_owner(pair, sync_bots, params):
    result = get(pair, USER, bot_url(seed.USER_BOT), params=params).assert_same()
    assert result.rs.status == 200
    if params is None:
        assert list(result.rs.json) == [str(SIB_BOT), str(SIB_BOT2)]
        assert FOREIGN_BOT not in map(int, result.rs.json)


@pytest.mark.covers(BOT_PATH)
def test_bot_preview_stored_junction_superset_and_budget_drift_in_sync(pair, sync_bots, monkeypatch):
    """Stored-but-unselected junction rows and rebalancer-managed budget
    drift are not config drift (v5.0.9): the selected pair set and the
    rebalancer anchor decide sync state. Deselected junction rows and
    auto-calculated sizing keys are likewise not drift: deselection is
    remembered on the row, and derived order sizes are per-account
    outputs of the budget calculator."""
    reset = pair.reset

    def reset_with_superset():
        reset()
        pgcluster.psql(
            "UPDATE trading.bots SET bot_rebalancer_enabled = TRUE, "
            "bot_rebalancer_target_pct = 12.5, budget_percentage = 59.47, "
            "description = 'src', strategy_config = '{\"a\": 1, \"b\": [1.5, 2], "
            "\"auto_calculate_order_sizes\": true, \"base_order_type\": \"fixed\", "
            "\"base_order_size\": 1, \"safety_order_size\": 1}', "
            "chain_id = NULL, wallet_address = NULL "
            f"WHERE id = {seed.USER_BOT}; "
            "UPDATE trading.bots SET bot_rebalancer_enabled = TRUE, "
            "bot_rebalancer_target_pct = 12.5, budget_percentage = 69.93, "
            "description = 'src', strategy_config = '{\"a\": 1, \"b\": [1.5, 2], "
            "\"auto_calculate_order_sizes\": true, \"base_order_type\": \"fixed\", "
            "\"base_order_size\": 2.5432617250656584, "
            "\"safety_order_size\": 2.5432617250656584}', "
            "chain_id = NULL, wallet_address = NULL "
            f"WHERE id = {SIB_BOT}; "
            # Source junction gains a stored-but-unselected pair; sibling
            # junction matches the selected set exactly. Both bots also
            # carry a deselected row (deselection memory): neither may
            # read as drift or as a pair addition.
            "INSERT INTO trading.bot_products (bot_id, product_id) VALUES "
            f"({seed.USER_BOT}, 'GRASS-USDC'); "
            "INSERT INTO trading.bot_products (bot_id, product_id, deselected) VALUES "
            f"({seed.USER_BOT}, 'WHUF-USDC', TRUE), ({SIB_BOT}, 'WHUF-USDC', TRUE); "
            f"DELETE FROM trading.bot_products WHERE bot_id = {SIB_BOT} AND NOT deselected; "
            "INSERT INTO trading.bot_products (bot_id, product_id) VALUES "
            f"({SIB_BOT}, 'ETH-USD'), ({SIB_BOT}, 'BTC-USD');",
            pair.run_db,
        )

    monkeypatch.setattr(pair, "reset", reset_with_superset)
    result = get(pair, USER, bot_url(seed.USER_BOT), params={"target_bot_id": SIB_BOT}).assert_same()
    assert result.rs.status == 200
    entry = result.rs.json[str(SIB_BOT)]
    assert entry["in_sync"] is True, entry
    assert entry["added_pairs"] == [] and entry["removed_pairs"] == [], entry
    assert entry["field_diffs"] == [], entry


@pytest.mark.covers(BOT_PATH)
def test_bot_preview_shadow_cannot_see_unreadable_account_sibling(pair, sync_bots):
    """OTHER only reads USER_ACCOUNT: the sibling on INACTIVE_ACCOUNT is hidden."""
    result = get(pair, OTHER, bot_url(seed.USER_BOT)).assert_same()
    assert result.rs.status == 200
    assert list(result.rs.json) == [str(SIB_BOT2)]


@pytest.mark.covers(BOT_PATH)
def test_bot_preview_shadow_target_on_unreadable_account_is_404(pair, sync_bots):
    result = get(pair, OTHER, bot_url(seed.USER_BOT), params={"target_bot_id": SIB_BOT}).assert_same()
    assert result.rs.status == 404


@pytest.mark.covers(BOT_PATH)
@pytest.mark.parametrize("params,status", [
    ({"target_bot_id": 999999}, 404),
    ({"target_bot_id": FOREIGN_BOT}, 404),
    ({"scope": "items"}, 400),
    ({"scope": "bogus"}, 422),
    ({"target_bot_id": "x"}, 422),
    ({"target_bot_id": "x", "scope": "bogus"}, 422),
    ({"target_bot_id": ""}, 422),
])
def test_bot_preview_errors(pair, sync_bots, params, status):
    result = get(pair, USER, bot_url(seed.USER_BOT), params=params).assert_same()
    assert result.rs.status == status


@pytest.mark.covers(BOT_PATH)
@pytest.mark.parametrize("user_id,bot_id,status", [
    (USER, 999999, 404),
    (ADMIN, seed.USER_BOT, 404),
    (USER, FOREIGN_BOT, 404),
    (USER, seed.USER_BOT_NO_ACCOUNT, 400),
    (ADMIN, seed.ADMIN_BOT, 400),
    (USER, 2 ** 40, 500),
])
def test_bot_preview_access(pair, sync_bots, user_id, bot_id, status):
    result = get(pair, user_id, bot_url(bot_id)).assert_same()
    assert result.rs.status == status


@pytest.mark.covers(BOT_PATH)
def test_bot_preview_bad_path_id(pair, sync_bots):
    assert get(pair, USER, "/api/bots/abc/sync-preview").assert_same().rs.status == 422


@pytest.mark.covers(BOT_PATH)
def test_bot_preview_requires_auth(pair, sync_bots):
    assert pair.call("GET", bot_url(seed.USER_BOT)).assert_same().rs.status == 401


# ---------------------------------------------------------------------------
# Goals
# ---------------------------------------------------------------------------

G_SRC, G_SIB, G_SIB2, G_FOREIGN, G_PLAIN, G_OTHER_OWNED = 301, 302, 303, 304, 305, 306


@pytest.fixture
def sync_goals(pair, monkeypatch):
    reset = pair.reset

    def reset_with_sync_goals():
        reset()
        pgcluster.psql(
            "INSERT INTO reporting.report_goals (id, user_id, account_id, name, target_type, "
            "target_currency, target_value, time_horizon_months, start_date, target_date, "
            "created_at, is_active, expense_period, link_group_id) VALUES "
            f"({G_SRC}, {USER}, {seed.USER_ACCOUNT}, 'Src goal', 'expenses', 'USD', 30, 12, "
            "'2026-09-01', '2027-09-01', '2026-09-01', true, 'monthly', 'goal-sync'), "
            # expenses/expenses: target_value ignored; name and horizon differ.
            f"({G_SIB}, {USER}, {seed.INACTIVE_ACCOUNT}, 'Sib goal', 'expenses', 'USD', 99, 6, "
            "'2026-09-01 10:30:15.250000', '2027-09-01', '2026-09-02', false, 'monthly', 'goal-sync'), "
            # mixed type: target_value counts.
            f"({G_SIB2}, {USER}, {seed.USER_ACCOUNT}, 'Src goal', 'balance', 'USD', 77.5, 12, "
            "'2026-09-01', '2027-09-01', '2026-09-03', true, 'monthly', 'goal-sync'), "
            f"({G_FOREIGN}, {ADMIN}, {seed.ADMIN_ACCOUNT}, 'Src goal', 'expenses', 'USD', 1, 12, "
            "'2026-09-01', '2027-09-01', '2026-09-04', true, 'monthly', 'goal-sync'), "
            f"({G_PLAIN}, {USER}, {seed.USER_ACCOUNT}, 'Plain goal', 'expenses', 'USD', 5, 12, "
            "'2026-09-01', '2027-09-01', '2026-09-05', true, 'monthly', NULL), "
            # Same group, owned by the shadow viewer: readable to them, never a sibling.
            f"({G_OTHER_OWNED}, {OTHER}, {seed.USER_ACCOUNT}, 'Src goal', 'expenses', 'USD', 1, 12, "
            "'2026-09-01', '2027-09-01', '2026-09-06', true, 'monthly', 'goal-sync'); "
            "INSERT INTO reporting.expense_items (id, goal_id, user_id, category, name, amount, "
            "frequency, is_active, savings_current_balance, link_group_id) VALUES "
            # Src: grouped rent/food/changed + ungrouped local item.
            f"(301, {G_SRC}, {USER}, 'Housing', 'Rent', 30, 'monthly', true, 5, 'rent-g'), "
            f"(302, {G_SRC}, {USER}, 'Food', 'Groceries', 40.5, 'weekly', true, 0, 'food-g'), "
            f"(303, {G_SRC}, {USER}, 'Misc', 'Local only', 3, 'monthly', true, 0, NULL), "
            # Sib: rent amount differs (changed), has extra grouped item (removed),
            # lacks food (added), and a local item that sync leaves alone.
            f"(304, {G_SIB}, {USER}, 'Housing', 'Rent', 31, 'monthly', true, 9, 'rent-g'), "
            f"(305, {G_SIB}, {USER}, 'Fun', 'Sib only', 8, 'monthly', true, 0, 'fun-g'), "
            f"(306, {G_SIB}, {USER}, 'Misc', 'Sib local', 2, 'monthly', true, 0, NULL), "
            f"(307, {G_FOREIGN}, {ADMIN}, 'Housing', 'Rent', 1, 'monthly', true, 0, 'rent-g'); "
            "UPDATE reporting.expense_items SET item_type = 'savings_target', "
            "savings_target_amount = 1200.0, savings_target_date = '2026-12-01', "
            "savings_is_recurring = true, savings_recurrence_months = 6, "
            "assumed_growth_rate_pct = 4.5, due_day = 3, login_url = 'https://x.test' "
            "WHERE id = 302;",
            pair.run_db,
        )

    monkeypatch.setattr(pair, "reset", reset_with_sync_goals)


def goal_url(goal_id):
    return f"/api/reports/goals/{goal_id}/sync-preview"


@pytest.mark.covers(GOAL_PATH)
@pytest.mark.parametrize("params", [
    None,
    {"scope": "all"},
    {"scope": "definition"},
    {"scope": "items"},
    {"target_goal_id": G_SIB},
    {"target_goal_id": G_SIB2, "scope": "definition"},
])
@pytest.mark.parametrize("user_id", [USER, OTHER], ids=["owner", "shadow"])
def test_goal_preview(pair, sync_goals, user_id, params):
    result = get(pair, user_id, goal_url(G_SRC), params=params).assert_same()
    assert result.rs.status == 200
    if params is None:
        assert list(result.rs.json) == [str(G_SIB), str(G_SIB2)]


@pytest.mark.covers(GOAL_PATH)
@pytest.mark.parametrize("params,status", [
    ({"target_goal_id": 999999}, 404),
    ({"target_goal_id": G_FOREIGN}, 404),
    ({"scope": "bogus"}, 422),
    ({"target_goal_id": "x"}, 422),
    ({"target_goal_id": "x", "scope": "bogus"}, 422),
])
def test_goal_preview_errors(pair, sync_goals, params, status):
    result = get(pair, USER, goal_url(G_SRC), params=params).assert_same()
    assert result.rs.status == status


@pytest.mark.covers(GOAL_PATH)
@pytest.mark.parametrize("user_id,goal_id,status", [
    (USER, 999999, 404),
    (ADMIN, G_SRC, 404),
    (USER, G_FOREIGN, 404),
    (USER, G_PLAIN, 400),
    (USER, 2 ** 40, 500),
])
def test_goal_preview_access(pair, sync_goals, user_id, goal_id, status):
    result = get(pair, user_id, goal_url(goal_id)).assert_same()
    assert result.rs.status == status


@pytest.mark.covers(GOAL_PATH)
def test_goal_preview_bad_path_id(pair, sync_goals):
    assert get(pair, USER, "/api/reports/goals/abc/sync-preview").assert_same().rs.status == 422


@pytest.mark.covers(GOAL_PATH)
def test_goal_preview_requires_auth(pair, sync_goals):
    assert pair.call("GET", goal_url(G_SRC)).assert_same().rs.status == 401


# ---------------------------------------------------------------------------
# Schedules
# ---------------------------------------------------------------------------

S_SRC, S_SIB, S_SIB2, S_FOREIGN, S_PLAIN, S_OTHER_OWNED = 301, 302, 303, 304, 305, 306


@pytest.fixture
def sync_schedules(pair, monkeypatch):
    reset = pair.reset

    def reset_with_sync_schedules():
        reset()
        pgcluster.psql(
            "INSERT INTO reporting.report_goals (id, user_id, account_id, name, target_type, "
            "target_currency, target_value, time_horizon_months, start_date, target_date, "
            "created_at, is_active, expense_period, link_group_id) VALUES "
            f"(401, {USER}, {seed.USER_ACCOUNT}, 'Budget A', 'expenses', 'USD', 1, 12, "
            "'2026-09-01', '2027-09-01', '2026-09-01', true, 'monthly', 'gA'), "
            f"(402, {USER}, {seed.INACTIVE_ACCOUNT}, 'Budget A', 'expenses', 'USD', 1, 12, "
            "'2026-09-01', '2027-09-01', '2026-09-01', true, 'monthly', 'gA'), "
            f"(403, {USER}, {seed.INACTIVE_ACCOUNT}, 'Local goal', 'expenses', 'USD', 1, 12, "
            "'2026-09-01', '2027-09-01', '2026-09-01', true, 'monthly', NULL), "
            f"(404, {USER}, {seed.INACTIVE_ACCOUNT}, 'Other', 'expenses', 'USD', 1, 12, "
            "'2026-09-01', '2027-09-01', '2026-09-01', true, 'monthly', 'gB'), "
            f"(405, {USER}, {seed.USER_ACCOUNT}, 'Src only', 'expenses', 'USD', 1, 12, "
            "'2026-09-01', '2027-09-01', '2026-09-01', true, 'monthly', 'gC'); "
            "INSERT INTO reporting.report_schedules (id, user_id, account_id, name, periodicity, "
            "schedule_type, schedule_days, lookback_value, lookback_unit, is_enabled, recipients, "
            "ai_provider, chart_lookahead_multiplier, retention_count, created_at, "
            "ai_provider_fallback, link_group_id) VALUES "
            f"({S_SRC}, {USER}, {seed.USER_ACCOUNT}, 'Sched', 'daily', 'weekly', '[1, 3]', 7, 'days', "
            "true, '[{\"email\": \"a@x.test\", \"color_scheme\": \"light\"}, \"b@x.test\"]', "
            "'claude', 1.5, 10, '2026-09-02', false, 'sched-sync'), "
            f"({S_SIB}, {USER}, {seed.INACTIVE_ACCOUNT}, 'Sched renamed', 'daily', 'monthly', '[2]', 7, "
            "'weeks', false, '[\"b@x.test\", {\"email\": \"c@x.test\"}]', "
            "'openai', 2.0, 10, '2026-09-03', true, 'sched-sync'), "
            f"({S_SIB2}, {USER}, {seed.USER_ACCOUNT}, 'Sched', 'daily', 'weekly', '[1, 3]', 7, 'days', "
            "true, '[{\"email\": \"a@x.test\", \"color_scheme\": \"light\"}, \"b@x.test\"]', "
            "'claude', 1.5, 10, '2026-09-04', false, 'sched-sync'), "
            f"({S_FOREIGN}, {ADMIN}, {seed.ADMIN_ACCOUNT}, 'Sched', 'daily', 'weekly', '[1, 3]', 7, "
            "'days', true, '[]', 'claude', 1.5, 10, '2026-09-05', false, 'sched-sync'), "
            f"({S_PLAIN}, {USER}, {seed.USER_ACCOUNT}, 'Plain', 'daily', NULL, NULL, NULL, NULL, "
            "true, NULL, NULL, NULL, NULL, '2026-09-06', false, NULL), "
            # Same group, owned by the shadow viewer on a readable account: never a sibling.
            f"({S_OTHER_OWNED}, {OTHER}, {seed.USER_ACCOUNT}, 'Sched', 'daily', 'weekly', NULL, 7, "
            "'days', true, '[]', 'claude', 1.5, 10, '2026-09-07', false, 'sched-sync'); "
            "INSERT INTO reporting.report_schedule_goals (schedule_id, goal_id) VALUES "
            # Src links grouped Budget A and Src only; Sib links Budget A (other account),
            # an ungrouped goal (ignored by preview) and Other; Sib2 matches Src fully.
            f"({S_SRC}, 401), ({S_SRC}, 405), "
            f"({S_SIB}, 402), ({S_SIB}, 403), ({S_SIB}, 404), "
            f"({S_SIB2}, 401), ({S_SIB2}, 405);",
            pair.run_db,
        )

    monkeypatch.setattr(pair, "reset", reset_with_sync_schedules)


def sched_url(schedule_id):
    return f"/api/reports/schedules/{schedule_id}/sync-preview"


@pytest.mark.covers(SCHED_PATH)
@pytest.mark.parametrize("params", [
    None,
    {"scope": "all"},
    {"scope": "definition"},
    {"scope": "items"},
    {"target_schedule_id": S_SIB},
    {"target_schedule_id": S_SIB2, "scope": "items"},
])
def test_schedule_preview_owner(pair, sync_schedules, params):
    result = get(pair, USER, sched_url(S_SRC), params=params).assert_same()
    assert result.rs.status == 200
    if params is None:
        assert list(result.rs.json) == [str(S_SIB), str(S_SIB2)]


@pytest.mark.covers(SCHED_PATH)
def test_schedule_preview_shadow_hides_unreadable_account_sibling(pair, sync_schedules):
    result = get(pair, OTHER, sched_url(S_SRC)).assert_same()
    assert result.rs.status == 200
    assert list(result.rs.json) == [str(S_SIB2)]


@pytest.mark.covers(SCHED_PATH)
def test_schedule_preview_shadow_target_on_unreadable_account_is_404(pair, sync_schedules):
    result = get(pair, OTHER, sched_url(S_SRC), params={"target_schedule_id": S_SIB}).assert_same()
    assert result.rs.status == 404


@pytest.mark.covers(SCHED_PATH)
@pytest.mark.parametrize("params,status", [
    ({"target_schedule_id": 999999}, 404),
    ({"target_schedule_id": S_FOREIGN}, 404),
    ({"scope": "bogus"}, 422),
    ({"target_schedule_id": "x"}, 422),
    ({"target_schedule_id": "x", "scope": "bogus"}, 422),
])
def test_schedule_preview_errors(pair, sync_schedules, params, status):
    result = get(pair, USER, sched_url(S_SRC), params=params).assert_same()
    assert result.rs.status == status


@pytest.mark.covers(SCHED_PATH)
@pytest.mark.parametrize("user_id,schedule_id,status", [
    (USER, 999999, 404),
    (ADMIN, S_SRC, 404),
    (USER, S_FOREIGN, 404),
    (USER, S_PLAIN, 400),
    (USER, 2 ** 40, 500),
])
def test_schedule_preview_access(pair, sync_schedules, user_id, schedule_id, status):
    result = get(pair, user_id, sched_url(schedule_id)).assert_same()
    assert result.rs.status == status


@pytest.mark.covers(SCHED_PATH)
def test_schedule_preview_bad_path_id(pair, sync_schedules):
    assert get(pair, USER, "/api/reports/schedules/abc/sync-preview").assert_same().rs.status == 422


@pytest.mark.covers(SCHED_PATH)
def test_schedule_preview_requires_auth(pair, sync_schedules):
    assert pair.call("GET", sched_url(S_SRC)).assert_same().rs.status == 401


@pytest.mark.covers(BOT_PATH, GOAL_PATH, SCHED_PATH)
@pytest.mark.parametrize("kind", ["bot", "goal", "schedule"])
def test_preview_excludes_same_group_rows_of_other_owner(pair, sync_bots, sync_goals, sync_schedules, kind):
    """A same-group row owned by the viewer (not the source owner) is never a sibling."""
    url, source, leaked = {
        "bot": (bot_url, seed.USER_BOT, SHADOW_OWNED_BOT),
        "goal": (goal_url, G_SRC, G_OTHER_OWNED),
        "schedule": (sched_url, S_SRC, S_OTHER_OWNED),
    }[kind]
    result = get(pair, OTHER, url(source)).assert_same()
    assert result.rs.status == 200
    assert str(leaked) not in result.rs.json
    target = {"bot": "target_bot_id", "goal": "target_goal_id", "schedule": "target_schedule_id"}[kind]
    assert get(pair, OTHER, url(source), params={target: leaked}).assert_same().rs.status == 404
