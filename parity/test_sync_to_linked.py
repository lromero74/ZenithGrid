"""Differential parity for the three manual link-group sync routes.

  POST /api/bots/{bot_id}/sync-to-linked
  POST /api/reports/goals/{goal_id}/sync-to-linked
  POST /api/reports/schedules/{schedule_id}/sync-to-linked

Each run compares the response AND the resulting database rows (whole tables, so a stray write
to any sibling, other owner or unrelated row fails the test), then pins the contract the port
must keep: config only, never trading/runtime/per-account state, owner scoping (CLAUDE.md rule
12), the write-access filter, and the live-risk acknowledgement.

What Python does, and Rust must reproduce:
- Bots: BOT_SYNC_FIELDS are copied to every sibling the caller may WRITE (same owner, same link
  group); the trading-pair junction rows are reconciled from the source's ``product_ids`` JSON.
  ``is_active``, balances, secrets and runtime columns are never touched.
- Goals: GOAL_SYNC_FIELDS (derived ``target_value`` excepted for expenses goals) plus the expense
  items (matched by ``link_group_id``; saved-so-far balances kept; new items start at zero;
  items missing on the source are deleted; local-only items are left alone).
- Schedules: SCHEDULE_SYNC_FIELDS + recipients, ``next_run_at`` recomputed (never copied),
  ``last_run_at`` untouched; goal links reconciled by goal link group on the sibling's account.
- Sync toward a non-paper (live, or flag NULL) account needs ``acknowledge_live_risk``.
- Python's ``onupdate`` bumps ``updated_at`` on every row written and only on those.

Python bugs found while porting (fixed in both backends together with the port):
- ``sync_linked_goal_items`` recalculated the sibling's ``target_value`` before its item writes
  were flushed (``autoflush=False``), so new items were missed and deleted ones still counted.
- It also recalculated for non-expenses siblings, overwriting a balance goal's target.
"""

import json
import re

import pytest

import harness
import pgcluster
import seed

USER, OTHER, ADMIN = seed.USER_ID, seed.OTHER_ID, seed.ADMIN_ID
T0 = seed.T0.strftime("%Y-%m-%d %H:%M:%S")
T0_ISO = T0.replace(" ", "T")

BOT_PATH = "POST /api/bots/{bot_id}/sync-to-linked"
GOAL_PATH = "POST /api/reports/goals/{goal_id}/sync-to-linked"
SCHED_PATH = "POST /api/reports/schedules/{schedule_id}/sync-to-linked"

# Extra accounts. USER: 70/71 paper, 72 paper flag NULL (treated as live). ADMIN: 73/74 paper,
# 75 paper flag NULL. The seed's own accounts: 1 (USER, live), 2 (ADMIN, paper), 3 (USER, live,
# inactive), 4/5/6 (ADMIN, live).
U_PAPER1, U_PAPER2, U_NULLFLAG = 70, 71, 72
A_PAPER1, A_PAPER2, A_NULLFLAG = 73, 74, 75
LIVE_USER, PAPER_ADMIN, LIVE_USER_OLD, PROP, PROP2 = (
    seed.USER_ACCOUNT, seed.ADMIN_ACCOUNT, seed.INACTIVE_ACCOUNT, seed.PROP_ACCOUNT, seed.PROP_NOSTATE_ACCOUNT,
)

MISSING = harness.MISSING
FIXTURE_MIN_ID = 1000


def lit(value):
    """SQL literal for a Python value (fixtures only; never request data)."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, (dict, list)):
        return "'" + json.dumps(value).replace("'", "''") + "'"
    return "'" + str(value).replace("'", "''") + "'"


def insert(table, **cols):
    names = ", ".join(cols)
    values = ", ".join(lit(v) for v in cols.values())
    return f"INSERT INTO {table} ({names}) VALUES ({values}); "


def extra_accounts_sql():
    def acct(account_id, user_id, name, paper):
        return insert(
            "trading.accounts", id=account_id, user_id=user_id, name=name, type="cex", is_default=False,
            is_active=True, exchange="paper" if paper else "coinbase", created_at=T0, updated_at=T0,
            is_paper_trading=paper,
        )

    return (
        acct(U_PAPER1, USER, "Paper U1", True) + acct(U_PAPER2, USER, "Paper U2", True)
        + acct(U_NULLFLAG, USER, "Unflagged U", None)
        + acct(A_PAPER1, ADMIN, "Paper A1", True) + acct(A_PAPER2, ADMIN, "Paper A2", True)
        + acct(A_NULLFLAG, ADMIN, "Unflagged A", None)
    )


def rows_by_id(db, table):
    return {row["id"]: row for row in db[table]}


def baseline(pair, tables, mask):
    """The fixture state, masked exactly like the post-call snapshots."""
    pair.reset()
    return harness.snapshot(pair.run_db, tables, mask)


def changed(before, after, table):
    """{row id: sorted changed columns} for rows that differ; '+' added, '-' removed."""
    old, new = rows_by_id(before, table), rows_by_id(after, table)
    out = {}
    for row_id in old.keys() | new.keys():
        if row_id not in old:
            out[row_id] = ["+"]
        elif row_id not in new:
            out[row_id] = ["-"]
        else:
            cols = sorted(c for c in new[row_id] if new[row_id][c] != old[row_id].get(c))
            if cols:
                out[row_id] = cols
    return out


def bumped(db, table):
    """Row ids whose updated_at moved off T0, i.e. were written. The seed's own bots (ids below
    FIXTURE_MIN_ID) carry their own timestamps and are ignored; reporting fixtures truncate the seed."""
    floor = FIXTURE_MIN_ID if table == "trading.bots" else 0
    return {i for i, row in rows_by_id(db, table).items() if i >= floor and row["updated_at"] != T0_ISO}


def sync_call(pair, user_id, url, body, tables, mask, **kw):
    token = None if user_id is None else seed.token(user_id)
    return pair.call("POST", url, token=token, json_body=body, tables=tables, ignore_columns=mask, **kw)


def bumped_by(pair, user_id, url, body, tables, table):
    """Both backends bump (and write) exactly the same rows; return them."""
    result = pair.call("POST", url, token=seed.token(user_id), json_body=body, tables=tables)
    py_set, rs_set = bumped(result.py_db, table), bumped(result.rs_db, table)
    assert py_set == rs_set, f"python bumped {sorted(py_set)}, rust bumped {sorted(rs_set)}"
    return rs_set


# ---------------------------------------------------------------------------
# Bots
# ---------------------------------------------------------------------------

BOT_TABLES = [
    "trading.bots", "trading.bot_products", "trading.accounts",
    # JSON NULL vs SQL NULL is invisible to row_to_json; pin it through json_typeof.
    "(SELECT id, json_typeof(strategy_config) AS cfg_type, json_typeof(product_ids) AS pids_type FROM trading.bots)",
]
BOT_MASK = ["trading.bots.updated_at", "trading.bot_products.created_at"]

BOT_CONFIG = [
    "description", "strategy_type", "strategy_config", "product_id", "product_ids",
    "split_budget_across_pairs", "budget_percentage", "exchange_type", "market_type", "chain_id",
    "dex_router", "rpc_url", "wallet_address", "check_interval_seconds", "bot_rebalancer_enabled",
    "bot_rebalancer_target_pct",
]

BOT_SRC = dict(
    description="Source desc", strategy_type="indicator_based",
    strategy_config={"a": 1, "nested": {"x": [1, 2]}}, product_id="ETH-USD", product_ids=["ETH-USD", "BTC-USD"],
    split_budget_across_pairs=True, budget_percentage=25.0, exchange_type="cex", market_type="spot",
    chain_id=None, dex_router=None, rpc_url=None, wallet_address=None, check_interval_seconds=300,
    bot_rebalancer_enabled=True, bot_rebalancer_target_pct=12.5,
)
BOT_SIB = dict(
    description="Old desc", strategy_type="grid", strategy_config={"old": True, "keep": [1]},
    product_id="SOL-USD", product_ids=["SOL-USD", "DOGE-USD"], split_budget_across_pairs=False,
    budget_percentage=5.0, exchange_type="dex", market_type="perps", chain_id=8453, dex_router="0xrouter",
    rpc_url="https://rpc.example", wallet_address="0xwallet", check_interval_seconds=60,
    bot_rebalancer_enabled=False, bot_rebalancer_target_pct=0.0,
)
# Runtime / trading / secret columns sync must never touch (distinct per row).
BOT_NEVER_SYNCED = [
    "name", "user_id", "account_id", "is_active", "reserved_btc_balance", "reserved_usd_balance",
    "reserved_usd_for_longs", "reserved_btc_for_shorts", "wallet_private_key", "webhook_token",
    "seasonality_paused", "soft_ceiling_effective_max", "soft_ceiling_dynamic_max", "last_signal_check",
    "total_running_seconds", "last_started_at", "created_at",
]

G_PAPER, G_LIVE, G_MGR, G_X, G_ORPHAN, G_SINGLE, G_BAD = (
    "sb-paper", "sb-live", "sb-mgr", "sb-x", "sb-orphan", "sb-single", "sb-bad",
)
G_SHADOW, G_NOACC, G_OWNED = "sb-shadow", "sb-noacc", "sb-owned"


def _bot(bot_id, user_id, account_id, name, group, cfg=None, **over):
    row = dict(
        id=bot_id, user_id=user_id, account_id=account_id, name=name, link_group_id=group,
        **(BOT_SIB if cfg is None else cfg),
        is_active=bot_id % 2 == 1, reserved_btc_balance=bot_id / 1000.0, reserved_usd_balance=bot_id * 10.0,
        reserved_usd_for_longs=bot_id * 1.5, reserved_btc_for_shorts=bot_id * 0.001,
        wallet_private_key=f"pk-{bot_id}", webhook_token=f"wh-{bot_id}", seasonality_paused=bot_id % 2 == 0,
        soft_ceiling_effective_max=bot_id % 7, soft_ceiling_dynamic_max=bot_id % 5,
        last_signal_check=T0, total_running_seconds=float(bot_id), last_started_at=T0,
        created_at="2026-08-01 10:00:00", updated_at=T0,
    )
    row.update(over)
    return insert("trading.bots", **row)


def _src(bot_id, user_id, account_id, name, group, **over):
    return _bot(bot_id, user_id, account_id, name, group, cfg=BOT_SRC, **over)


def _prods(bot_id, *products):
    return "".join(insert("trading.bot_products", bot_id=bot_id, product_id=p, created_at=T0) for p in products)


@pytest.fixture
def sync_bots(pair, monkeypatch):
    reset = pair.reset

    def reset_with_sync_bots():
        reset()
        pgcluster.psql(
            extra_accounts_sql()
            + "TRUNCATE trading.bot_products RESTART IDENTITY; "
            # Paper-only group; the source sits on USER's live account (a source never needs ack).
            + _src(1100, USER, LIVE_USER, "Src paper", G_PAPER)
            + _bot(1101, USER, U_PAPER1, "Sib A", G_PAPER)
            + _bot(1102, USER, U_PAPER2, "Sib B", G_PAPER)
            + _bot(1103, USER, U_PAPER2, "Sib C", G_PAPER)
            # Mixed group: siblings on a live, a paper and a NULL-flag account.
            + _src(1200, USER, U_PAPER1, "Src live", G_LIVE)
            + _bot(1201, USER, LIVE_USER, "Live sib", G_LIVE)
            + _bot(1202, USER, U_PAPER2, "Paper sib", G_LIVE)
            + _bot(1203, USER, U_NULLFLAG, "Unflagged sib", G_LIVE)
            # Manager group: ADMIN-owned; USER manages account 2, only observes 4, nothing on 5.
            + _src(1400, ADMIN, PAPER_ADMIN, "Mgr src", G_MGR)
            + _bot(1401, ADMIN, PAPER_ADMIN, "Mgr writable sib", G_MGR)
            + _bot(1402, ADMIN, PROP, "Mgr observer sib", G_MGR)
            + _bot(1403, ADMIN, PROP2, "Mgr invisible sib", G_MGR)
            # Cross-owner: ADMIN's bot in USER's group, on an account USER may write (manager).
            + _src(1500, USER, U_PAPER1, "X src", G_X)
            + _bot(1501, USER, U_PAPER2, "X same-owner sib", G_X)
            + _bot(1502, ADMIN, PAPER_ADMIN, "X other-owner sib", G_X)
            # Ownerless legacy rows (user_id NULL) group among themselves only.
            + _src(1600, None, U_PAPER1, "Orphan src", G_ORPHAN)
            + _bot(1601, None, U_PAPER2, "Orphan sib", G_ORPHAN)
            + _bot(1602, USER, U_PAPER2, "Owned in orphan group", G_ORPHAN)
            # Pair fallback: product_ids NULL, product_id set; sibling drops to that one pair.
            + _src(1900, USER, U_PAPER1, "Single src", G_SINGLE, product_ids=None, product_id="SOL-USD")
            + _bot(1901, USER, U_PAPER2, "Single sib", G_SINGLE)
            # Unlinked and empty-string group sources.
            + _src(1700, USER, U_PAPER1, "Unlinked", None)
            + _src(1701, USER, U_PAPER1, "Empty group", "")
            + _bot(1702, USER, U_PAPER2, "Empty group sib", "")
            # Sources the caller cannot write: observer-only account, no-membership account.
            + _src(1800, ADMIN, PROP, "Observer src", G_SHADOW) + _bot(1801, ADMIN, PROP, "Observer sib", G_SHADOW)
            # ...with a sibling USER could write (manager of account 2): refusing the source must
            # leave it alone too, not merely fail the response afterwards.
            + _bot(1802, ADMIN, PAPER_ADMIN, "Observer group writable sib", G_SHADOW)
            + _src(1810, ADMIN, PROP2, "No access src", G_NOACC) + _bot(1811, ADMIN, PROP2, "No access sib", G_NOACC)
            # Bots USER owns on accounts it cannot write: owner access alone makes them writable.
            + _src(2100, USER, U_PAPER1, "Owned src", G_OWNED)
            + _bot(2101, USER, None, "Owned, no account", G_OWNED)
            + _bot(2102, USER, PROP, "Owned on an observer-only account", G_OWNED)
            # Atomicity: a product id that cannot be stored (int) makes the whole sync 500.
            + _src(2000, USER, U_PAPER1, "Bad pairs src", G_BAD, product_ids=[1], product_id="ETH-USD")
            + _bot(2001, USER, U_PAPER2, "Bad pairs sib A", G_BAD)
            + _bot(2002, USER, U_PAPER2, "Bad pairs sib B", G_BAD)
            # Stored junction superset: source junction carries SOL-USD beyond
            # its selected product_ids; sibling budget drifted under its
            # rebalancer (same anchor). Neither is config drift (v5.0.7).
            + _src(2200, USER, U_PAPER1, "Super src", "sb-superset")
            + _src(2201, USER, U_PAPER2, "Super sib", "sb-superset", budget_percentage=69.93)
            + _prods(2200, "ETH-USD", "BTC-USD", "SOL-USD")
            + _prods(2201, "ETH-USD", "BTC-USD")
            + _prods(1100, "ETH-USD", "BTC-USD")
            + _prods(1101, "SOL-USD", "DOGE-USD")
            + _prods(1102, "ETH-USD", "BTC-USD")
            + _prods(1201, "SOL-USD")
            + _prods(1901, "ETH-USD")
            + _prods(2001, "SOL-USD")
            # USER manages ADMIN's paper account 2 and only observes the prop account 4.
            + "INSERT INTO auth.account_memberships (id, account_id, user_id, role, invited_by_user_id, "
            "joined_at, expires_at) VALUES "
            f"(50, {PAPER_ADMIN}, {USER}, 'manager', {ADMIN}, '{T0}', NULL), "
            f"(51, {PROP}, {USER}, 'shadow', {ADMIN}, '{T0}', NULL);",
            pair.run_db,
        )

    monkeypatch.setattr(pair, "reset", reset_with_sync_bots)


def bot_url(bot_id):
    return f"/api/bots/{bot_id}/sync-to-linked"


def bot_sync(pair, user_id, bot_id, body=None, **kw):
    return sync_call(pair, user_id, bot_url(bot_id), {} if body is None else body, BOT_TABLES, BOT_MASK, **kw)


def assert_bot_config_copied(db, source_id, sibling_ids):
    bots = rows_by_id(db, "trading.bots")
    for sibling in sibling_ids:
        for col in BOT_CONFIG:
            # A rebalancer-managed live budget is recomputed from the
            # synced target anchor, never copied (v5.0.7).
            if col == "budget_percentage" and bots[source_id]["bot_rebalancer_enabled"]:
                continue
            assert bots[sibling][col] == bots[source_id][col], f"bot {sibling}.{col}"


def assert_bot_sync_touched_only(before, after, synced):
    """Config columns only, on the synced bots only; never runtime/trading/secret columns."""
    diff = changed(before, after, "trading.bots")
    assert set(diff) <= set(synced), f"rows written outside the synced set: {diff}"
    for row_id, cols in diff.items():
        assert set(cols) <= set(BOT_CONFIG), f"bot {row_id} changed non-config columns {cols}"
    assert changed(before, after, "trading.accounts") == {}


@pytest.mark.covers(BOT_PATH)
@pytest.mark.parametrize("scope", ["all", "definition"])
def test_bot_sync_default_targets_every_writable_sibling(pair, sync_bots, scope):
    before = baseline(pair, BOT_TABLES, BOT_MASK)
    result = bot_sync(pair, USER, 1100, {"scope": scope}).assert_same()
    assert result.rs.status == 200
    assert result.rs.json["synced_bot_ids"] == [1101, 1102, 1103]
    assert result.rs.json["id"] == 1100 and result.rs.json["link_group_id"] == G_PAPER
    assert result.rs.json["in_sync"] is True
    assert result.rs.json["linked_account_ids"] == sorted({LIVE_USER, U_PAPER1, U_PAPER2})
    assert_bot_config_copied(result.rs_db, 1100, [1101, 1102, 1103])
    assert_bot_sync_touched_only(before, result.rs_db, {1101, 1102, 1103})
    # Trading pairs follow the source's selected product_ids set, not its junction rows.
    pairs = {}
    for row in result.rs_db["trading.bot_products"]:
        if not row["deselected"]:
            pairs.setdefault(row["bot_id"], set()).add(row["product_id"])
    assert pairs[1101] == pairs[1102] == pairs[1103] == pairs[1100] == {"ETH-USD", "BTC-USD"}
    # Source is rebalancer-managed: siblings keep their live budget (5.0);
    # only the anchor (enabled + target) syncs.
    bots = rows_by_id(result.rs_db, "trading.bots")
    for sibling in (1101, 1102, 1103):
        assert bots[sibling]["budget_percentage"] == 5.0
        assert bots[sibling]["bot_rebalancer_enabled"] is True
        assert bots[sibling]["bot_rebalancer_target_pct"] == 12.5


@pytest.mark.covers(BOT_PATH)
def test_bot_sync_reconciles_stored_junction_superset(pair, sync_bots):
    """Selected pairs are authoritative: a push heals stored junction
    rows on BOTH bots down to the selected set, and a rebalancer-managed
    budget difference does not count as drift."""
    result = bot_sync(pair, USER, 2200).assert_same()
    assert result.rs.status == 200
    assert result.rs.json["synced_bot_ids"] == [2201]
    assert result.rs.json["in_sync"] is True
    pairs = {}
    deselected = {}
    for row in result.rs_db["trading.bot_products"]:
        target = deselected if row["deselected"] else pairs
        target.setdefault(row["bot_id"], set()).add(row["product_id"])
    assert pairs[2200] == pairs[2201] == {"ETH-USD", "BTC-USD"}
    # The healed-away pair is remembered as deselected, not deleted, so
    # the pair monitor cannot resurrect it as a "new" listing.
    assert deselected.get(2200) == {"SOL-USD"}
    bots = rows_by_id(result.rs_db, "trading.bots")
    assert bots[2201]["budget_percentage"] == 69.93  # live value untouched


@pytest.mark.covers(BOT_PATH)
def test_bot_sync_never_copies_enabled_state_balances_or_secrets(pair, sync_bots):
    result = bot_sync(pair, USER, 1100).assert_same()
    bots, base = rows_by_id(result.rs_db, "trading.bots"), baseline(pair, BOT_TABLES, BOT_MASK)
    baseline_bots = rows_by_id(base, "trading.bots")
    for bot_id in (1100, 1101, 1102, 1103):
        for col in BOT_NEVER_SYNCED:
            assert bots[bot_id][col] == baseline_bots[bot_id][col], f"bot {bot_id}.{col} changed"
    # The fixtures really do differ per row, so the assertion above has teeth.
    assert bots[1101]["is_active"] != bots[1102]["is_active"]
    assert bots[1101]["wallet_private_key"] != bots[1100]["wallet_private_key"]


@pytest.mark.covers(BOT_PATH)
def test_bot_sync_writes_only_the_synced_siblings(pair, sync_bots):
    t = "trading.bots"
    assert bumped_by(pair, USER, bot_url(1100), {}, BOT_TABLES, t) == {1101, 1102, 1103}
    assert bumped_by(pair, USER, bot_url(1100), {"target_bot_id": 1102}, BOT_TABLES, t) == {1102}
    assert bumped_by(pair, USER, bot_url(1100), {"target_account_id": U_PAPER1}, BOT_TABLES, t) == {1101}


@pytest.mark.covers(BOT_PATH)
def test_bot_sync_target_bot_id_narrows(pair, sync_bots):
    before = baseline(pair, BOT_TABLES, BOT_MASK)
    result = bot_sync(pair, USER, 1100, {"target_bot_id": 1103}).assert_same()
    assert result.rs.json["synced_bot_ids"] == [1103]
    assert result.rs.json["in_sync"] is False  # the other siblings still drift
    assert_bot_sync_touched_only(before, result.rs_db, {1103})
    assert_bot_config_copied(result.rs_db, 1100, [1103])
    assert rows_by_id(result.rs_db, "trading.bots")[1101]["description"] == "Old desc"


@pytest.mark.covers(BOT_PATH)
def test_bot_sync_target_account_id_narrows_to_its_single_bot(pair, sync_bots):
    result = bot_sync(pair, USER, 1100, {"target_account_id": U_PAPER1}).assert_same()
    assert result.rs.json["synced_bot_ids"] == [1101]


@pytest.mark.covers(BOT_PATH)
def test_bot_sync_target_bot_id_wins_over_target_account_id(pair, sync_bots):
    result = bot_sync(pair, USER, 1100, {"target_bot_id": 1101, "target_account_id": U_PAPER2}).assert_same()
    assert result.rs.json["synced_bot_ids"] == [1101]


@pytest.mark.covers(BOT_PATH)
def test_bot_sync_target_account_with_two_bots_is_ambiguous(pair, sync_bots):
    result = bot_sync(pair, USER, 1100, {"target_account_id": U_PAPER2}).assert_same()
    assert result.rs.status == 400
    assert result.rs.json["detail"] == "Multiple linked bots on target account — pick target_bot_id"


@pytest.mark.covers(BOT_PATH)
@pytest.mark.parametrize("body,detail", [
    ({"target_bot_id": 999999}, "Target bot not found in this link group or not writable"),
    ({"target_bot_id": 1100}, "Target bot not found in this link group or not writable"),   # the source itself
    ({"target_bot_id": 1201}, "Target bot not found in this link group or not writable"),   # another group
    ({"target_bot_id": 0}, "Target bot not found in this link group or not writable"),      # 0 is not "absent"
    ({"target_account_id": 999999}, "No linked bot on the target account"),
    ({"target_account_id": PAPER_ADMIN}, "No linked bot on the target account"),
    ({"target_account_id": 0}, "No linked bot on the target account"),
])
def test_bot_sync_unknown_target_is_404_and_writes_nothing(pair, sync_bots, body, detail):
    before = baseline(pair, BOT_TABLES, BOT_MASK)
    result = bot_sync(pair, USER, 1100, body).assert_same()
    assert result.rs.status == 404 and result.rs.json["detail"] == detail
    assert changed(before, result.rs_db, "trading.bots") == {}


@pytest.mark.covers(BOT_PATH)
def test_bot_sync_live_account_requires_acknowledgement(pair, sync_bots):
    before = baseline(pair, BOT_TABLES, BOT_MASK)
    result = bot_sync(pair, USER, 1200).assert_same()
    assert result.rs.status == 400
    assert result.rs.json["detail"] == (
        "Target includes non-paper (live) account(s) (User CB, Unflagged U). Pass acknowledge_live_risk=true "
        "to confirm you understand this affects live configuration."
    )
    for body in ({"acknowledge_live_risk": False}, {"target_account_id": LIVE_USER}, {"target_bot_id": 1203}):
        assert bot_sync(pair, USER, 1200, body).assert_same().rs.status == 400
    # Nothing was written by the refused calls.
    assert changed(before, result.rs_db, "trading.bots") == {}


@pytest.mark.covers(BOT_PATH)
def test_bot_sync_live_names_only_the_live_targets(pair, sync_bots):
    result = bot_sync(pair, USER, 1200, {"target_bot_id": 1203}).assert_same()
    assert "(Unflagged U)" in result.rs.json["detail"]
    result = bot_sync(pair, USER, 1200, {"target_account_id": LIVE_USER}).assert_same()
    assert "(User CB)" in result.rs.json["detail"]


@pytest.mark.covers(BOT_PATH)
@pytest.mark.parametrize("body,synced", [
    ({"acknowledge_live_risk": True}, [1201, 1202, 1203]),
    ({"acknowledge_live_risk": True, "target_account_id": LIVE_USER}, [1201]),
    ({"acknowledge_live_risk": "yes", "target_bot_id": 1203}, [1203]),
    ({"target_bot_id": 1202}, [1202]),                           # paper target: no ack needed
    ({"target_account_id": U_PAPER2}, [1202]),
    ({"target_bot_id": "1202", "acknowledge_live_risk": 0}, [1202]),
])
def test_bot_sync_live_acknowledged_or_paper_only(pair, sync_bots, body, synced):
    before = baseline(pair, BOT_TABLES, BOT_MASK)
    result = bot_sync(pair, USER, 1200, body).assert_same()
    assert result.rs.status == 200 and result.rs.json["synced_bot_ids"] == synced
    assert_bot_sync_touched_only(before, result.rs_db, set(synced))
    assert_bot_config_copied(result.rs_db, 1200, synced)
    # The source has no junction rows at all: pairs come from its product_ids JSON.
    for sibling in synced:
        pairs = {
            r["product_id"] for r in result.rs_db["trading.bot_products"]
            if r["bot_id"] == sibling and not r["deselected"]
        }
        assert pairs == {"ETH-USD", "BTC-USD"}, sibling


@pytest.mark.covers(BOT_PATH)
def test_bot_sync_items_scope_is_rejected_before_any_lookup(pair, sync_bots):
    for bot_id in (1100, 1700, 999999, 1800):
        result = bot_sync(pair, USER, bot_id, {"scope": "items"}).assert_same()
        assert result.rs.status == 400
        assert result.rs.json["detail"] == "Bots have no items to sync: scope must be 'all' or 'definition'"


@pytest.mark.covers(BOT_PATH)
@pytest.mark.parametrize("bot_id", [1700, 1701])
def test_bot_sync_not_linked_is_400(pair, sync_bots, bot_id):
    result = bot_sync(pair, USER, bot_id).assert_same()
    assert result.rs.status == 400 and result.rs.json["detail"] == "Bot is not linked to any group"


@pytest.mark.covers(BOT_PATH)
def test_bot_sync_manager_syncs_only_the_siblings_it_may_write(pair, sync_bots):
    """1402 (observer) and 1403 (no membership) are filtered out silently; the live ones need no ack."""
    before = baseline(pair, BOT_TABLES, BOT_MASK)
    result = bot_sync(pair, USER, 1400).assert_same()
    assert result.rs.status == 200 and result.rs.json["synced_bot_ids"] == [1401]
    assert_bot_sync_touched_only(before, result.rs_db, {1401})
    assert_bot_config_copied(result.rs_db, 1400, [1401])


@pytest.mark.covers(BOT_PATH)
@pytest.mark.parametrize("body,detail", [
    ({"target_bot_id": 1402}, "Target bot not found in this link group or not writable"),
    ({"target_bot_id": 1403}, "Target bot not found in this link group or not writable"),
    ({"target_account_id": PROP}, "No linked bot on the target account"),
    ({"target_account_id": PROP2}, "No linked bot on the target account"),
])
def test_bot_sync_non_writable_sibling_cannot_be_targeted(pair, sync_bots, body, detail):
    before = baseline(pair, BOT_TABLES, BOT_MASK)
    result = bot_sync(pair, USER, 1400, {**body, "acknowledge_live_risk": True}).assert_same()
    assert result.rs.status == 404 and result.rs.json["detail"] == detail
    assert changed(before, result.rs_db, "trading.bots") == {}


@pytest.mark.covers(BOT_PATH)
def test_bot_sync_owned_bots_are_writable_on_accounts_the_caller_cannot_write(pair, sync_bots):
    """The write filter is `owner OR manager of the account`: 2101 has no account and 2102 sits on an
    account USER only observes, yet both are USER's own bots."""
    before = baseline(pair, BOT_TABLES, BOT_MASK)
    result = bot_sync(pair, USER, 2100, {"acknowledge_live_risk": True}).assert_same()
    assert result.rs.status == 200 and result.rs.json["synced_bot_ids"] == [2101, 2102]
    assert_bot_sync_touched_only(before, result.rs_db, {2101, 2102})
    assert_bot_config_copied(result.rs_db, 2100, [2101, 2102])
    assert bot_sync(pair, USER, 2100).assert_same().rs.status == 400          # 2102's account is live
    result = bot_sync(pair, USER, 2100, {"target_account_id": PROP, "acknowledge_live_risk": True}).assert_same()
    assert result.rs.json["synced_bot_ids"] == [2102]


@pytest.mark.covers(BOT_PATH)
@pytest.mark.parametrize("bot_id", [1800, 1810, 999999])
def test_bot_sync_source_the_caller_cannot_write_is_404(pair, sync_bots, bot_id):
    """1800 is readable through a shadow membership but not writable: 404 like every bot write."""
    before = baseline(pair, BOT_TABLES, BOT_MASK)
    result = bot_sync(pair, USER, bot_id).assert_same()
    assert result.rs.status == 404 and result.rs.json["detail"] == "Bot not found"
    assert changed(before, result.rs_db, "trading.bots") == {}


@pytest.mark.covers(BOT_PATH)
def test_bot_sync_never_writes_another_owners_row_in_the_group(pair, sync_bots):
    """1502 belongs to ADMIN but sits on an account USER manages: not a sibling, never written."""
    before = baseline(pair, BOT_TABLES, BOT_MASK)
    result = bot_sync(pair, USER, 1500).assert_same()
    assert result.rs.json["synced_bot_ids"] == [1501]
    assert changed(before, result.rs_db, "trading.bots").keys() == {1501}
    assert rows_by_id(result.rs_db, "trading.bots")[1502] == rows_by_id(before, "trading.bots")[1502]
    # ...and cannot be forced in through either narrowing.
    for body in ({"target_bot_id": 1502}, {"target_account_id": PAPER_ADMIN}):
        result = bot_sync(pair, USER, 1500, body).assert_same()
        assert result.rs.status == 404
        assert changed(before, result.rs_db, "trading.bots") == {}


@pytest.mark.covers(BOT_PATH)
def test_bot_sync_ownerless_rows_group_with_ownerless_rows_only(pair, sync_bots):
    """Python compares owners with `user_id IS NULL`: 1601 syncs, USER's own 1602 does not."""
    before = baseline(pair, BOT_TABLES, BOT_MASK)
    # The sibling listing in the response is a pre-existing metadata difference for ownerless groups.
    result = bot_sync(pair, USER, 1600, ignore={"linked_account_ids"}).assert_same()
    assert result.rs.status == 200 and result.rs.json["synced_bot_ids"] == [1601]
    assert changed(before, result.rs_db, "trading.bots").keys() == {1601}


@pytest.mark.covers(BOT_PATH)
def test_bot_sync_pairs_fall_back_to_product_id_and_json_null_is_kept(pair, sync_bots):
    """product_ids NULL: the sibling keeps exactly [product_id]; its product_ids becomes JSON null."""
    result = bot_sync(pair, USER, 1900).assert_same()
    assert result.rs.json["synced_bot_ids"] == [1901]
    pairs = {
        r["product_id"] for r in result.rs_db["trading.bot_products"]
        if r["bot_id"] == 1901 and not r["deselected"]
    }
    assert pairs == {"SOL-USD"}
    types = rows_by_id(result.rs_db, BOT_TABLES[3])
    assert types[1901]["pids_type"] == "null"        # JSON null, as SQLAlchemy persists a Python None
    assert types[1901]["cfg_type"] == "object"


@pytest.mark.covers(BOT_PATH)
def test_bot_sync_unstorable_pair_rolls_everything_back(pair, sync_bots):
    """product_ids [1]: the junction insert fails; Python rolls the whole request back, so must Rust."""
    before = baseline(pair, BOT_TABLES, BOT_MASK)
    result = bot_sync(pair, USER, 2000).assert_same()
    assert result.rs.status == 500
    for table in BOT_TABLES:
        assert result.rs_db[table] == before[table], table


@pytest.mark.covers(BOT_PATH)
@pytest.mark.parametrize("body", [None, {}, {"scope": "all", "target_bot_id": None, "target_account_id": None}])
def test_bot_sync_body_defaults(pair, sync_bots, body):
    result = bot_sync(pair, USER, 1100, body).assert_same()
    assert result.rs.status == 200 and result.rs.json["synced_bot_ids"] == [1101, 1102, 1103]


@pytest.mark.covers(BOT_PATH)
@pytest.mark.parametrize("body", [
    {"scope": "bogus"}, {"scope": 5}, {"scope": None}, {"target_bot_id": "abc"}, {"target_bot_id": 1.5},
    {"target_bot_id": []}, {"target_account_id": "x"}, {"acknowledge_live_risk": "maybe"},
    {"acknowledge_live_risk": None}, {"acknowledge_live_risk": 2},
    {"target_bot_id": "x", "scope": "bogus", "acknowledge_live_risk": "z"},
    [], "text", 5,
])
def test_bot_sync_bad_body_is_422(pair, sync_bots, body):
    before = baseline(pair, BOT_TABLES, BOT_MASK)
    result = bot_sync(pair, USER, 1100, body).assert_same()
    assert result.rs.status == 422
    assert changed(before, result.rs_db, "trading.bots") == {}


@pytest.mark.covers(BOT_PATH)
def test_bot_sync_missing_or_null_body_is_422(pair, sync_bots):
    for body in (MISSING, None):
        result = pair.call(
            "POST", bot_url(1100), token=seed.token(USER), json_body=body, tables=BOT_TABLES,
            ignore_columns=BOT_MASK,
        ).assert_same()
        assert result.rs.status == 422


@pytest.mark.covers(BOT_PATH)
@pytest.mark.parametrize("user_id,bot_id,status", [
    (USER, 999999, 404),
    (USER, 999998, 404),
    (ADMIN, 1100, 404),                  # superuser has no ownership/manager access
    (OTHER, 1100, 403),                  # holds no bots:write
    (None, 1100, 401),
    (USER, 2 ** 40, 500),                # int4 overflow: unhandled 500 on both
])
def test_bot_sync_access(pair, sync_bots, user_id, bot_id, status):
    before = baseline(pair, BOT_TABLES, BOT_MASK)
    result = bot_sync(pair, user_id, bot_id).assert_same()
    assert result.rs.status == status
    assert changed(before, result.rs_db, "trading.bots") == {}


@pytest.mark.covers(BOT_PATH)
def test_bot_sync_bad_path_id(pair, sync_bots):
    assert bot_sync(pair, USER, "abc").assert_same().rs.status == 422
    assert bot_sync(pair, USER, "abc", {"scope": "bogus"}).assert_same().rs.status == 422


# ---------------------------------------------------------------------------
# Goals
# ---------------------------------------------------------------------------

GOAL_TABLES = [
    "reporting.report_goals", "reporting.expense_items", "reporting.goal_progress_snapshots",
    "reporting.report_schedule_goals", "reporting.report_schedules",
]
GOAL_MASK = [
    "reporting.report_goals.updated_at", "reporting.expense_items.updated_at", "reporting.expense_items.created_at",
]

GOAL_SYNCED = [
    "name", "target_type", "target_currency", "target_value", "target_balance_value", "target_profit_value",
    "income_period", "lookback_days", "time_horizon_months", "start_date", "target_date", "is_active",
    "expense_period", "tax_withholding_pct", "expense_sort_mode", "chart_horizon", "show_minimap",
    "minimap_threshold_days",
]
ITEM_SYNCED = [
    "category", "name", "amount", "frequency", "frequency_n", "frequency_anchor", "due_day", "due_month",
    "login_url", "amount_mode", "percent_of_income", "percent_basis", "is_active", "sort_order", "item_type",
    "savings_target_amount", "savings_target_date", "savings_is_recurring", "savings_recurrence_months",
    "assumed_growth_rate_pct",
]

GOAL_SRC = dict(
    name="Source goal", target_type="expenses", target_currency="USD", target_value=12345.0,
    target_balance_value=900.0, target_profit_value=450.0, income_period="monthly", lookback_days=30,
    time_horizon_months=24, start_date="2026-01-01 00:00:00", target_date="2028-01-01 00:00:00", is_active=True,
    expense_period="monthly", tax_withholding_pct=20.0, expense_sort_mode="custom", chart_horizon="365",
    show_minimap=False, minimap_threshold_days=45, achieved_at="2026-07-01 00:00:00",
)
GOAL_SIB = dict(
    name="Sibling goal", target_type="expenses", target_currency="BTC", target_value=999.0,
    target_balance_value=None, target_profit_value=None, income_period=None, lookback_days=None,
    time_horizon_months=12, start_date="2026-06-01 00:00:00", target_date="2027-06-01 00:00:00", is_active=False,
    expense_period="yearly", tax_withholding_pct=0.0, expense_sort_mode="amount_asc", chart_horizon="auto",
    show_minimap=True, minimap_threshold_days=90, achieved_at="2026-08-15 00:00:00",
)
BALANCE_SRC = {**GOAL_SRC, "target_type": "balance", "target_value": 5000.0, "expense_period": None}
BALANCE_SIB = {**GOAL_SIB, "target_type": "balance", "target_value": 5.0, "expense_period": None}

GEXP, GBAL, GLIVE, GNULL, GMGR, GSHADOW, GNOMEM, GNOACC, GSRCSHADOW = (
    "sg-exp", "sg-bal", "sg-live", "sg-null", "sg-mgr", "sg-shadow", "sg-nomem", "sg-noacc", "sg-srcshadow",
)
GX, GNA, GBOGUS = "sg-x", "sg-na", "sg-bogus"


def _goal(goal_id, user_id, account_id, group, cfg=None, **over):
    row = dict(
        id=goal_id, user_id=user_id, account_id=account_id, link_group_id=group,
        **(GOAL_SIB if cfg is None else cfg), created_at="2026-08-01 10:00:00", updated_at=T0,
    )
    row.update(over)
    return insert("reporting.report_goals", **row)


ITEM_BASE = dict(
    category="Housing", name="Rent", amount=100.0, frequency="monthly", frequency_n=None, frequency_anchor=None,
    due_day=1, due_month=None, login_url="https://pay.example", amount_mode="fixed", percent_of_income=None,
    percent_basis=None, is_active=True, sort_order=1, item_type="expense", savings_target_amount=None,
    savings_target_date=None, savings_is_recurring=False, savings_recurrence_months=None,
    assumed_growth_rate_pct=None, savings_current_balance=50.0,
)


def _item(item_id, goal_id, user_id, group, **over):
    row = {**ITEM_BASE, "id": item_id, "goal_id": goal_id, "user_id": user_id, "link_group_id": group,
           "created_at": "2026-08-01 10:00:00", "updated_at": T0}
    row.update(over)
    return insert("reporting.expense_items", **row)


def _memberships_sql():
    return (
        "INSERT INTO auth.account_memberships (id, account_id, user_id, role, invited_by_user_id, "
        "joined_at, expires_at) VALUES "
        f"(50, {LIVE_USER}, {ADMIN}, 'manager', {USER}, '{T0}', NULL), "
        f"(51, {LIVE_USER_OLD}, {ADMIN}, 'shadow', {USER}, '{T0}', NULL);"
    )


TRUNCATE_REPORTING = (
    "TRUNCATE reporting.report_goals, reporting.report_schedules, reporting.expense_items, "
    "reporting.report_schedule_goals, reporting.goal_progress_snapshots RESTART IDENTITY CASCADE; "
)
# Rows created by a sync get ids from here on, so they are told apart from fixtures.
BUMP_SEQUENCES = (
    "SELECT setval('reporting.expense_items_id_seq', 1000); "
    "SELECT setval('reporting.report_schedule_goals_id_seq', 1000); "
)


def _goal_fixture_sql():
    ia, ib, ie = "ia", "ib", "ie"
    return (
        extra_accounts_sql() + TRUNCATE_REPORTING
        # Expenses group: source with every kind of item, siblings that drift on every axis.
        + _goal(1, ADMIN, PAPER_ADMIN, GEXP, cfg=GOAL_SRC)
        + _item(101, 1, ADMIN, ia, name="Rent", sort_order=1)
        + _item(102, 1, ADMIN, ib, name="Fuel", category="Transport", amount=50.0, frequency="weekly", sort_order=2,
                due_day=None, savings_current_balance=7.0)
        + _item(103, 1, ADMIN, None, name="Gym", amount=20.0, sort_order=3)
        + _item(104, 1, ADMIN, "", name="Misc", amount=5.0, sort_order=4)
        + _item(105, 1, ADMIN, "id", name="Old sub", amount=999.0, is_active=False, sort_order=5)
        + _item(106, 1, ADMIN, "is", name="Car fund", amount=0.0, item_type="savings_target",
                savings_target_amount=5000.0, savings_target_date="2027-01-01", savings_is_recurring=True,
                savings_recurrence_months=24, assumed_growth_rate_pct=4.5, sort_order=6, savings_current_balance=700.0)
        + _item(107, 1, ADMIN, "ip", name="Tithe", amount=0.0, amount_mode="percent_of_income",
                percent_of_income=10.0, percent_basis="pre_tax", sort_order=7)
        + _goal(2, ADMIN, A_PAPER1, GEXP)
        + _item(201, 2, ADMIN, ia, name="Rent", category="Old", amount=70.0, frequency="quarterly", sort_order=9,
                savings_current_balance=33.0)
        + _item(202, 2, ADMIN, ie, name="Gone", amount=500.0, sort_order=10)
        + _item(203, 2, ADMIN, None, name="Local", amount=11.0, sort_order=11)
        + _item(204, 2, ADMIN, ib, name="Fuel", category="Transport", amount=50.0, frequency="weekly", sort_order=2,
                due_day=None, savings_current_balance=9.0)       # already identical to the source's Fuel
        + _goal(3, ADMIN, A_PAPER2, GEXP)
        + _goal(4, ADMIN, A_PAPER2, GEXP, cfg=BALANCE_SIB)
        # Balance group: source is not an expenses goal, one sibling is (with an item of its own).
        + _goal(10, ADMIN, PAPER_ADMIN, GBAL, cfg=BALANCE_SRC)
        + _goal(11, ADMIN, A_PAPER1, GBAL, cfg=BALANCE_SIB)
        + _goal(12, ADMIN, A_PAPER2, GBAL, target_value=77.0)
        + _item(1201, 12, ADMIN, "iz", name="Sibling only", amount=77.0)
        # Live-risk groups.
        + _goal(20, ADMIN, PAPER_ADMIN, GLIVE, cfg=BALANCE_SRC)
        + _goal(21, ADMIN, PROP, GLIVE, cfg=BALANCE_SIB)
        + _goal(22, ADMIN, A_PAPER1, GLIVE, cfg=BALANCE_SIB)
        + _goal(23, ADMIN, PROP2, GLIVE, cfg=BALANCE_SIB)
        + _goal(24, ADMIN, PAPER_ADMIN, GNULL, cfg=BALANCE_SRC)
        + _goal(25, ADMIN, A_NULLFLAG, GNULL, cfg=BALANCE_SIB)
        # ADMIN manages USER's live account 1 and only observes account 3 (memberships below).
        + _goal(30, USER, LIVE_USER, GMGR, cfg=BALANCE_SRC) + _goal(31, USER, LIVE_USER, GMGR, cfg=BALANCE_SIB)
        + _goal(32, USER, LIVE_USER, GSHADOW, cfg=BALANCE_SRC)
        + _goal(33, USER, LIVE_USER_OLD, GSHADOW, cfg=BALANCE_SIB)
        + _goal(34, USER, LIVE_USER, GSHADOW, cfg=BALANCE_SIB)
        + _goal(35, USER, LIVE_USER, GNOMEM, cfg=BALANCE_SRC) + _goal(36, USER, U_PAPER1, GNOMEM, cfg=BALANCE_SIB)
        + _goal(37, USER, LIVE_USER, GNOACC, cfg=BALANCE_SRC) + _goal(38, USER, None, GNOACC, cfg=BALANCE_SIB)
        + _goal(40, USER, LIVE_USER_OLD, GSRCSHADOW, cfg=BALANCE_SRC)
        + _goal(41, USER, LIVE_USER, GSRCSHADOW, cfg=BALANCE_SIB)
        # Cross-owner: USER's goal in ADMIN's group, on an account ADMIN manages. Never a sibling.
        + _goal(50, ADMIN, PAPER_ADMIN, GX, cfg=GOAL_SRC) + _item(501, 50, ADMIN, "ix", name="X item", amount=10.0)
        + _goal(51, ADMIN, A_PAPER1, GX) + _item(511, 51, ADMIN, "ix", name="X item", amount=1.0)
        + _goal(52, USER, LIVE_USER, GX) + _item(521, 52, USER, "ix", name="X item", amount=2.0)
        # Unlinked, empty-string group, another user's goal, sibling without an account.
        + _goal(60, ADMIN, PAPER_ADMIN, None, cfg=BALANCE_SRC)
        + _goal(61, ADMIN, PAPER_ADMIN, "", cfg=BALANCE_SRC) + _goal(62, ADMIN, A_PAPER1, "", cfg=BALANCE_SIB)
        + _goal(70, OTHER, None, "sg-theirs", cfg=BALANCE_SRC)
        + _goal(81, ADMIN, PAPER_ADMIN, GNA, cfg=BALANCE_SRC) + _goal(80, ADMIN, None, GNA, cfg=BALANCE_SIB)
        # Atomicity: an item that cannot be normalised makes the recalculation raise after writes.
        + _goal(90, ADMIN, PAPER_ADMIN, GBOGUS, cfg=GOAL_SRC)
        + _item(901, 90, ADMIN, "ib1", name="Bad", frequency="bogus", sort_order=1)
        + _item(902, 90, ADMIN, None, name="Ungrouped", amount=3.0, sort_order=2)
        + _goal(91, ADMIN, A_PAPER1, GBOGUS) + _goal(92, ADMIN, A_PAPER2, GBOGUS)
        # Per-account state that must never move.
        + insert("reporting.goal_progress_snapshots", id=1, goal_id=2, user_id=ADMIN, snapshot_date=T0,
                 current_value=1.0, target_value=2.0, progress_pct=50.0, on_track=True, created_at=T0)
        + insert("reporting.goal_progress_snapshots", id=2, goal_id=1, user_id=ADMIN, snapshot_date=T0,
                 current_value=3.0, target_value=4.0, progress_pct=75.0, on_track=False, created_at=T0)
        + BUMP_SEQUENCES + _memberships_sql()
    )


@pytest.fixture
def sync_goals(pair, monkeypatch):
    reset = pair.reset

    def reset_with_sync_goals():
        reset()
        pgcluster.psql(_goal_fixture_sql(), pair.run_db)

    monkeypatch.setattr(pair, "reset", reset_with_sync_goals)


def goal_url(goal_id):
    return f"/api/reports/goals/{goal_id}/sync-to-linked"


def name_generated_groups(db, source_goal_id):
    """Source items without a group get a random 32-hex one. Rename each to ``gen:<item name>`` (in
    every row that carries it) so the two backends' snapshots stay comparable and the propagation
    of the generated group to the siblings stays visible."""
    items = db["reporting.expense_items"]
    generated = {
        r["link_group_id"]: f"gen:{r['name']}" for r in items
        if r["goal_id"] == source_goal_id and re.fullmatch(r"[0-9a-f]{32}", r["link_group_id"] or "")
    }
    for row in items:
        row["link_group_id"] = generated.get(row["link_group_id"], row["link_group_id"])
    db["reporting.expense_items"] = sorted(items, key=lambda r: json.dumps(r, sort_keys=True, default=str))
    return db


class GoalSync:
    """pair.call whose snapshots go through name_generated_groups before the comparison."""

    def __init__(self, pair, user_id, goal_id, body):
        self.call = lambda: sync_call(
            pair, user_id, goal_url(goal_id), {} if body is None else body, GOAL_TABLES, GOAL_MASK,
        )
        self.goal_id = goal_id

    def assert_same(self):
        result = self.call()
        name_generated_groups(result.py_db, self.goal_id)
        name_generated_groups(result.rs_db, self.goal_id)
        return result.assert_same()


def goal_sync(pair, user_id, goal_id, body=None, **kw):
    if kw:
        return sync_call(pair, user_id, goal_url(goal_id), {} if body is None else body, GOAL_TABLES, GOAL_MASK, **kw)
    return GoalSync(pair, user_id, goal_id, body)


def goal_items(db, goal_id):
    return sorted((r for r in db["reporting.expense_items"] if r["goal_id"] == goal_id), key=lambda r: r["id"])


def item_by_name(db, goal_id, name):
    rows = [r for r in goal_items(db, goal_id) if r["name"] == name]
    assert len(rows) == 1, f"goal {goal_id} item {name!r}: {len(rows)} rows"
    return rows[0]


def assert_goal_touched_only(before, after, synced, allowed=GOAL_SYNCED):
    diff = changed(before, after, "reporting.report_goals")
    assert set(diff) <= set(synced), f"goals written outside the synced set: {diff}"
    for goal_id, cols in diff.items():
        assert set(cols) <= set(allowed), f"goal {goal_id} changed non-config columns {cols}"
    for table in ("reporting.goal_progress_snapshots", "reporting.report_schedule_goals", "reporting.report_schedules"):
        assert changed(before, after, table) == {}, table


EXP_TOTAL = 341.67        # Rent 100 + Fuel 50/week (216.67/mo) + Gym 20 + Misc 5 + savings 0, monthly
EXP_TOTAL_WITH_LOCAL = 352.67
EXP_TOTAL_YEARLY, EXP_TOTAL_WITH_LOCAL_YEARLY = 4100.0, 4232.0   # the same totals in the siblings' own yearly period


@pytest.mark.covers(GOAL_PATH)
def test_goal_sync_all_copies_definition_and_reconciles_items(pair, sync_goals):
    before = baseline(pair, GOAL_TABLES, GOAL_MASK)
    result = goal_sync(pair, ADMIN, 1).assert_same()
    assert result.rs.status == 200
    assert result.rs.json["synced_goal_ids"] == [2, 3, 4]
    assert result.rs.json["id"] == 1 and result.rs.json["link_group_id"] == GEXP
    assert result.rs.json["expense_item_count"] == 0 and result.rs.json["target_value"] == 12345.0
    assert result.rs.json["linked_account_ids"] == sorted({PAPER_ADMIN, A_PAPER1, A_PAPER2})
    db = result.rs_db
    goals = rows_by_id(db, "reporting.report_goals")
    for sibling in (2, 3, 4):
        for col in GOAL_SYNCED:
            if col == "target_value":
                continue
            assert goals[sibling][col] == goals[1][col], f"goal {sibling}.{col}"
    # The derived target is recomputed from the sibling's FINAL items, never copied.
    assert goals[2]["target_value"] == pytest.approx(EXP_TOTAL_WITH_LOCAL)
    assert goals[3]["target_value"] == pytest.approx(EXP_TOTAL)
    assert goals[4]["target_value"] == pytest.approx(EXP_TOTAL)
    assert_goal_touched_only(before, db, {2, 3, 4})
    # Per-account state is never touched.
    for sibling in (2, 3, 4):
        assert goals[sibling]["achieved_at"] == "2026-08-15T00:00:00"
        assert goals[sibling]["account_id"] == rows_by_id(before, "reporting.report_goals")[sibling]["account_id"]


@pytest.mark.covers(GOAL_PATH)
def test_goal_sync_all_items_are_matched_by_group_and_balances_kept(pair, sync_goals):
    result = goal_sync(pair, ADMIN, 1).assert_same()
    db = result.rs_db
    names = sorted(r["name"] for r in goal_items(db, 2))
    assert names == sorted(["Rent", "Fuel", "Gym", "Misc", "Old sub", "Car fund", "Tithe", "Local"])
    # Matched and already identical: untouched, balance included.
    fuel_kept = item_by_name(db, 2, "Fuel")
    assert fuel_kept["id"] == 204 and fuel_kept["savings_current_balance"] == 9.0
    # Matched in place: same row id, config from the source, saved-so-far balance kept.
    rent = item_by_name(db, 2, "Rent")
    assert rent["id"] == 201 and rent["amount"] == 100.0 and rent["category"] == "Housing"
    assert rent["frequency"] == "monthly" and rent["sort_order"] == 1
    assert rent["savings_current_balance"] == 33.0
    # Created: ids from the sequence, zero balance, owner of the sibling goal, source group.
    fuel = item_by_name(db, 3, "Fuel")
    assert fuel["id"] > 1000 and fuel["savings_current_balance"] == 0.0 and fuel["user_id"] == ADMIN
    assert fuel["link_group_id"] == "ib" and fuel["frequency"] == "weekly" and fuel["amount"] == 50.0
    savings = item_by_name(db, 3, "Car fund")
    assert savings["item_type"] == "savings_target" and savings["savings_target_amount"] == 5000.0
    assert savings["savings_target_date"] == "2027-01-01" and savings["savings_is_recurring"] is True
    assert savings["savings_recurrence_months"] == 24 and savings["assumed_growth_rate_pct"] == 4.5
    assert savings["savings_current_balance"] == 0.0
    assert item_by_name(db, 3, "Old sub")["is_active"] is False
    tithe = item_by_name(db, 3, "Tithe")
    assert tithe["amount_mode"] == "percent_of_income" and tithe["percent_of_income"] == 10.0
    # Removed on the source: deleted. Local-only (no group): untouched.
    assert not [r for r in goal_items(db, 2) if r["name"] == "Gone"]
    local = item_by_name(db, 2, "Local")
    assert local["id"] == 203 and local["link_group_id"] is None and local["amount"] == 11.0
    # Source items lacking a group were assigned one, and the siblings carry the same group.
    source = {r["name"]: r for r in goal_items(db, 1)}
    for name in ("Gym", "Misc"):
        assert source[name]["link_group_id"] == f"gen:{name}", name       # a fresh 32-hex group, renamed
        for sibling in (2, 3, 4):
            assert item_by_name(db, sibling, name)["link_group_id"] == source[name]["link_group_id"]
    # The source's own item config and balances are untouched.
    assert source["Rent"]["savings_current_balance"] == 50.0 and source["Car fund"]["savings_current_balance"] == 700.0


@pytest.mark.covers(GOAL_PATH)
def test_goal_sync_definition_scope_leaves_items_alone(pair, sync_goals):
    before = baseline(pair, GOAL_TABLES, GOAL_MASK)
    result = goal_sync(pair, ADMIN, 1, {"scope": "definition"}).assert_same()
    assert result.rs.status == 200 and result.rs.json["synced_goal_ids"] == [2, 3, 4]
    assert changed(before, result.rs_db, "reporting.expense_items") == {}
    assert_goal_touched_only(before, result.rs_db, {2, 3, 4})
    goals = rows_by_id(result.rs_db, "reporting.report_goals")
    assert goals[2]["name"] == "Source goal" and goals[4]["target_type"] == "expenses"
    # Siblings with no active items fall back to the source's target; goal 2 recalculates its own.
    assert goals[3]["target_value"] == 12345.0 and goals[4]["target_value"] == 12345.0
    assert goals[2]["target_value"] != 12345.0


@pytest.mark.covers(GOAL_PATH)
def test_goal_sync_items_scope_leaves_definition_alone(pair, sync_goals):
    before = baseline(pair, GOAL_TABLES, GOAL_MASK)
    result = goal_sync(pair, ADMIN, 1, {"scope": "items"}).assert_same()
    assert result.rs.status == 200 and result.rs.json["synced_goal_ids"] == [2, 3, 4]
    goals, old = rows_by_id(result.rs_db, "reporting.report_goals"), rows_by_id(before, "reporting.report_goals")
    for sibling in (2, 3, 4):
        for col in GOAL_SYNCED:
            if col != "target_value":
                assert goals[sibling][col] == old[sibling][col], f"goal {sibling}.{col}"
    # Recalculated with the sibling's own period (yearly); never for a non-expenses sibling.
    assert goals[2]["target_value"] == pytest.approx(EXP_TOTAL_WITH_LOCAL_YEARLY)
    assert goals[3]["target_value"] == pytest.approx(EXP_TOTAL_YEARLY)
    assert goals[4]["target_value"] == 5.0 and goals[4]["target_type"] == "balance"
    assert len(goal_items(result.rs_db, 4)) == 7
    # No definition write: only the rows whose derived target actually moved are written.
    assert bumped_by(pair, ADMIN, goal_url(1), {"scope": "items"}, GOAL_TABLES, "reporting.report_goals") == {2, 3}


@pytest.mark.covers(GOAL_PATH)
def test_goal_sync_recalculates_from_final_items_not_from_before_the_writes(pair, sync_goals):
    """Python bug fixed with this port: the recalculation used to run before the item writes were
    flushed, so created items were missed and deleted items still counted (goal 2: 611, not 352.67)."""
    result = goal_sync(pair, ADMIN, 1, {"target_goal_ids": [2]}).assert_same()
    assert rows_by_id(result.rs_db, "reporting.report_goals")[2]["target_value"] == pytest.approx(EXP_TOTAL_WITH_LOCAL)


@pytest.mark.covers(GOAL_PATH)
def test_goal_sync_non_expenses_source_copies_target_value_and_ignores_items(pair, sync_goals):
    before = baseline(pair, GOAL_TABLES, GOAL_MASK)
    result = goal_sync(pair, ADMIN, 10).assert_same()
    assert result.rs.json["synced_goal_ids"] == [11, 12]
    goals = rows_by_id(result.rs_db, "reporting.report_goals")
    for sibling in (11, 12):
        for col in GOAL_SYNCED:
            assert goals[sibling][col] == goals[10][col], f"goal {sibling}.{col}"
    assert goals[12]["target_type"] == "balance" and goals[12]["target_value"] == 5000.0
    assert changed(before, result.rs_db, "reporting.expense_items") == {}
    assert_goal_touched_only(before, result.rs_db, {11, 12})


@pytest.mark.covers(GOAL_PATH)
def test_goal_sync_writes_only_the_synced_goals_and_items(pair, sync_goals):
    g, i = "reporting.report_goals", "reporting.expense_items"
    assert bumped_by(pair, ADMIN, goal_url(1), {}, GOAL_TABLES, g) == {2, 3, 4}
    assert bumped_by(pair, ADMIN, goal_url(1), {"target_goal_ids": [3]}, GOAL_TABLES, g) == {3}
    assert bumped_by(pair, ADMIN, goal_url(1), {"scope": "definition"}, GOAL_TABLES, i) == set()
    # Source items that needed a group are written; matched sibling items only when they differ.
    written = bumped_by(pair, ADMIN, goal_url(1), {"target_goal_ids": [2]}, GOAL_TABLES, i)
    assert {103, 104, 201} <= written and not ({101, 102, 105, 106, 107, 202, 203, 204} & written)
    assert bumped_by(pair, ADMIN, goal_url(10), {}, GOAL_TABLES, g) == {11, 12}


@pytest.mark.covers(GOAL_PATH)
def test_goal_sync_target_goal_ids_narrow_dedupe_and_keep_request_order(pair, sync_goals):
    before = baseline(pair, GOAL_TABLES, GOAL_MASK)
    result = goal_sync(pair, ADMIN, 1, {"target_goal_ids": [3, 2, 3]}).assert_same()
    assert result.rs.status == 200 and result.rs.json["synced_goal_ids"] == [2, 3]
    assert_goal_touched_only(before, result.rs_db, {2, 3})
    result = goal_sync(pair, ADMIN, 1, {"target_goal_ids": ["4"]}).assert_same()
    assert result.rs.json["synced_goal_ids"] == [4]


@pytest.mark.covers(GOAL_PATH)
def test_goal_sync_empty_target_list_is_a_successful_noop(pair, sync_goals):
    before = baseline(pair, GOAL_TABLES, GOAL_MASK)
    result = goal_sync(pair, ADMIN, 1, {"target_goal_ids": []}).assert_same()
    assert result.rs.status == 200 and result.rs.json["synced_goal_ids"] == []
    assert_goal_touched_only(before, result.rs_db, set())
    assert changed(before, result.rs_db, "reporting.expense_items") == {}


@pytest.mark.covers(GOAL_PATH)
@pytest.mark.parametrize("ids,unknown", [
    ([999999], "[999999]"),
    ([1], "[1]"),                         # the source itself is not a sibling
    ([10], "[10]"),                       # a goal of another group
    ([2, 999999, 998, 999999], "[999999, 998]"),
])
def test_goal_sync_unknown_target_is_404_and_writes_nothing(pair, sync_goals, ids, unknown):
    before = baseline(pair, GOAL_TABLES, GOAL_MASK)
    result = goal_sync(pair, ADMIN, 1, {"target_goal_ids": ids}).assert_same()
    assert result.rs.status == 404
    assert result.rs.json["detail"] == f"Target goals not in this link group: {unknown}"
    assert changed(before, result.rs_db, "reporting.report_goals") == {}
    assert changed(before, result.rs_db, "reporting.expense_items") == {}


@pytest.mark.covers(GOAL_PATH)
def test_goal_sync_other_owners_goal_cannot_be_targeted(pair, sync_goals):
    before = baseline(pair, GOAL_TABLES, GOAL_MASK)
    result = goal_sync(pair, ADMIN, 50, {"target_goal_ids": [52]}).assert_same()
    assert result.rs.status == 404
    assert result.rs.json["detail"] == "Target goals not in this link group: [52]"
    assert changed(before, result.rs_db, "reporting.report_goals") == {}
    assert changed(before, result.rs_db, "reporting.expense_items") == {}


@pytest.mark.covers(GOAL_PATH)
def test_goal_sync_live_account_requires_acknowledgement(pair, sync_goals):
    before = baseline(pair, GOAL_TABLES, GOAL_MASK)
    result = goal_sync(pair, ADMIN, 20).assert_same()
    assert result.rs.status == 400
    assert result.rs.json["detail"] == (
        "Target includes non-paper (live) account(s) (Admin Prop, Admin Prop 2). Pass acknowledge_live_risk=true "
        "to confirm you understand this affects live configuration."
    )
    for body in ({"acknowledge_live_risk": False}, {"target_goal_ids": [21]}, {"target_goal_ids": [22, 23]}):
        assert goal_sync(pair, ADMIN, 20, body).assert_same().rs.status == 400
    assert changed(before, result.rs_db, "reporting.report_goals") == {}
    # A NULL paper flag is live too.
    result = goal_sync(pair, ADMIN, 24).assert_same()
    assert result.rs.status == 400 and "(Unflagged A)" in result.rs.json["detail"]


@pytest.mark.covers(GOAL_PATH)
@pytest.mark.parametrize("body,synced", [
    ({"acknowledge_live_risk": True}, [21, 22, 23]),
    ({"acknowledge_live_risk": True, "target_goal_ids": [21]}, [21]),
    ({"target_goal_ids": [22]}, [22]),                         # paper target: no ack
    ({"acknowledge_live_risk": "true", "target_goal_ids": [23, 22]}, [22, 23]),
])
def test_goal_sync_live_acknowledged_or_paper_only(pair, sync_goals, body, synced):
    before = baseline(pair, GOAL_TABLES, GOAL_MASK)
    result = goal_sync(pair, ADMIN, 20, body).assert_same()
    assert result.rs.status == 200 and result.rs.json["synced_goal_ids"] == synced
    assert_goal_touched_only(before, result.rs_db, set(synced))


@pytest.mark.covers(GOAL_PATH)
def test_goal_sync_null_flag_account_acknowledged(pair, sync_goals):
    result = goal_sync(pair, ADMIN, 24, {"acknowledge_live_risk": True}).assert_same()
    assert result.rs.status == 200 and result.rs.json["synced_goal_ids"] == [25]


@pytest.mark.covers(GOAL_PATH)
def test_goal_sync_manager_syncs_the_owners_group_with_acknowledgement(pair, sync_goals):
    before = baseline(pair, GOAL_TABLES, GOAL_MASK)
    assert goal_sync(pair, ADMIN, 30).assert_same().rs.status == 400
    result = goal_sync(pair, ADMIN, 30, {"acknowledge_live_risk": True}).assert_same()
    assert result.rs.status == 200 and result.rs.json["synced_goal_ids"] == [31]
    assert_goal_touched_only(before, result.rs_db, {31})


@pytest.mark.covers(GOAL_PATH)
@pytest.mark.parametrize("goal_id,body", [
    (32, {}),                                      # sibling on an observer-only account
    (35, {}),                                      # sibling on an account with no membership
    (37, {}),                                      # sibling without an account
    (32, {"target_goal_ids": [33]}),
    (35, {"target_goal_ids": [36]}),
    (37, {"target_goal_ids": [38]}),
])
@pytest.mark.parametrize("ack", [True, False])
def test_goal_sync_sibling_the_caller_cannot_write_refuses_the_whole_request(
    pair, sync_goals, goal_id, body, ack,
):
    """403 comes before the live-risk check: the same refusal with and without the acknowledgement."""
    before = baseline(pair, GOAL_TABLES, GOAL_MASK)
    result = goal_sync(pair, ADMIN, goal_id, {**body, "acknowledge_live_risk": ack}).assert_same()
    assert result.rs.status == 403 and result.rs.json["detail"] == "Insufficient access to modify this goal"
    assert changed(before, result.rs_db, "reporting.report_goals") == {}


@pytest.mark.covers(GOAL_PATH)
def test_goal_sync_can_target_only_the_writable_siblings(pair, sync_goals):
    before = baseline(pair, GOAL_TABLES, GOAL_MASK)
    result = goal_sync(pair, ADMIN, 32, {"target_goal_ids": [34], "acknowledge_live_risk": True}).assert_same()
    assert result.rs.status == 200 and result.rs.json["synced_goal_ids"] == [34]
    assert_goal_touched_only(before, result.rs_db, {34})


@pytest.mark.covers(GOAL_PATH)
def test_goal_sync_source_on_an_observer_account_is_403(pair, sync_goals):
    result = goal_sync(pair, ADMIN, 40, {"acknowledge_live_risk": True}).assert_same()
    assert result.rs.status == 403 and result.rs.json["detail"] == "Insufficient access to modify this goal"


@pytest.mark.covers(GOAL_PATH)
def test_goal_sync_never_writes_another_owners_goal_or_items(pair, sync_goals):
    before = baseline(pair, GOAL_TABLES, GOAL_MASK)
    result = goal_sync(pair, ADMIN, 50).assert_same()
    assert result.rs.status == 200 and result.rs.json["synced_goal_ids"] == [51]
    diff_goals = changed(before, result.rs_db, "reporting.report_goals")
    assert set(diff_goals) == {51}
    assert rows_by_id(result.rs_db, "reporting.report_goals")[52] == rows_by_id(before, "reporting.report_goals")[52]
    items_before = rows_by_id(before, "reporting.expense_items")
    items_after = rows_by_id(result.rs_db, "reporting.expense_items")
    assert items_after[521] == items_before[521]            # USER's item with the very same group
    assert items_after[511]["amount"] == 10.0                # the same-owner sibling was synced


@pytest.mark.covers(GOAL_PATH)
@pytest.mark.parametrize("goal_id", [60, 61])
def test_goal_sync_not_linked_is_400(pair, sync_goals, goal_id):
    result = goal_sync(pair, ADMIN, goal_id).assert_same()
    assert result.rs.status == 400 and result.rs.json["detail"] == "Goal is not linked to any group"


@pytest.mark.covers(GOAL_PATH)
def test_goal_sync_sibling_without_account_is_synced(pair, sync_goals):
    before = baseline(pair, GOAL_TABLES, GOAL_MASK)
    result = goal_sync(pair, ADMIN, 81).assert_same()
    assert result.rs.json["synced_goal_ids"] == [80]
    assert result.rs.json["linked_account_ids"] == [PAPER_ADMIN]
    assert_goal_touched_only(before, result.rs_db, {80})


@pytest.mark.covers(GOAL_PATH)
def test_goal_sync_unprocessable_item_rolls_everything_back(pair, sync_goals):
    """An item whose frequency cannot be normalised fails the recalculation after the group
    assignment and the item inserts were written: one transaction, nothing survives."""
    before = baseline(pair, GOAL_TABLES, GOAL_MASK)
    result = goal_sync(pair, ADMIN, 90).assert_same()
    assert result.rs.status == 500
    for table in GOAL_TABLES:
        assert result.rs_db[table] == before[table], table


@pytest.mark.covers(GOAL_PATH)
@pytest.mark.parametrize("body", [
    {"scope": "bogus"}, {"scope": 5}, {"scope": None}, {"target_goal_ids": "5"}, {"target_goal_ids": [1, "x"]},
    {"target_goal_ids": [1.5]}, {"target_goal_ids": 5}, {"acknowledge_live_risk": "maybe"},
    {"acknowledge_live_risk": None}, {"target_goal_ids": ["a"], "scope": "bogus", "acknowledge_live_risk": "z"},
    [], "text", 5,
])
def test_goal_sync_bad_body_is_422(pair, sync_goals, body):
    before = baseline(pair, GOAL_TABLES, GOAL_MASK)
    result = goal_sync(pair, ADMIN, 1, body).assert_same()
    assert result.rs.status == 422
    assert changed(before, result.rs_db, "reporting.report_goals") == {}


@pytest.mark.covers(GOAL_PATH)
def test_goal_sync_body_defaults_and_null_ids(pair, sync_goals):
    for body in ({}, {"scope": "all", "target_goal_ids": None, "acknowledge_live_risk": False}):
        result = goal_sync(pair, ADMIN, 10, body).assert_same()
        assert result.rs.status == 200 and result.rs.json["synced_goal_ids"] == [11, 12]
    for body in (MISSING, None):
        result = pair.call(
            "POST", goal_url(10), token=seed.token(ADMIN), json_body=body, tables=GOAL_TABLES,
            ignore_columns=GOAL_MASK,
        ).assert_same()
        assert result.rs.status == 422


@pytest.mark.covers(GOAL_PATH)
@pytest.mark.parametrize("user_id,goal_id,status", [
    (ADMIN, 999999, 404),
    (ADMIN, 70, 404),                 # another user's goal with no shared account: invisible
    (USER, 30, 403),                  # reports:read only: refused before any lookup
    (OTHER, 1, 403),                  # no reports permissions at all
    (None, 1, 401),
    (ADMIN, 2 ** 40, 500),
])
def test_goal_sync_access(pair, sync_goals, user_id, goal_id, status):
    before = baseline(pair, GOAL_TABLES, GOAL_MASK)
    result = goal_sync(pair, user_id, goal_id).assert_same()
    assert result.rs.status == status
    assert changed(before, result.rs_db, "reporting.report_goals") == {}
    assert changed(before, result.rs_db, "reporting.expense_items") == {}


@pytest.mark.covers(GOAL_PATH)
def test_goal_sync_bad_path_id(pair, sync_goals):
    assert goal_sync(pair, ADMIN, "abc").assert_same().rs.status == 422
    assert goal_sync(pair, ADMIN, "abc", {"scope": "bogus"}).assert_same().rs.status == 422


# ---------------------------------------------------------------------------
# Schedules
# ---------------------------------------------------------------------------

SCHED_TABLES = [
    "reporting.report_schedules", "reporting.report_schedule_goals", "reporting.report_goals",
    # JSON NULL vs SQL NULL is invisible to row_to_json; pin it through json_typeof.
    "(SELECT id, json_typeof(recipients) AS rec_type FROM reporting.report_schedules)",
]
SCHED_MASK = ["reporting.report_schedules.updated_at", "reporting.report_goals.updated_at"]

SCHED_SYNCED = [
    "name", "periodicity", "schedule_type", "schedule_days", "quarter_start_month", "period_window", "lookback_value",
    "lookback_unit", "force_standard_days", "show_expense_lookahead", "is_enabled", "ai_provider",
    "ai_provider_fallback", "generate_ai_summary", "chart_horizon", "chart_lookahead_multiplier",
    "show_minimap", "retention_count", "retention_days", "recipients",
]

SCHED_SRC = dict(
    name="Source sched", periodicity="monthly", schedule_type="monthly", schedule_days="[1, 15]",
    quarter_start_month=2, period_window="lookback", lookback_value=14, lookback_unit="days",
    force_standard_days="[1, 2]", show_expense_lookahead=False, is_enabled=True,
    recipients=[{"email": "a@x.test", "color_scheme": "light"}, "b@x.test"], ai_provider="gemini",
    ai_provider_fallback=True, generate_ai_summary=False, last_run_at="2026-08-30 06:00:00",
    next_run_at="2026-09-15 06:00:00", chart_horizon="90", chart_lookahead_multiplier=2.5, show_minimap=False,
    retention_count=5, retention_days=30,
)
SCHED_SIB = dict(
    name="Old sched", periodicity="daily", schedule_type="daily", schedule_days=None, quarter_start_month=None,
    period_window="full_prior", lookback_value=None, lookback_unit=None, force_standard_days=None,
    show_expense_lookahead=True, is_enabled=False, recipients=[{"email": "old@x.test", "color_scheme": "dark"}],
    ai_provider="claude", ai_provider_fallback=False, generate_ai_summary=True,
    last_run_at="2026-08-01 06:00:00", next_run_at="2026-09-02 06:00:00", chart_horizon="auto",
    chart_lookahead_multiplier=1.0, show_minimap=True, retention_count=None, retention_days=None,
)

SMAIN, SNOGOALS, SLIVE, SNULL, SMGR, SSHADOW, SNOMEM, SNOACC, SX, SNA = (
    "ss-main", "ss-nogoals", "ss-live", "ss-null", "ss-mgr", "ss-shadow", "ss-nomem", "ss-noacc", "ss-x", "ss-na",
)
SNULLREC = "ss-nullrec"
SQ = "ss-quarterly"


def _sched(sched_id, user_id, account_id, group, cfg=None, **over):
    row = dict(
        id=sched_id, user_id=user_id, account_id=account_id, link_group_id=group,
        **(SCHED_SIB if cfg is None else cfg), created_at="2026-08-01 10:00:00", updated_at=T0,
    )
    row.update(over)
    return insert("reporting.report_schedules", **row)


def _link(schedule_id, goal_id):
    return insert("reporting.report_schedule_goals", schedule_id=schedule_id, goal_id=goal_id)


def _sgoal(goal_id, user_id, account_id, group):
    return _goal(goal_id, user_id, account_id, group, cfg=BALANCE_SIB)


def _sched_fixture_sql():
    return (
        extra_accounts_sql() + TRUNCATE_REPORTING
        # Goals the schedules link to. A goal's link group is what ties a sibling's goal to the source's.
        + _sgoal(1, ADMIN, PAPER_ADMIN, "gA") + _sgoal(2, ADMIN, PAPER_ADMIN, "gB")
        + _sgoal(3, ADMIN, PAPER_ADMIN, None)
        + _sgoal(4, ADMIN, A_PAPER1, "gA") + _sgoal(5, ADMIN, A_PAPER1, "gB") + _sgoal(6, ADMIN, A_PAPER1, "gC")
        + _sgoal(7, ADMIN, A_PAPER1, None) + _sgoal(8, ADMIN, A_PAPER1, "gE")
        + _sgoal(9, USER, A_PAPER1, "gA")             # another owner's goal on ADMIN's account: never linked
        + _sgoal(10, ADMIN, A_PAPER2, "gA") + _sgoal(11, ADMIN, A_PAPER2, "gC")
        + _sgoal(12, ADMIN, A_PAPER1, "")             # empty group string: no group
        + _sgoal(13, USER, A_PAPER2, "gC")            # another owner's goal on ADMIN's account 74, linked in error
        + _sgoal(14, ADMIN, None, "gA")               # an account-less goal of the group: no sibling account matches it
        # Main group: source with grouped, ungrouped goals; siblings with their own links.
        + _sched(1, ADMIN, PAPER_ADMIN, SMAIN, cfg=SCHED_SRC)
        + _sched(2, ADMIN, A_PAPER1, SMAIN) + _sched(3, ADMIN, A_PAPER2, SMAIN) + _sched(4, ADMIN, None, SMAIN)
        + _link(1, 1) + _link(1, 2) + _link(1, 3)
        + _link(2, 4) + _link(2, 6) + _link(2, 7) + _link(2, 12)
        + _link(3, 11) + _link(3, 6) + _link(3, 13)   # 6: gC goal of ANOTHER account; 13: another owner's gC goal
        # Source without recipients: the siblings' recipients become JSON null.
        + _sched(100, ADMIN, PAPER_ADMIN, SNULLREC, cfg={**SCHED_SRC, "recipients": None})
        + _sched(101, ADMIN, A_PAPER1, SNULLREC)
        # Source linked only to a goal without a group: every grouped sibling link goes.
        + _sched(50, ADMIN, PAPER_ADMIN, SNOGOALS, cfg=SCHED_SRC) + _link(50, 3)
        + _sched(51, ADMIN, A_PAPER1, SNOGOALS) + _link(51, 4) + _link(51, 7) + _link(51, 12)
        # Quarterly source: next_run_at is recomputed from the copied quarter start month.
        + _sched(55, ADMIN, PAPER_ADMIN, SQ, cfg={**SCHED_SRC, "schedule_type": "quarterly",
                                                  "schedule_days": "[10]", "quarter_start_month": 3})
        + _sched(56, ADMIN, A_PAPER1, SQ)
        # Live-risk groups.
        + _sched(10, ADMIN, PAPER_ADMIN, SLIVE, cfg=SCHED_SRC) + _sched(11, ADMIN, PROP, SLIVE)
        + _sched(12, ADMIN, A_PAPER1, SLIVE) + _sched(13, ADMIN, PROP2, SLIVE)
        + _sched(14, ADMIN, PAPER_ADMIN, SNULL, cfg=SCHED_SRC) + _sched(15, ADMIN, A_NULLFLAG, SNULL)
        # ADMIN manages USER's live account 1 and only observes account 3.
        + _sched(20, USER, LIVE_USER, SMGR, cfg=SCHED_SRC) + _sched(21, USER, LIVE_USER, SMGR)
        + _sched(22, USER, LIVE_USER, SSHADOW, cfg=SCHED_SRC) + _sched(23, USER, LIVE_USER_OLD, SSHADOW)
        + _sched(24, USER, LIVE_USER, SSHADOW)
        + _sched(25, USER, LIVE_USER, SNOMEM, cfg=SCHED_SRC) + _sched(26, USER, U_PAPER1, SNOMEM)
        + _sched(27, USER, LIVE_USER, SNOACC, cfg=SCHED_SRC) + _sched(28, USER, None, SNOACC)
        + _sched(29, USER, LIVE_USER_OLD, "ss-srcshadow", cfg=SCHED_SRC) + _sched(30, USER, LIVE_USER, "ss-srcshadow")
        # Cross-owner: USER's schedule in ADMIN's group, on an account ADMIN manages.
        + _sched(60, ADMIN, PAPER_ADMIN, SX, cfg=SCHED_SRC) + _sched(61, ADMIN, A_PAPER1, SX)
        + _sched(62, USER, LIVE_USER, SX)
        + _sched(70, ADMIN, PAPER_ADMIN, SNA, cfg=SCHED_SRC) + _sched(71, ADMIN, None, SNA) + _link(71, 4)
        # Unlinked, empty group string, another user's schedule.
        + _sched(80, ADMIN, PAPER_ADMIN, None, cfg=SCHED_SRC)
        + _sched(81, ADMIN, PAPER_ADMIN, "", cfg=SCHED_SRC) + _sched(82, ADMIN, A_PAPER1, "")
        + _sched(83, OTHER, None, "ss-theirs", cfg=SCHED_SRC)
        # Atomicity: an unparsable quarterly month makes the next-run computation fail on the second
        # sibling after the first one was fully written.
        + _sched(90, ADMIN, PAPER_ADMIN, "ss-bad", cfg={**SCHED_SRC, "schedule_type": "yearly",
                                                        "schedule_days": "[13, 1]"})
        + _sched(91, ADMIN, A_PAPER1, "ss-bad") + _sched(92, ADMIN, A_PAPER2, "ss-bad")
        + BUMP_SEQUENCES + _memberships_sql()
    )


@pytest.fixture
def sync_scheds(pair, monkeypatch):
    reset = pair.reset

    def reset_with_sync_scheds():
        reset()
        pgcluster.psql(_sched_fixture_sql(), pair.run_db)

    monkeypatch.setattr(pair, "reset", reset_with_sync_scheds)


def sched_url(schedule_id):
    return f"/api/reports/schedules/{schedule_id}/sync-to-linked"


def sched_sync(pair, user_id, schedule_id, body=None, **kw):
    return sync_call(
        pair, user_id, sched_url(schedule_id), {} if body is None else body, SCHED_TABLES, SCHED_MASK,
        unordered={"goal_ids"}, **kw,
    )


def links_of(db):
    out = {}
    for row in db["reporting.report_schedule_goals"]:
        out.setdefault(row["schedule_id"], set()).add(row["goal_id"])
    return out


def assert_sched_touched_only(before, after, synced, allowed=SCHED_SYNCED + ["next_run_at"]):
    diff = changed(before, after, "reporting.report_schedules")
    assert set(diff) <= set(synced), f"schedules written outside the synced set: {diff}"
    for sched_id, cols in diff.items():
        assert set(cols) <= set(allowed), f"schedule {sched_id} changed non-config columns {cols}"
    assert changed(before, after, "reporting.report_goals") == {}


@pytest.mark.covers(SCHED_PATH)
def test_schedule_sync_all_copies_definition_recomputes_next_run_and_links_goals(pair, sync_scheds):
    before = baseline(pair, SCHED_TABLES, SCHED_MASK)
    result = sched_sync(pair, ADMIN, 1).assert_same()
    assert result.rs.status == 200
    assert result.rs.json["synced_schedule_ids"] == [2, 3, 4]
    assert result.rs.json["id"] == 1 and result.rs.json["link_group_id"] == SMAIN
    assert sorted(result.rs.json["goal_ids"]) == [1, 2, 3]
    assert result.rs.json["linked_account_ids"] == sorted({PAPER_ADMIN, A_PAPER1, A_PAPER2})
    scheds = rows_by_id(result.rs_db, "reporting.report_schedules")
    old = rows_by_id(before, "reporting.report_schedules")
    for sibling in (2, 3, 4):
        for col in SCHED_SYNCED:
            assert scheds[sibling][col] == scheds[1][col], f"schedule {sibling}.{col}"
        # Run state: last_run_at stays, next_run_at is recomputed (06:00 on the 1st or 15th), never copied.
        assert scheds[sibling]["last_run_at"] == old[sibling]["last_run_at"]
        assert scheds[sibling]["next_run_at"] != old[sibling]["next_run_at"]
        assert scheds[sibling]["next_run_at"] != scheds[1]["next_run_at"]
        next_run = scheds[sibling]["next_run_at"]
        assert re.fullmatch(r"\d{4}-\d{2}-(01|15)T06:00:00", next_run), next_run
        assert scheds[sibling]["account_id"] == old[sibling]["account_id"]
        assert scheds[sibling]["created_at"] == old[sibling]["created_at"]
    assert scheds[1] == old[1]                                           # the source is never written
    assert_sched_touched_only(before, result.rs_db, {2, 3, 4})
    # Goal links follow the goal link groups, on the sibling's own account and owner.
    links = links_of(result.rs_db)
    assert links[2] == {4, 5, 7, 12}        # gA kept (no duplicate), gB added, gC dropped, ungrouped goals kept
    # gC link to its own account's goal dropped; links to gC goals of another account or another owner
    # kept; gA goal on its account added; there is no gB goal there.
    assert links[3] == {6, 10, 13}
    assert 4 not in links                   # an account-less sibling gets definition only
    assert 9 not in links[2] | links[3]     # another owner's goal with the same group is never linked
    assert links[1] == {1, 2, 3}


@pytest.mark.covers(SCHED_PATH)
def test_schedule_sync_source_without_recipients_makes_the_siblings_recipients_json_null(pair, sync_scheds):
    """SQLAlchemy stores a Python None in a JSON column as JSON null, never SQL NULL."""
    result = sched_sync(pair, ADMIN, 100).assert_same()
    assert result.rs.status == 200 and result.rs.json["synced_schedule_ids"] == [101]
    types = rows_by_id(result.rs_db, SCHED_TABLES[3])
    assert types[101]["rec_type"] == "null" and types[100]["rec_type"] is None
    assert rows_by_id(result.rs_db, "reporting.report_schedules")[101]["recipients"] is None


@pytest.mark.covers(SCHED_PATH)
def test_schedule_sync_definition_scope_leaves_goal_links_alone(pair, sync_scheds):
    before = baseline(pair, SCHED_TABLES, SCHED_MASK)
    result = sched_sync(pair, ADMIN, 1, {"scope": "definition"}).assert_same()
    assert result.rs.status == 200 and result.rs.json["synced_schedule_ids"] == [2, 3, 4]
    assert changed(before, result.rs_db, "reporting.report_schedule_goals") == {}
    assert result.rs_db["reporting.report_schedule_goals"] == before["reporting.report_schedule_goals"]
    assert_sched_touched_only(before, result.rs_db, {2, 3, 4})
    assert rows_by_id(result.rs_db, "reporting.report_schedules")[2]["name"] == "Source sched"


@pytest.mark.covers(SCHED_PATH)
def test_schedule_sync_items_scope_syncs_goal_links_only(pair, sync_scheds):
    before = baseline(pair, SCHED_TABLES, SCHED_MASK)
    result = sched_sync(pair, ADMIN, 1, {"scope": "items"}).assert_same()
    assert result.rs.status == 200 and result.rs.json["synced_schedule_ids"] == [2, 3, 4]
    assert changed(before, result.rs_db, "reporting.report_schedules") == {}     # no definition, no run state
    links = links_of(result.rs_db)
    assert links[2] == {4, 5, 7, 12} and links[3] == {6, 10, 13}
    assert bumped_by(pair, ADMIN, sched_url(1), {"scope": "items"}, SCHED_TABLES, "reporting.report_schedules") == set()


@pytest.mark.covers(SCHED_PATH)
def test_schedule_sync_source_without_grouped_goals_drops_grouped_sibling_links(pair, sync_scheds):
    result = sched_sync(pair, ADMIN, 50).assert_same()
    assert result.rs.json["synced_schedule_ids"] == [51]
    assert links_of(result.rs_db)[51] == {7, 12}


@pytest.mark.covers(SCHED_PATH)
def test_schedule_sync_next_run_uses_the_copied_quarter_start(pair, sync_scheds):
    result = sched_sync(pair, ADMIN, 55, {"scope": "definition"}).assert_same()
    scheds = rows_by_id(result.rs_db, "reporting.report_schedules")
    assert scheds[56]["schedule_type"] == "quarterly" and scheds[56]["quarter_start_month"] == 3
    assert re.fullmatch(r"\d{4}-(03|06|09|12)-10T06:00:00", scheds[56]["next_run_at"]), scheds[56]["next_run_at"]


@pytest.mark.covers(SCHED_PATH)
def test_schedule_sync_writes_only_the_synced_schedules(pair, sync_scheds):
    t = "reporting.report_schedules"
    assert bumped_by(pair, ADMIN, sched_url(1), {}, SCHED_TABLES, t) == {2, 3, 4}
    assert bumped_by(pair, ADMIN, sched_url(1), {"target_schedule_ids": [3]}, SCHED_TABLES, t) == {3}
    both = {"scope": "definition", "target_schedule_ids": [4, 2]}
    assert bumped_by(pair, ADMIN, sched_url(1), both, SCHED_TABLES, t) == {2, 4}


@pytest.mark.covers(SCHED_PATH)
def test_schedule_sync_target_ids_narrow_dedupe_and_empty_list_is_a_noop(pair, sync_scheds):
    before = baseline(pair, SCHED_TABLES, SCHED_MASK)
    result = sched_sync(pair, ADMIN, 1, {"target_schedule_ids": [3, 2, 3]}).assert_same()
    assert result.rs.json["synced_schedule_ids"] == [2, 3]
    assert_sched_touched_only(before, result.rs_db, {2, 3})
    result = sched_sync(pair, ADMIN, 1, {"target_schedule_ids": ["2"]}).assert_same()
    assert result.rs.json["synced_schedule_ids"] == [2]
    result = sched_sync(pair, ADMIN, 1, {"target_schedule_ids": []}).assert_same()
    assert result.rs.status == 200 and result.rs.json["synced_schedule_ids"] == []
    assert result.rs_db == before


@pytest.mark.covers(SCHED_PATH)
@pytest.mark.parametrize("ids,unknown", [
    ([999999], "[999999]"),
    ([1], "[1]"),
    ([10], "[10]"),
    ([2, 999999, 998, 999999], "[999999, 998]"),
])
def test_schedule_sync_unknown_target_is_404_and_writes_nothing(pair, sync_scheds, ids, unknown):
    before = baseline(pair, SCHED_TABLES, SCHED_MASK)
    result = sched_sync(pair, ADMIN, 1, {"target_schedule_ids": ids}).assert_same()
    assert result.rs.status == 404
    assert result.rs.json["detail"] == f"Target schedules not in this link group: {unknown}"
    assert result.rs_db == before


@pytest.mark.covers(SCHED_PATH)
def test_schedule_sync_live_account_requires_acknowledgement(pair, sync_scheds):
    before = baseline(pair, SCHED_TABLES, SCHED_MASK)
    result = sched_sync(pair, ADMIN, 10).assert_same()
    assert result.rs.status == 400
    assert result.rs.json["detail"] == (
        "Target includes non-paper (live) account(s) (Admin Prop, Admin Prop 2). Pass acknowledge_live_risk=true "
        "to confirm you understand this affects live configuration."
    )
    for body in ({"acknowledge_live_risk": False}, {"target_schedule_ids": [11]}, {"target_schedule_ids": [12, 13]}):
        assert sched_sync(pair, ADMIN, 10, body).assert_same().rs.status == 400
    assert result.rs_db == before
    result = sched_sync(pair, ADMIN, 14).assert_same()
    assert result.rs.status == 400 and "(Unflagged A)" in result.rs.json["detail"]


@pytest.mark.covers(SCHED_PATH)
@pytest.mark.parametrize("body,synced", [
    ({"acknowledge_live_risk": True}, [11, 12, 13]),
    ({"acknowledge_live_risk": True, "target_schedule_ids": [11]}, [11]),
    ({"target_schedule_ids": [12]}, [12]),
    ({"acknowledge_live_risk": "true", "target_schedule_ids": [13, 12]}, [12, 13]),
])
def test_schedule_sync_live_acknowledged_or_paper_only(pair, sync_scheds, body, synced):
    before = baseline(pair, SCHED_TABLES, SCHED_MASK)
    result = sched_sync(pair, ADMIN, 10, body).assert_same()
    assert result.rs.status == 200 and result.rs.json["synced_schedule_ids"] == synced
    assert_sched_touched_only(before, result.rs_db, set(synced))


@pytest.mark.covers(SCHED_PATH)
def test_schedule_sync_null_flag_account_acknowledged(pair, sync_scheds):
    result = sched_sync(pair, ADMIN, 14, {"acknowledge_live_risk": True}).assert_same()
    assert result.rs.status == 200 and result.rs.json["synced_schedule_ids"] == [15]


@pytest.mark.covers(SCHED_PATH)
def test_schedule_sync_manager_syncs_the_owners_group_with_acknowledgement(pair, sync_scheds):
    before = baseline(pair, SCHED_TABLES, SCHED_MASK)
    assert sched_sync(pair, ADMIN, 20).assert_same().rs.status == 400
    result = sched_sync(pair, ADMIN, 20, {"acknowledge_live_risk": True}).assert_same()
    assert result.rs.status == 200 and result.rs.json["synced_schedule_ids"] == [21]
    assert_sched_touched_only(before, result.rs_db, {21})


@pytest.mark.covers(SCHED_PATH)
@pytest.mark.parametrize("sched_id,body", [
    (22, {}),                                   # sibling on an observer-only account
    (25, {}),                                   # sibling on an account with no membership
    (27, {}),                                   # sibling without an account
    (22, {"target_schedule_ids": [23]}),
    (25, {"target_schedule_ids": [26]}),
    (27, {"target_schedule_ids": [28]}),
    (29, {}),                                   # the source itself is on an observer-only account
])
@pytest.mark.parametrize("ack", [True, False])
def test_schedule_sync_schedule_the_caller_cannot_write_refuses_the_whole_request(
    pair, sync_scheds, sched_id, body, ack,
):
    before = baseline(pair, SCHED_TABLES, SCHED_MASK)
    result = sched_sync(pair, ADMIN, sched_id, {**body, "acknowledge_live_risk": ack}).assert_same()
    assert result.rs.status == 403 and result.rs.json["detail"] == "Insufficient access to schedule"
    assert result.rs_db == before


@pytest.mark.covers(SCHED_PATH)
def test_schedule_sync_can_target_only_the_writable_siblings(pair, sync_scheds):
    before = baseline(pair, SCHED_TABLES, SCHED_MASK)
    result = sched_sync(pair, ADMIN, 22, {"target_schedule_ids": [24], "acknowledge_live_risk": True}).assert_same()
    assert result.rs.status == 200 and result.rs.json["synced_schedule_ids"] == [24]
    assert_sched_touched_only(before, result.rs_db, {24})


@pytest.mark.covers(SCHED_PATH)
def test_schedule_sync_never_writes_another_owners_schedule(pair, sync_scheds):
    before = baseline(pair, SCHED_TABLES, SCHED_MASK)
    result = sched_sync(pair, ADMIN, 60, {"acknowledge_live_risk": True}).assert_same()
    assert result.rs.status == 200 and result.rs.json["synced_schedule_ids"] == [61]
    assert changed(before, result.rs_db, "reporting.report_schedules").keys() == {61}
    result = sched_sync(pair, ADMIN, 60, {"target_schedule_ids": [62], "acknowledge_live_risk": True}).assert_same()
    assert result.rs.status == 404 and result.rs.json["detail"] == "Target schedules not in this link group: [62]"
    assert result.rs_db == before


@pytest.mark.covers(SCHED_PATH)
def test_schedule_sync_account_less_sibling_gets_the_definition_but_no_goal_links(pair, sync_scheds):
    before = baseline(pair, SCHED_TABLES, SCHED_MASK)
    result = sched_sync(pair, ADMIN, 70).assert_same()
    assert result.rs.json["synced_schedule_ids"] == [71]
    assert changed(before, result.rs_db, "reporting.report_schedules").keys() == {71}
    assert links_of(result.rs_db)[71] == {4}
    assert result.rs.json["linked_account_ids"] == [PAPER_ADMIN]


@pytest.mark.covers(SCHED_PATH)
@pytest.mark.parametrize("sched_id", [80, 81])
def test_schedule_sync_not_linked_is_400(pair, sync_scheds, sched_id):
    result = sched_sync(pair, ADMIN, sched_id).assert_same()
    assert result.rs.status == 400 and result.rs.json["detail"] == "Schedule is not linked to any group"


@pytest.mark.covers(SCHED_PATH)
def test_schedule_sync_next_run_failure_rolls_everything_back(pair, sync_scheds):
    """schedule_days [13, 1] for a yearly schedule is month 13: the next-run computation raises
    after... nothing may survive, whichever sibling it fails on."""
    before = baseline(pair, SCHED_TABLES, SCHED_MASK)
    result = sched_sync(pair, ADMIN, 90).assert_same()
    assert result.rs.status == 500
    assert result.rs_db == before


@pytest.mark.covers(SCHED_PATH)
@pytest.mark.parametrize("body", [
    {"scope": "bogus"}, {"scope": 5}, {"scope": None}, {"target_schedule_ids": "5"},
    {"target_schedule_ids": [1, "x"]}, {"target_schedule_ids": [1.5]}, {"target_schedule_ids": 5},
    {"acknowledge_live_risk": "maybe"}, {"acknowledge_live_risk": None},
    {"target_schedule_ids": ["a"], "scope": "bogus", "acknowledge_live_risk": "z"},
    [], "text", 5,
])
def test_schedule_sync_bad_body_is_422(pair, sync_scheds, body):
    before = baseline(pair, SCHED_TABLES, SCHED_MASK)
    result = sched_sync(pair, ADMIN, 1, body).assert_same()
    assert result.rs.status == 422
    assert result.rs_db == before


@pytest.mark.covers(SCHED_PATH)
def test_schedule_sync_body_defaults_and_missing_body(pair, sync_scheds):
    for body in ({}, {"scope": "all", "target_schedule_ids": None, "acknowledge_live_risk": False}):
        result = sched_sync(pair, ADMIN, 1, body).assert_same()
        assert result.rs.status == 200 and result.rs.json["synced_schedule_ids"] == [2, 3, 4]
    for body in (MISSING, None):
        result = pair.call(
            "POST", sched_url(1), token=seed.token(ADMIN), json_body=body, tables=SCHED_TABLES,
            ignore_columns=SCHED_MASK,
        ).assert_same()
        assert result.rs.status == 422


@pytest.mark.covers(SCHED_PATH)
@pytest.mark.parametrize("user_id,sched_id,status", [
    (ADMIN, 999999, 404),
    (ADMIN, 83, 403),                 # another user's schedule, no membership: Python 403, not 404
    (USER, 20, 403),                  # reports:read only: refused before any lookup
    (OTHER, 1, 403),                  # no reports permissions at all
    (None, 1, 401),
    (ADMIN, 2 ** 40, 500),
])
def test_schedule_sync_access(pair, sync_scheds, user_id, sched_id, status):
    before = baseline(pair, SCHED_TABLES, SCHED_MASK)
    result = sched_sync(pair, user_id, sched_id).assert_same()
    assert result.rs.status == status
    assert result.rs_db == before


@pytest.mark.covers(SCHED_PATH)
def test_schedule_sync_bad_path_id(pair, sync_scheds):
    assert sched_sync(pair, ADMIN, "abc").assert_same().rs.status == 422
    assert sched_sync(pair, ADMIN, "abc", {"scope": "bogus"}).assert_same().rs.status == 422
