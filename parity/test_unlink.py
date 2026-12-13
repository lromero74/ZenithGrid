"""Differential parity for the three link-group detach routes.

  POST /api/bots/{bot_id}/unlink
  POST /api/reports/goals/{goal_id}/unlink
  POST /api/reports/schedules/{schedule_id}/unlink

Each run compares the response AND the resulting database rows (the whole
tables, so a stray write to any sibling or unrelated row fails the test).

What Python does, and Rust must reproduce:
- The source row's link_group_id goes NULL (goals also null their expense
  items' link_group_id, unconditionally, even for an unlinked goal).
- When exactly one row is left in the old group, that row is detached too
  (goals also clear that row's expense items).
- SQLAlchemy `onupdate=utcnow` bumps `updated_at` on every row written, and
  only on those; an already-unlinked source writes nothing.
- Unlinking an unlinked row is a 200 no-op, not a 400.

Owner scoping (CLAUDE.md rule 12): a group can span owners (a twin on an account the
caller manages belongs to the account owner). The singleton cleanup counts and writes only
the source row's owner's rows on BOTH backends: another owner's row never counts as a
sibling and is never detached. An ownerless legacy bot (user_id NULL) has no owner to scope
to, so no cleanup runs. (Python used to count every owner's rows; fixed together with the port.)
"""

import pytest

import pgcluster
import seed

USER, OTHER, ADMIN = seed.USER_ID, seed.OTHER_ID, seed.ADMIN_ID
T0 = seed.T0.strftime("%Y-%m-%d %H:%M:%S")

BOT_PATH = "POST /api/bots/{bot_id}/unlink"
GOAL_PATH = "POST /api/reports/goals/{goal_id}/unlink"
SCHED_PATH = "POST /api/reports/schedules/{schedule_id}/unlink"

BOT_TABLES = ["trading.bots", "trading.bot_products"]
BOT_MASK = ["trading.bots.updated_at"]
GOAL_TABLES = ["reporting.report_goals", "reporting.expense_items", "reporting.report_schedule_goals"]
GOAL_MASK = ["reporting.report_goals.updated_at", "reporting.expense_items.updated_at"]
SCHED_TABLES = ["reporting.report_schedules", "reporting.report_schedule_goals", "reporting.report_goals"]
SCHED_MASK = ["reporting.report_schedules.updated_at", "reporting.report_goals.updated_at"]


def unlink(pair, user_id, url, tables, mask, **kw):
    token = None if user_id is None else seed.token(user_id)
    return pair.call("POST", url, token=token, tables=tables, ignore_columns=mask, **kw)


def rows_by_id(db, table):
    return {row["id"]: row for row in db[table]}


def bumped(db, table):
    """ids whose updated_at moved off the fixtures' T0 (i.e. were written)."""
    return {i for i, row in rows_by_id(db, table).items() if row["updated_at"] != T0.replace(" ", "T")}


def assert_same_writes(pair, user_id, url, table, tables, expected_ids):
    """Both backends write (and touch updated_at on) exactly ``expected_ids``."""
    result = pair.call("POST", url, token=seed.token(user_id), tables=tables)
    assert bumped(result.py_db, table) == bumped(result.rs_db, table) == set(expected_ids), (
        f"python bumped {sorted(bumped(result.py_db, table))}, "
        f"rust bumped {sorted(bumped(result.rs_db, table))}, expected {sorted(expected_ids)}"
    )
    return result


# ---------------------------------------------------------------------------
# Bots
# ---------------------------------------------------------------------------

BOT_COLS = (
    "description, strategy_type, strategy_config, product_id, product_ids, "
    "split_budget_across_pairs, budget_percentage, exchange_type, market_type, "
    "check_interval_seconds, bot_rebalancer_enabled, bot_rebalancer_target_pct, "
    "is_active, reserved_btc_balance, reserved_usd_balance, created_at"
)

# Groups. Same-owner: TRIO (10, 1010, 1011), PAIR (1020, 1021), EMPTYGRP (1090).
# Cross-owner: XPAIR (USER 1030 + ADMIN 1031), XTRIO (USER 1040, 1041 + ADMIN 1042).
# Ownerless legacy bots (user_id NULL): ORPHANGRP (1095, 1096).
# Manager case: MGRGRP (ADMIN 1050, 1051 on ADMIN_ACCOUNT, writable by USER).
# Shadow case: SHADOWGRP (ADMIN 1060, 1061 on PROP_ACCOUNT, USER is read-only).
TRIO, PAIR, XPAIR, XTRIO, MGRGRP, SHADOWGRP, ORPHANGRP = (
    "ub-trio", "ub-pair", "ub-xpair", "ub-xtrio", "ub-mgr", "ub-shadow", "ub-orphan",
)


def _bot(new_id, user_id, account_id, name, group):
    grp = "NULL" if group is None else f"'{group}'"
    return (
        f"INSERT INTO trading.bots (id, user_id, account_id, name, {BOT_COLS}, updated_at, link_group_id) "
        f"SELECT {new_id}, {user_id}, {account_id}, '{name}', {BOT_COLS}, '{T0}', {grp} "
        f"FROM trading.bots WHERE id = {seed.USER_BOT}; "
    )


@pytest.fixture
def unlink_bots(pair, monkeypatch):
    reset = pair.reset

    def reset_with_bots():
        reset()
        pgcluster.psql(
            f"UPDATE trading.bots SET link_group_id = '{TRIO}', updated_at = '{T0}' WHERE id = {seed.USER_BOT}; "
            f"UPDATE trading.bots SET updated_at = '{T0}'; "
            + _bot(1010, USER, seed.INACTIVE_ACCOUNT, "Trio B", TRIO)
            + _bot(1011, USER, seed.USER_ACCOUNT, "Trio C", TRIO)
            + _bot(1020, USER, seed.USER_ACCOUNT, "Pair A", PAIR)
            + _bot(1021, USER, seed.INACTIVE_ACCOUNT, "Pair B", PAIR)
            + _bot(1030, USER, seed.USER_ACCOUNT, "XPair user", XPAIR)
            + _bot(1031, ADMIN, seed.ADMIN_ACCOUNT, "XPair admin", XPAIR)
            + _bot(1040, USER, seed.USER_ACCOUNT, "XTrio A", XTRIO)
            + _bot(1041, USER, seed.INACTIVE_ACCOUNT, "XTrio B", XTRIO)
            + _bot(1042, ADMIN, seed.ADMIN_ACCOUNT, "XTrio admin", XTRIO)
            + _bot(1050, ADMIN, seed.ADMIN_ACCOUNT, "Mgr A", MGRGRP)
            + _bot(1051, ADMIN, seed.PROP_ACCOUNT, "Mgr B", MGRGRP)
            + _bot(1060, ADMIN, seed.PROP_ACCOUNT, "Shadow A", SHADOWGRP)
            + _bot(1061, ADMIN, seed.PROP_NOSTATE_ACCOUNT, "Shadow B", SHADOWGRP)
            + _bot(1080, USER, seed.USER_ACCOUNT, "Plain", None)
            + _bot(1090, USER, seed.USER_ACCOUNT, "Empty group string", "")
            + _bot(1091, USER, seed.INACTIVE_ACCOUNT, "Empty group string 2", "")
            + _bot(1095, "NULL", seed.USER_ACCOUNT, "Orphan A", ORPHANGRP)
            + _bot(1096, "NULL", seed.USER_ACCOUNT, "Orphan B", ORPHANGRP)
            # USER may manage ADMIN_ACCOUNT but only observe PROP_ACCOUNT.
            + "INSERT INTO auth.account_memberships (id, account_id, user_id, role, invited_by_user_id, "
            "joined_at, expires_at) VALUES "
            f"(50, {seed.ADMIN_ACCOUNT}, {USER}, 'manager', {ADMIN}, '{T0}', NULL), "
            f"(51, {seed.PROP_ACCOUNT}, {USER}, 'shadow', {ADMIN}, '{T0}', NULL); "
            "INSERT INTO trading.bot_products (bot_id, product_id) VALUES "
            f"({seed.USER_BOT}, 'ETH-USD'), (1010, 'ETH-USD'), (1011, 'SOL-USD'), (1020, 'ETH-USD');",
            pair.run_db,
        )

    monkeypatch.setattr(pair, "reset", reset_with_bots)


def bot_url(bot_id):
    return f"/api/bots/{bot_id}/unlink"


def bot_unlink(pair, user_id, bot_id, **kw):
    return unlink(pair, user_id, bot_url(bot_id), BOT_TABLES, BOT_MASK, ignore={"updated_at"}, **kw)


@pytest.mark.covers(BOT_PATH)
def test_bot_unlink_leaves_remaining_group_linked(pair, unlink_bots):
    result = bot_unlink(pair, USER, seed.USER_BOT).assert_same()
    assert result.rs.status == 200
    assert result.rs.json["link_group_id"] is None
    assert result.rs.json["linked_account_ids"] == []
    assert result.rs.json["in_sync"] is True
    groups = {i: r["link_group_id"] for i, r in rows_by_id(result.rs_db, "trading.bots").items()}
    assert groups[seed.USER_BOT] is None
    assert groups[1010] == groups[1011] == TRIO


@pytest.mark.covers(BOT_PATH)
def test_bot_unlink_detaches_lone_survivor(pair, unlink_bots):
    result = bot_unlink(pair, USER, 1020).assert_same()
    groups = {i: r["link_group_id"] for i, r in rows_by_id(result.rs_db, "trading.bots").items()}
    assert groups[1020] is None and groups[1021] is None


@pytest.mark.covers(BOT_PATH)
def test_bot_unlink_not_linked_is_a_noop(pair, unlink_bots):
    result = bot_unlink(pair, USER, 1080).assert_same()
    assert result.rs.status == 200
    assert result.rs.json["link_group_id"] is None


@pytest.mark.covers(BOT_PATH)
def test_bot_unlink_empty_group_string_is_cleared(pair, unlink_bots):
    """'' is falsy in Python: the row is detached but '' is no group, so no cleanup runs."""
    result = bot_unlink(pair, USER, 1090).assert_same()
    groups = {i: r["link_group_id"] for i, r in rows_by_id(result.rs_db, "trading.bots").items()}
    assert groups[1090] is None and groups[1091] == ""


@pytest.mark.covers(BOT_PATH)
def test_bot_unlink_writes_only_the_detached_rows(pair, unlink_bots):
    """updated_at moves on the source and a cleaned lone survivor, nowhere else."""
    url = bot_url(seed.USER_BOT)
    assert_same_writes(pair, USER, url, "trading.bots", BOT_TABLES, {seed.USER_BOT})
    assert_same_writes(pair, USER, bot_url(1020), "trading.bots", BOT_TABLES, {1020, 1021})
    assert_same_writes(pair, USER, bot_url(1080), "trading.bots", BOT_TABLES, set())
    assert_same_writes(pair, USER, bot_url(1090), "trading.bots", BOT_TABLES, {1090})


@pytest.mark.covers(BOT_PATH)
def test_bot_unlink_manager_detaches_owners_group(pair, unlink_bots):
    """USER manages ADMIN_ACCOUNT: the lone survivor is cleaned under ADMIN's ownership."""
    result = bot_unlink(pair, USER, 1050).assert_same()
    assert result.rs.status == 200
    groups = {i: r["link_group_id"] for i, r in rows_by_id(result.rs_db, "trading.bots").items()}
    assert groups[1050] is None and groups[1051] is None


@pytest.mark.covers(BOT_PATH)
def test_bot_unlink_observer_cannot_write(pair, unlink_bots):
    """A read-only shadow membership passes the read filter but not the write filter."""
    result = bot_unlink(pair, USER, 1060).assert_same()
    assert result.rs.status == 404
    groups = {i: r["link_group_id"] for i, r in rows_by_id(result.rs_db, "trading.bots").items()}
    assert groups[1060] == groups[1061] == SHADOWGRP


@pytest.mark.covers(BOT_PATH)
@pytest.mark.parametrize("user_id,bot_id,status", [
    (USER, 999999, 404),
    (USER, 1061, 404),                 # another user's bot on an account USER has no membership on
    (ADMIN, seed.USER_BOT, 404),       # superuser has no ownership/manager access
    (OTHER, seed.USER_BOT, 403),       # holds no bots:write
    (USER, 2 ** 40, 500),              # int4 overflow: unhandled 500 on both
])
def test_bot_unlink_access(pair, unlink_bots, user_id, bot_id, status):
    result = bot_unlink(pair, user_id, bot_id).assert_same()
    assert result.rs.status == status
    groups = {i: r["link_group_id"] for i, r in rows_by_id(result.rs_db, "trading.bots").items()}
    assert groups[seed.USER_BOT] == TRIO


@pytest.mark.covers(BOT_PATH)
def test_bot_unlink_bad_path_id(pair, unlink_bots):
    assert bot_unlink(pair, USER, "abc").assert_same().rs.status == 422


@pytest.mark.covers(BOT_PATH)
def test_bot_unlink_requires_auth(pair, unlink_bots):
    assert bot_unlink(pair, None, seed.USER_BOT).assert_same().rs.status == 401


@pytest.mark.covers(BOT_PATH)
def test_bot_unlink_cross_owner_lone_survivor_is_never_written(pair, unlink_bots):
    """XPAIR: the only other row belongs to ADMIN, so it is not a sibling and stays grouped."""
    result = bot_unlink(pair, USER, 1030).assert_same()
    groups = {i: r["link_group_id"] for i, r in rows_by_id(result.rs_db, "trading.bots").items()}
    assert groups[1030] is None and groups[1031] == XPAIR
    assert_same_writes(pair, USER, bot_url(1030), "trading.bots", BOT_TABLES, {1030})


@pytest.mark.covers(BOT_PATH)
def test_bot_unlink_cross_owner_rows_do_not_count_as_siblings(pair, unlink_bots):
    """XTRIO: USER's 1041 is the only same-owner survivor, so it is detached even though
    ADMIN's 1042 shares the group; 1042 is never written."""
    result = bot_unlink(pair, USER, 1040).assert_same()
    groups = {i: r["link_group_id"] for i, r in rows_by_id(result.rs_db, "trading.bots").items()}
    assert groups[1040] is None and groups[1041] is None and groups[1042] == XTRIO
    assert_same_writes(pair, USER, bot_url(1040), "trading.bots", BOT_TABLES, {1040, 1041})


@pytest.mark.covers(BOT_PATH)
def test_bot_unlink_ownerless_bot_runs_no_cleanup(pair, unlink_bots):
    """A legacy bot with user_id NULL (writable through its account) has no owner to scope the
    survivor lookup to: it is detached, its ownerless sibling is left alone."""
    result = bot_unlink(pair, USER, 1095).assert_same()
    assert result.rs.status == 200
    groups = {i: r["link_group_id"] for i, r in rows_by_id(result.rs_db, "trading.bots").items()}
    assert groups[1095] is None and groups[1096] == ORPHANGRP
    assert_same_writes(pair, USER, bot_url(1095), "trading.bots", BOT_TABLES, {1095})


# ---------------------------------------------------------------------------
# Goals
# ---------------------------------------------------------------------------

# ADMIN is a superuser (reports:write bypass); USER holds reports:read only.
# Same-owner: G3GRP (G1, G2, G3), G2GRP (G4, G5), GBAL (balance goals G17, G18).
# Plain goal G6 keeps an item with a stale link_group_id to prove it is cleared
# regardless.
# Cross-owner: GXPAIR (ADMIN G7 + USER G8), GXTRIO (ADMIN G9, G10 + USER G11).
# ADMIN manages USER_ACCOUNT (writable: G12) and only observes INACTIVE_ACCOUNT
# (readable, not writable: G13); G14 has no account.
G3GRP, G2GRP, GXPAIR, GXTRIO, GMGR, GSHADOW, GBAL = (
    "ug-trio", "ug-pair", "ug-xpair", "ug-xtrio", "ug-mgr", "ug-shadow", "ug-bal",
)


def _goal(goal_id, user_id, account_id, name, group, target_type="expenses"):
    grp = "NULL" if group is None else f"'{group}'"
    acct = "NULL" if account_id is None else str(account_id)
    return (
        "INSERT INTO reporting.report_goals (id, user_id, account_id, name, target_type, target_currency, "
        "target_value, time_horizon_months, start_date, target_date, created_at, updated_at, is_active, "
        f"expense_period, link_group_id) VALUES ({goal_id}, {user_id}, {acct}, '{name}', '{target_type}', "
        f"'USD', 30, 12, '2026-09-01', '2027-09-01', '2026-09-01', '{T0}', true, 'monthly', {grp}); "
    )


def _item(item_id, goal_id, user_id, group):
    grp = "NULL" if group is None else f"'{group}'"
    return (
        "INSERT INTO reporting.expense_items (id, goal_id, user_id, category, name, amount, frequency, "
        f"is_active, savings_current_balance, link_group_id, updated_at) VALUES ({item_id}, {goal_id}, "
        f"{user_id}, 'Housing', 'Rent {item_id}', 30, 'monthly', true, 0, {grp}, '{T0}'); "
    )


@pytest.fixture
def unlink_goals(pair, monkeypatch):
    reset = pair.reset

    def reset_with_goals():
        reset()
        pgcluster.psql(
            "TRUNCATE reporting.report_goals, reporting.report_schedules, reporting.expense_items, "
            "reporting.report_schedule_goals RESTART IDENTITY CASCADE; "
            + _goal(1, ADMIN, seed.ADMIN_ACCOUNT, "Trio A", G3GRP)
            + _goal(2, ADMIN, seed.PROP_ACCOUNT, "Trio B", G3GRP)
            + _goal(3, ADMIN, seed.PROP_NOSTATE_ACCOUNT, "Trio C", G3GRP)
            + _goal(4, ADMIN, seed.ADMIN_ACCOUNT, "Pair A", G2GRP)
            + _goal(5, ADMIN, seed.PROP_ACCOUNT, "Pair B", G2GRP)
            + _goal(6, ADMIN, seed.ADMIN_ACCOUNT, "Plain", None)
            + _goal(7, ADMIN, seed.ADMIN_ACCOUNT, "XPair admin", GXPAIR)
            + _goal(8, USER, seed.USER_ACCOUNT, "XPair user", GXPAIR)
            + _goal(9, ADMIN, seed.ADMIN_ACCOUNT, "XTrio A", GXTRIO)
            + _goal(10, ADMIN, seed.PROP_ACCOUNT, "XTrio B", GXTRIO)
            + _goal(11, USER, seed.USER_ACCOUNT, "XTrio user", GXTRIO)
            + _goal(12, USER, seed.USER_ACCOUNT, "Mgr A", GMGR)
            + _goal(13, USER, seed.USER_ACCOUNT, "Mgr B", GMGR)
            + _goal(14, USER, seed.INACTIVE_ACCOUNT, "Shadow A", GSHADOW)
            + _goal(15, USER, seed.INACTIVE_ACCOUNT, "Shadow B", GSHADOW)
            + _goal(16, USER, None, "No account", GSHADOW)
            + _goal(17, ADMIN, seed.ADMIN_ACCOUNT, "Balance A", GBAL, target_type="balance")
            + _goal(18, ADMIN, seed.PROP_ACCOUNT, "Balance B", GBAL, target_type="balance")
            + _goal(19, OTHER, None, "Theirs", "ug-theirs", target_type="balance")
            + _goal(20, ADMIN, seed.ADMIN_ACCOUNT, "Empty A", "")
            + _goal(21, ADMIN, seed.PROP_ACCOUNT, "Empty B", "")
            + _item(101, 1, ADMIN, "rent-g") + _item(102, 1, ADMIN, None)
            + _item(103, 2, ADMIN, "rent-g") + _item(104, 3, ADMIN, "rent-g")
            + _item(105, 4, ADMIN, "rent-p") + _item(106, 5, ADMIN, "rent-p")
            + _item(107, 6, ADMIN, "stale-g")
            + _item(108, 7, ADMIN, "rent-x") + _item(109, 8, USER, "rent-x")
            + _item(110, 9, ADMIN, "rent-y") + _item(111, 10, ADMIN, "rent-y") + _item(112, 11, USER, "rent-y")
            + _item(113, 12, USER, "rent-m") + _item(114, 13, USER, "rent-m")
            + _item(115, 14, USER, "rent-s")
            # ADMIN manages USER_ACCOUNT but only observes INACTIVE_ACCOUNT.
            + "INSERT INTO auth.account_memberships (id, account_id, user_id, role, invited_by_user_id, "
            "joined_at, expires_at) VALUES "
            f"(50, {seed.USER_ACCOUNT}, {ADMIN}, 'manager', {USER}, '{T0}', NULL), "
            f"(51, {seed.INACTIVE_ACCOUNT}, {ADMIN}, 'shadow', {USER}, '{T0}', NULL);",
            pair.run_db,
        )

    monkeypatch.setattr(pair, "reset", reset_with_goals)


def goal_url(goal_id):
    return f"/api/reports/goals/{goal_id}/unlink"


def goal_unlink(pair, user_id, goal_id, **kw):
    return unlink(pair, user_id, goal_url(goal_id), GOAL_TABLES, GOAL_MASK, ignore={"updated_at"}, **kw)


def goal_groups(db):
    return {i: r["link_group_id"] for i, r in rows_by_id(db, "reporting.report_goals").items()}


def item_groups(db):
    return {i: r["link_group_id"] for i, r in rows_by_id(db, "reporting.expense_items").items()}


@pytest.mark.covers(GOAL_PATH)
def test_goal_unlink_leaves_remaining_group_linked(pair, unlink_goals):
    result = goal_unlink(pair, ADMIN, 1).assert_same()
    assert result.rs.status == 200
    assert result.rs.json["link_group_id"] is None
    assert result.rs.json["linked_account_ids"] == []
    groups, items = goal_groups(result.rs_db), item_groups(result.rs_db)
    assert groups[1] is None and groups[2] == groups[3] == G3GRP
    assert items[101] is None and items[102] is None
    assert items[103] == items[104] == "rent-g"


@pytest.mark.covers(GOAL_PATH)
@pytest.mark.parametrize("user_id,goal_id,survivor,survivor_item,source_item", [
    (ADMIN, 4, 5, 106, 105),        # owner, pair
    (ADMIN, 12, 13, 114, 113),      # manager of USER_ACCOUNT unlinking USER's pair
])
def test_goal_unlink_detaches_lone_survivor_and_its_items(
    pair, unlink_goals, user_id, goal_id, survivor, survivor_item, source_item,
):
    result = goal_unlink(pair, user_id, goal_id).assert_same()
    groups, items = goal_groups(result.rs_db), item_groups(result.rs_db)
    assert groups[goal_id] is None and groups[survivor] is None
    assert items[source_item] is None and items[survivor_item] is None


@pytest.mark.covers(GOAL_PATH)
def test_goal_unlink_empty_group_string_has_no_cleanup(pair, unlink_goals):
    result = goal_unlink(pair, ADMIN, 20).assert_same()
    groups = goal_groups(result.rs_db)
    assert groups[20] is None and groups[21] == ""


@pytest.mark.covers(GOAL_PATH)
def test_goal_unlink_balance_goal_response(pair, unlink_goals):
    result = goal_unlink(pair, ADMIN, 17).assert_same()
    assert result.rs.json["target_type"] == "balance"
    assert goal_groups(result.rs_db)[17] is None and goal_groups(result.rs_db)[18] is None


@pytest.mark.covers(GOAL_PATH)
def test_goal_unlink_not_linked_still_clears_stale_item_groups(pair, unlink_goals):
    """Python's item UPDATE is unconditional: even an unlinked goal's items are rewritten."""
    result = goal_unlink(pair, ADMIN, 6).assert_same()
    assert result.rs.status == 200
    assert item_groups(result.rs_db)[107] is None


@pytest.mark.covers(GOAL_PATH)
def test_goal_unlink_writes_only_the_detached_rows(pair, unlink_goals):
    assert_same_writes(pair, ADMIN, goal_url(1), "reporting.report_goals", GOAL_TABLES, {1})
    result = assert_same_writes(pair, ADMIN, goal_url(1), "reporting.expense_items", GOAL_TABLES, {101, 102})
    assert bumped(result.rs_db, "reporting.report_goals") == {1}
    # Unlinked source: no goal write, but every item of the goal is still rewritten.
    result = assert_same_writes(pair, ADMIN, goal_url(6), "reporting.expense_items", GOAL_TABLES, {107})
    assert bumped(result.rs_db, "reporting.report_goals") == set()
    # Lone survivor: both goals and both goals' items.
    result = assert_same_writes(pair, ADMIN, goal_url(12), "reporting.report_goals", GOAL_TABLES, {12, 13})
    assert bumped(result.rs_db, "reporting.expense_items") == {113, 114}


@pytest.mark.covers(GOAL_PATH)
def test_goal_unlink_observer_cannot_write(pair, unlink_goals):
    """Readable through the shadow membership, not writable: 403 on both, nothing written."""
    result = goal_unlink(pair, ADMIN, 14).assert_same()
    assert result.rs.status == 403
    assert goal_groups(result.rs_db)[14] == goal_groups(result.rs_db)[15] == GSHADOW
    assert item_groups(result.rs_db)[115] == "rent-s"


@pytest.mark.covers(GOAL_PATH)
@pytest.mark.parametrize("user_id,goal_id,status", [
    (ADMIN, 999999, 404),
    (ADMIN, 16, 403),          # readable through a membership, goal has no account
    (ADMIN, 19, 404),          # another user's goal with no membership: invisible
    (USER, 8, 403),            # reports:read only: permission denied before any lookup
    (OTHER, 1, 403),           # no reports permissions at all
    (ADMIN, 2 ** 40, 500),
])
def test_goal_unlink_access(pair, unlink_goals, user_id, goal_id, status):
    result = goal_unlink(pair, user_id, goal_id).assert_same()
    assert result.rs.status == status
    assert goal_groups(result.rs_db)[1] == G3GRP


@pytest.mark.covers(GOAL_PATH)
def test_goal_unlink_bad_path_id(pair, unlink_goals):
    assert goal_unlink(pair, ADMIN, "abc").assert_same().rs.status == 422


@pytest.mark.covers(GOAL_PATH)
def test_goal_unlink_requires_auth(pair, unlink_goals):
    assert goal_unlink(pair, None, 1).assert_same().rs.status == 401


@pytest.mark.covers(GOAL_PATH)
def test_goal_unlink_cross_owner_lone_survivor_is_never_written(pair, unlink_goals):
    """GXPAIR: the only other goal (and its item) belongs to USER: not a sibling, never written."""
    result = goal_unlink(pair, ADMIN, 7).assert_same()
    assert goal_groups(result.rs_db)[7] is None and goal_groups(result.rs_db)[8] == GXPAIR
    assert item_groups(result.rs_db)[108] is None and item_groups(result.rs_db)[109] == "rent-x"
    result = assert_same_writes(pair, ADMIN, goal_url(7), "reporting.report_goals", GOAL_TABLES, {7})
    assert bumped(result.rs_db, "reporting.expense_items") == {108}


@pytest.mark.covers(GOAL_PATH)
def test_goal_unlink_cross_owner_rows_do_not_count_as_siblings(pair, unlink_goals):
    """GXTRIO: ADMIN's goal 10 is the only same-owner survivor (items cleared too); USER's 11 stays."""
    result = goal_unlink(pair, ADMIN, 9).assert_same()
    groups, items = goal_groups(result.rs_db), item_groups(result.rs_db)
    assert groups[9] is None and groups[10] is None and groups[11] == GXTRIO
    assert items[110] is None and items[111] is None and items[112] == "rent-y"
    result = assert_same_writes(pair, ADMIN, goal_url(9), "reporting.report_goals", GOAL_TABLES, {9, 10})
    assert bumped(result.rs_db, "reporting.expense_items") == {110, 111}


# ---------------------------------------------------------------------------
# Schedules
# ---------------------------------------------------------------------------

S3GRP, S2GRP, SXPAIR, SXTRIO, SMGR, SSHADOW = "us-trio", "us-pair", "us-xpair", "us-xtrio", "us-mgr", "us-shadow"


def _sched(sched_id, user_id, account_id, name, group):
    grp = "NULL" if group is None else f"'{group}'"
    acct = "NULL" if account_id is None else str(account_id)
    return (
        "INSERT INTO reporting.report_schedules (id, user_id, account_id, name, periodicity, schedule_type, "
        "schedule_days, lookback_value, lookback_unit, is_enabled, recipients, ai_provider, "
        "chart_lookahead_multiplier, retention_count, created_at, updated_at, ai_provider_fallback, "
        f"link_group_id) VALUES ({sched_id}, {user_id}, {acct}, '{name}', 'daily', 'weekly', '[1, 3]', 7, "
        "'days', true, '[{\"email\": \"a@x.test\", \"color_scheme\": \"light\"}, \"b@x.test\"]', 'claude', "
        f"1.5, 10, '2026-09-02', '{T0}', false, {grp}); "
    )


@pytest.fixture
def unlink_schedules(pair, monkeypatch):
    reset = pair.reset

    def reset_with_schedules():
        reset()
        pgcluster.psql(
            "TRUNCATE reporting.report_goals, reporting.report_schedules, reporting.expense_items, "
            "reporting.report_schedule_goals RESTART IDENTITY CASCADE; "
            + _goal(1, ADMIN, seed.ADMIN_ACCOUNT, "Budget A", "gA")
            + _goal(2, ADMIN, seed.PROP_ACCOUNT, "Budget A", "gA")
            + _goal(3, USER, seed.USER_ACCOUNT, "User budget", None)
            + _sched(1, ADMIN, seed.ADMIN_ACCOUNT, "Trio A", S3GRP)
            + _sched(2, ADMIN, seed.PROP_ACCOUNT, "Trio B", S3GRP)
            + _sched(3, ADMIN, seed.PROP_NOSTATE_ACCOUNT, "Trio C", S3GRP)
            + _sched(4, ADMIN, seed.ADMIN_ACCOUNT, "Pair A", S2GRP)
            + _sched(5, ADMIN, seed.PROP_ACCOUNT, "Pair B", S2GRP)
            + _sched(6, ADMIN, seed.ADMIN_ACCOUNT, "Plain", None)
            + _sched(7, ADMIN, seed.ADMIN_ACCOUNT, "XPair admin", SXPAIR)
            + _sched(8, USER, seed.USER_ACCOUNT, "XPair user", SXPAIR)
            + _sched(9, ADMIN, seed.ADMIN_ACCOUNT, "XTrio A", SXTRIO)
            + _sched(10, ADMIN, seed.PROP_ACCOUNT, "XTrio B", SXTRIO)
            + _sched(11, USER, seed.USER_ACCOUNT, "XTrio user", SXTRIO)
            + _sched(12, USER, seed.USER_ACCOUNT, "Mgr A", SMGR)
            + _sched(13, USER, seed.USER_ACCOUNT, "Mgr B", SMGR)
            + _sched(14, USER, seed.INACTIVE_ACCOUNT, "Shadow A", SSHADOW)
            + _sched(15, USER, seed.INACTIVE_ACCOUNT, "Shadow B", SSHADOW)
            + _sched(16, USER, None, "No account", SSHADOW)
            + _sched(17, OTHER, None, "Theirs", "us-theirs")
            + _sched(18, ADMIN, seed.ADMIN_ACCOUNT, "Empty A", "")
            + _sched(19, ADMIN, seed.PROP_ACCOUNT, "Empty B", "")
            + "INSERT INTO reporting.report_schedule_goals (schedule_id, goal_id) VALUES "
            "(1, 1), (1, 2), (2, 1), (4, 1), (12, 3), (14, 3); "
            "INSERT INTO auth.account_memberships (id, account_id, user_id, role, invited_by_user_id, "
            "joined_at, expires_at) VALUES "
            f"(50, {seed.USER_ACCOUNT}, {ADMIN}, 'manager', {USER}, '{T0}', NULL), "
            f"(51, {seed.INACTIVE_ACCOUNT}, {ADMIN}, 'shadow', {USER}, '{T0}', NULL);",
            pair.run_db,
        )

    monkeypatch.setattr(pair, "reset", reset_with_schedules)


def sched_url(schedule_id):
    return f"/api/reports/schedules/{schedule_id}/unlink"


def sched_unlink(pair, user_id, schedule_id, **kw):
    return unlink(
        pair, user_id, sched_url(schedule_id), SCHED_TABLES, SCHED_MASK,
        ignore={"updated_at"}, unordered={"goal_ids"}, **kw,
    )


def sched_groups(db):
    return {i: r["link_group_id"] for i, r in rows_by_id(db, "reporting.report_schedules").items()}


@pytest.mark.covers(SCHED_PATH)
def test_schedule_unlink_leaves_remaining_group_linked(pair, unlink_schedules):
    result = sched_unlink(pair, ADMIN, 1).assert_same()
    assert result.rs.status == 200
    assert result.rs.json["link_group_id"] is None
    assert result.rs.json["linked_account_ids"] == []
    assert sorted(result.rs.json["goal_ids"]) == [1, 2]
    groups = sched_groups(result.rs_db)
    assert groups[1] is None and groups[2] == groups[3] == S3GRP


@pytest.mark.covers(SCHED_PATH)
def test_schedule_unlink_detaches_lone_survivor(pair, unlink_schedules):
    groups = sched_groups(sched_unlink(pair, ADMIN, 4).assert_same().rs_db)
    assert groups[4] is None and groups[5] is None
    # Manager unlinking the owner's pair cleans the survivor under the owner's id.
    groups = sched_groups(sched_unlink(pair, ADMIN, 12).assert_same().rs_db)
    assert groups[12] is None and groups[13] is None


@pytest.mark.covers(SCHED_PATH)
def test_schedule_unlink_not_linked_is_a_noop(pair, unlink_schedules):
    result = sched_unlink(pair, ADMIN, 6).assert_same()
    assert result.rs.status == 200
    assert result.rs.json["link_group_id"] is None


@pytest.mark.covers(SCHED_PATH)
def test_schedule_unlink_empty_group_string_has_no_cleanup(pair, unlink_schedules):
    result = sched_unlink(pair, ADMIN, 18).assert_same()
    groups = sched_groups(result.rs_db)
    assert groups[18] is None and groups[19] == ""


@pytest.mark.covers(SCHED_PATH)
def test_schedule_unlink_writes_only_the_detached_rows(pair, unlink_schedules):
    t = "reporting.report_schedules"
    assert_same_writes(pair, ADMIN, sched_url(1), t, SCHED_TABLES, {1})
    assert_same_writes(pair, ADMIN, sched_url(4), t, SCHED_TABLES, {4, 5})
    assert_same_writes(pair, ADMIN, sched_url(6), t, SCHED_TABLES, set())


@pytest.mark.covers(SCHED_PATH)
def test_schedule_unlink_observer_cannot_write(pair, unlink_schedules):
    result = sched_unlink(pair, ADMIN, 14).assert_same()
    assert result.rs.status == 403
    groups = sched_groups(result.rs_db)
    assert groups[14] == groups[15] == SSHADOW


@pytest.mark.covers(SCHED_PATH)
@pytest.mark.parametrize("user_id,schedule_id,status", [
    (ADMIN, 999999, 404),
    (ADMIN, 16, 403),          # another user's schedule with no account: no manager access
    (ADMIN, 17, 403),          # another user's schedule, no membership at all (Python 403, not 404)
    (USER, 8, 403),            # reports:read only
    (OTHER, 1, 403),           # no reports permissions
    (ADMIN, 2 ** 40, 500),
])
def test_schedule_unlink_access(pair, unlink_schedules, user_id, schedule_id, status):
    result = sched_unlink(pair, user_id, schedule_id).assert_same()
    assert result.rs.status == status
    assert sched_groups(result.rs_db)[1] == S3GRP


@pytest.mark.covers(SCHED_PATH)
def test_schedule_unlink_bad_path_id(pair, unlink_schedules):
    assert sched_unlink(pair, ADMIN, "abc").assert_same().rs.status == 422


@pytest.mark.covers(SCHED_PATH)
def test_schedule_unlink_requires_auth(pair, unlink_schedules):
    assert sched_unlink(pair, None, 1).assert_same().rs.status == 401


@pytest.mark.covers(SCHED_PATH)
def test_schedule_unlink_cross_owner_lone_survivor_is_never_written(pair, unlink_schedules):
    """SXPAIR: the only other schedule belongs to USER: not a sibling, never written."""
    result = sched_unlink(pair, ADMIN, 7).assert_same()
    groups = sched_groups(result.rs_db)
    assert groups[7] is None and groups[8] == SXPAIR
    assert_same_writes(pair, ADMIN, sched_url(7), "reporting.report_schedules", SCHED_TABLES, {7})


@pytest.mark.covers(SCHED_PATH)
def test_schedule_unlink_cross_owner_rows_do_not_count_as_siblings(pair, unlink_schedules):
    """SXTRIO: ADMIN's schedule 10 is the only same-owner survivor; USER's 11 stays."""
    result = sched_unlink(pair, ADMIN, 9).assert_same()
    groups = sched_groups(result.rs_db)
    assert groups[9] is None and groups[10] is None and groups[11] == SXTRIO
    assert_same_writes(pair, ADMIN, sched_url(9), "reporting.report_schedules", SCHED_TABLES, {9, 10})
