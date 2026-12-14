"""Differential parity for POST /api/bots/{bot_id}/link-to-account.

Creates a stopped, zero-balance config twin of a bot on another account and links the two
(`link_bot_to_account` + `clone_bot_to_account(link=True)`). Each run compares the response AND
the whole resulting tables (bots, trading pairs, accounts and a derived view that exposes the
random link group / webhook token / written rows), so a stray write to any other row, account or
user fails the test. Ids are compared too (the id sequences are pinned in the fixtures).

The contract the Rust port must keep (CLAUDE.md rule 12, cross-account contamination):
- The twin belongs to the TARGET account's owner, not the caller (an ownerless target account
  falls back to the caller). The caller needs WRITE access to the source bot (owner, or manager of
  its account) and to the target account (owner, or active manager membership): an observer, an
  expired manager, a stranger and a superuser without a membership all get 404.
- Check order: permission (403), body (422), source 404, target 404, same account 400, inactive
  400 (NULL counts as inactive), live-risk acknowledgement 400 (a NULL paper flag counts as live).
- The twin is stopped, reserved balances are zero, runtime columns are NULL, the wallet private
  key is never copied and the webhook token is regenerated only when the source had a (non-empty)
  one. NULL / odd source shapes follow `clone_bot_to_account` (non-dict strategy_config -> {},
  falsy product_ids -> [], market_type -> spot, Python column defaults for None).
- The SOURCE gets a link group (uuid4 hex) when it has none ('' counts as none) and the twin
  joins it; an existing group is reused and the source is not written at all.
- Names are unique per target OWNER across all accounts: ' (Copy)' / ' (Copy N)' (truncated to
  200 characters, 409 after 9999 tries). Everything runs in one transaction: a failure leaves
  no twin and no new group.
- 201 with the BotResponse shape (webhook secret revealed, schema-default counts, 'BTC' quote)
  plus link metadata.
"""

import json
import re
from datetime import datetime, timedelta, timezone

import pytest

import harness
import pgcluster
import seed
from test_sync_to_linked import (
    A_PAPER1, T0, U_NULLFLAG, U_PAPER1, U_PAPER2, _bot, _prods, _src, baseline, changed,
    extra_accounts_sql, insert, rows_by_id,
)

USER, OTHER, ADMIN = seed.USER_ID, seed.OTHER_ID, seed.ADMIN_ID
PATH = "POST /api/bots/{bot_id}/link-to-account"
MISSING = harness.MISSING

# Seed accounts: 1 USER live, 2 ADMIN paper, 3 USER live inactive, 4/5/6 ADMIN live.
LIVE, PAPER_ADMIN, OLD, PROP, PROP2, PROP3 = (
    seed.USER_ACCOUNT, seed.ADMIN_ACCOUNT, seed.INACTIVE_ACCOUNT, seed.PROP_ACCOUNT,
    seed.PROP_NOSTATE_ACCOUNT, seed.PROP_CALM_ACCOUNT,
)
# Extra accounts (see test_sync_to_linked.extra_accounts_sql for 70-75).
NOOWNER, OTHER_PAPER, NULL_ACTIVE = 76, 77, 78

GRP = "lt-grp"
BOTS, PRODUCTS, ACCOUNTS = "trading.bots", "trading.bot_products", "trading.accounts"
# The random group id / webhook token are masked in the bots table; this view keeps what matters:
# 'a new group', how many rows share a group, 'a fresh token', which rows were written, and the
# JSON null vs SQL NULL distinction (invisible to row_to_json).
STATE = (
    "(SELECT id, CASE WHEN link_group_id ~ '^[0-9a-f]{32}$' THEN '<new-group>' ELSE link_group_id END AS grp, "
    "CASE WHEN link_group_id IS NULL THEN NULL ELSE count(*) OVER (PARTITION BY link_group_id) END AS grp_size, "
    "CASE WHEN webhook_token ~ '^[A-Za-z0-9_-]{43}$' THEN '<new-token>' ELSE webhook_token END AS token, "
    f"updated_at IS DISTINCT FROM '{T0}' AS written, "
    "json_typeof(strategy_config) AS cfg_type, json_typeof(product_ids) AS pids_type FROM trading.bots)"
)
TABLES = [BOTS, PRODUCTS, ACCOUNTS, STATE]
MASK = [
    "trading.bots.created_at", "trading.bots.updated_at", "trading.bots.link_group_id",
    "trading.bots.webhook_token", "trading.bot_products.created_at",
]
RESP_IGNORE = {"created_at", "updated_at", "webhook_token"}
FIRST_NEW_ID = 5000

LONG_ASCII = "L" * 198
LONG_UNICODE = "é" * 198


def _account(account_id, user_id, name, paper, active=True):
    return insert(
        "trading.accounts", id=account_id, user_id=user_id, name=name, type="cex", is_default=False,
        is_active=active, exchange="paper" if paper else "coinbase", created_at=T0, updated_at=T0,
        is_paper_trading=paper,
    )


def _fixture_sql():
    mine = dict(is_active=True, webhook_token=None)
    return (
        extra_accounts_sql()
        + _account(NOOWNER, None, "Ownerless paper", True)
        + _account(OTHER_PAPER, OTHER, "Other paper", True)
        + _account(NULL_ACTIVE, USER, "Never activated", True, active=None)
        # USER manages ADMIN's paper account 2, ADMIN's live account 6 and the ownerless account;
        # only observes the prop account 4; its manager membership on account 5 has expired.
        + "INSERT INTO auth.account_memberships (id, account_id, user_id, role, invited_by_user_id, "
        "joined_at, expires_at) VALUES "
        f"(50, {PAPER_ADMIN}, {USER}, 'manager', {ADMIN}, '{T0}', NULL), "
        f"(51, {PROP}, {USER}, 'shadow', {ADMIN}, '{T0}', NULL), "
        f"(52, {NOOWNER}, {USER}, 'manager', {ADMIN}, '{T0}', NULL), "
        f"(53, {PROP2}, {USER}, 'manager', {ADMIN}, '{T0}', '2020-01-01 00:00:00'), "
        f"(54, {PROP3}, {USER}, 'manager', {ADMIN}, '{T0}', NULL); "
        # Sources USER owns on its live account 1.
        + _src(1100, USER, LIVE, "Src plain", None, **mine)
        + _src(1101, USER, LIVE, "Src grouped", GRP, **mine)
        + _bot(1102, USER, U_PAPER2, "Grp sibling", GRP, **mine)
        + _src(1103, USER, LIVE, "Src webhook", None, is_active=True, webhook_token="wh-1103")
        + _src(1104, USER, LIVE, "Src blank webhook", None, is_active=True, webhook_token="")
        + _src(1105, USER, LIVE, "Src blank group", "", **mine)
        + _src(1106, USER, LIVE, "Src nulls", None, strategy_config=None, product_ids=None, product_id=None,
               market_type=None, description=None, split_budget_across_pairs=None, budget_percentage=None,
               check_interval_seconds=None, **mine)
        + _src(1107, USER, LIVE, "Src single pair", None, product_ids=None, product_id="SOL-USD", **mine)
        + _src(1108, USER, LIVE, "Src json null", None, **mine)
        + _src(1109, USER, LIVE, "Src list cfg", None, strategy_config=[1, 2], **mine)
        + _src(1110, USER, LIVE, "Src dex", None, exchange_type="dex", market_type="perps", chain_id=8453,
               dex_router="0xrouter", rpc_url="https://rpc.example", wallet_address="0xwallet", **mine)
        + _src(1111, USER, LIVE, "Dup", None, **mine)
        + _bot(1112, USER, U_PAPER2, "Dup (Copy)", None, **mine)
        + _bot(1113, USER, U_PAPER2, "Dup (Copy 2)", None, **mine)
        + _src(1114, USER, LIVE, LONG_ASCII, None, **mine)
        + _src(1115, USER, LIVE, LONG_UNICODE, None, **mine)
        + _src(1116, USER, LIVE, "Admin Grid", None, **mine)
        + _src(1117, USER, None, "Src no account", None, **mine)
        + _src(1118, USER, U_PAPER1, "Src on paper", None, **mine)
        + _src(1119, USER, LIVE, "Src blank pair", None, product_ids=["", "SOL-USD"], **mine)
        + _src(1120, USER, LIVE, "Src empty list", None, product_ids=[], product_id="DOGE-USD", **mine)
        + _src(1121, USER, LIVE, "Src dup pairs", None, product_ids=["ETH-USD", "ETH-USD"], **mine)
        + _src(1122, USER, LIVE, "Src bad pair", None, product_ids=[1], **mine)
        + _src(1123, USER, LIVE, "Src falsy pairs", None, product_ids=[""], product_id="XRP-USD", **mine)
        # Falsy non-string pairs are skipped by the junction insert but fail the BotResponse validation.
        + _src(1124, USER, LIVE, "Src falsy non-str pairs", None, product_ids=[0, None], **mine)
        + _src(1130, USER, LIVE, None, None, **mine)
        + _src(1131, USER, LIVE, "Src no strategy", None, strategy_type=None, **mine)
        + _src(1150, USER, LIVE, "Many", None, **mine)
        # Sources ADMIN owns: writable through the manager membership (account 2, live account 6),
        # read-only (observer on 4), expired membership (5).
        + _src(1140, ADMIN, PAPER_ADMIN, "Mgr src", None, **mine)
        + _src(1141, ADMIN, PROP, "Observer src", None, **mine)
        + _src(1142, ADMIN, PROP2, "Expired src", None, **mine)
        + _src(1143, ADMIN, PROP3, "Mgr live src", None, **mine)
        + _src(1144, OTHER, OTHER_PAPER, "Other src", None, **mine)
        # An ownerless legacy bot on USER's account is writable through the account.
        + _src(1160, None, LIVE, "Ownerless src", None, **mine)
        # A bot USER owns on an account it can only observe: ownership alone makes it writable.
        + _src(1170, USER, PROP, "Owned on observer acct", None, **mine)
        + "UPDATE trading.bots SET strategy_config = 'null'::json, product_ids = 'null'::json WHERE id = 1108; "
        + _prods(1100, "ETH-USD", "BTC-USD") + _prods(1101, "ETH-USD", "BTC-USD")
        + _prods(1102, "SOL-USD") + _prods(1103, "ETH-USD")
        + f"SELECT setval('trading.bots_id_seq', {FIRST_NEW_ID - 1}); "
        "SELECT setval('trading.bot_products_id_seq', 8999);"
    )


# 'Many' already owns every copy name the unique-name search would try: 9999 of them.
MANY_SQL = (
    "INSERT INTO trading.bots (id, user_id, account_id, name, exchange_type) "
    f"SELECT 20000 + i, {USER}, {U_PAPER2}, CASE WHEN i = 1 THEN 'Many (Copy)' ELSE 'Many (Copy ' || i || ')' END, "
    "'cex' FROM generate_series(1, 9999) AS i; "
)


@pytest.fixture
def link_bots(pair, monkeypatch):
    reset = pair.reset

    def reset_with_link_bots():
        reset()
        pgcluster.psql(_fixture_sql(), pair.run_db)

    monkeypatch.setattr(pair, "reset", reset_with_link_bots)


@pytest.fixture
def many_bots(pair, link_bots, monkeypatch):
    reset = pair.reset

    def reset_with_many():
        reset()
        pgcluster.psql(MANY_SQL, pair.run_db)

    monkeypatch.setattr(pair, "reset", reset_with_many)


def url(bot_id):
    return f"/api/bots/{bot_id}/link-to-account"


def link(pair, user_id, bot_id, target=MISSING, ack=MISSING, *, body=MISSING, new_group=False, **kw):
    """POST link-to-account on both backends; whole tables compared (see STATE)."""
    if body is MISSING and target is not MISSING:
        body = {"target_account_id": target}
        if ack is not MISSING:
            body["acknowledge_live_risk"] = ack
    token = None if user_id is None else seed.token(user_id)
    ignore = RESP_IGNORE | ({"link_group_id"} if new_group else set())
    return pair.call(
        "POST", url(bot_id), token=token, json_body=body, tables=TABLES, ignore_columns=MASK, ignore=ignore, **kw,
    )


def before_state(pair):
    return baseline(pair, TABLES, MASK)


def twin_of(before, after):
    old, new = rows_by_id(before, BOTS), rows_by_id(after, BOTS)
    created = sorted(set(new) - set(old))
    assert len(created) == 1, f"expected exactly one new bot, got {created}"
    assert created[0] >= FIRST_NEW_ID
    return new[created[0]]


def assert_nothing_written(before, after):
    for table in TABLES:
        assert after[table] == before[table], table


def touched_rows(before, after):
    """{bot id: changed columns} over the bots table and the STATE view. `grp_size` is excluded: a new
    twin legitimately grows the size of every sibling's group without writing the sibling."""
    out = {}
    for table in (BOTS, STATE):
        for row_id, cols in changed(before, after, table).items():
            cols = [c for c in cols if c != "grp_size"]
            if cols:
                out.setdefault(row_id, []).extend(cols)
    return out


def assert_only_twin_added(before, after, twin_id, written=()):
    """The twin and its trading pairs are the only new rows; `written` are the only other rows touched."""
    diff = touched_rows(before, after)
    assert set(diff) - {twin_id} == set(written), f"rows touched besides the twin: {diff}"
    assert changed(before, after, ACCOUNTS) == {}
    for row_id, cols in changed(before, after, PRODUCTS).items():
        assert cols == ["+"] and rows_by_id(after, PRODUCTS)[row_id]["bot_id"] == twin_id, (row_id, cols)


def assert_stopped_clean_twin(twin, *, account_id, owner_id):
    assert twin["account_id"] == account_id and twin["user_id"] == owner_id
    assert twin["is_active"] is False and twin["seasonality_paused"] is False
    for col in ("reserved_btc_balance", "reserved_usd_balance", "reserved_usd_for_longs", "reserved_btc_for_shorts",
                "total_running_seconds"):
        assert twin[col] == 0.0, col
    for col in ("wallet_private_key", "last_signal_check", "last_started_at", "last_ai_check",
                "soft_ceiling_effective_max", "soft_ceiling_dynamic_max", "dynamic_ceiling_recomputed_at"):
        assert twin[col] is None, col


def pairs_of(db, bot_id):
    return sorted(r["product_id"] for r in db[PRODUCTS] if r["bot_id"] == bot_id)


# ---------------------------------------------------------------------------
# Happy paths
# ---------------------------------------------------------------------------

@pytest.mark.covers(PATH)
def test_link_to_own_second_account_creates_group_and_stopped_twin(pair, link_bots):
    before = before_state(pair)
    result = link(pair, USER, 1100, U_PAPER1, new_group=True).assert_same()
    assert result.rs.status == 201 and result.py.status == 201
    assert list(result.rs.json) == list(result.py.json)  # key order is part of the contract
    twin = twin_of(before, result.rs_db)
    assert_stopped_clean_twin(twin, account_id=U_PAPER1, owner_id=USER)
    # The SOURCE gets the group (and is the only other row written); the twin joins it.
    state = rows_by_id(result.rs_db, STATE)
    assert state[1100]["grp"] == state[twin["id"]]["grp"] == "<new-group>" and state[1100]["grp_size"] == 2
    assert state[1100]["written"] is True and state[1101]["written"] is False
    assert_only_twin_added(before, result.rs_db, twin["id"], written={1100})
    # The config is copied; the twin has its own name; ids come from the pinned sequences.
    assert twin["id"] == FIRST_NEW_ID and twin["name"] == "Src plain (Copy)"
    source = rows_by_id(result.rs_db, BOTS)[1100]
    for col in ("description", "strategy_type", "strategy_config", "product_id", "product_ids",
                "split_budget_across_pairs", "budget_percentage", "exchange_type", "market_type",
                "check_interval_seconds", "bot_rebalancer_enabled", "bot_rebalancer_target_pct"):
        assert twin[col] == source[col], col
    assert source["is_active"] is True and source["reserved_usd_balance"] == 1100 * 10.0  # source untouched
    assert pairs_of(result.rs_db, twin["id"]) == ["BTC-USD", "ETH-USD"]
    body = result.rs.json
    assert body["id"] == twin["id"] and body["account_id"] == U_PAPER1 and body["is_active"] is False
    assert body["link_group_id"] and body["linked_account_ids"] == sorted({LIVE, U_PAPER1})
    assert body["webhook_token"] is None and body["webhook_configured"] is False and body["quote_currency"] == "BTC"


@pytest.mark.covers(PATH)
def test_link_reuses_an_existing_group_without_writing_the_source(pair, link_bots):
    before = before_state(pair)
    result = link(pair, USER, 1101, U_PAPER1).assert_same()
    assert result.rs.status == 201 and result.rs.json["link_group_id"] == GRP
    assert result.rs.json["linked_account_ids"] == sorted({LIVE, U_PAPER1, U_PAPER2})
    twin = twin_of(before, result.rs_db)
    state = rows_by_id(result.rs_db, STATE)
    assert state[twin["id"]]["grp"] == GRP and state[1101]["grp_size"] == 3
    assert_only_twin_added(before, result.rs_db, twin["id"])          # the source is NOT written (no updated_at bump)


@pytest.mark.covers(PATH)
def test_link_blank_group_string_counts_as_no_group(pair, link_bots):
    before = before_state(pair)
    result = link(pair, USER, 1105, U_PAPER1, new_group=True).assert_same()
    assert result.rs.status == 201
    twin = twin_of(before, result.rs_db)
    state = rows_by_id(result.rs_db, STATE)
    assert state[1105]["grp"] == state[twin["id"]]["grp"] == "<new-group>"
    assert_only_twin_added(before, result.rs_db, twin["id"], written={1105})


@pytest.mark.covers(PATH)
@pytest.mark.parametrize("bot_id,fresh", [(1103, True), (1104, False), (1100, False)])
def test_webhook_token_is_regenerated_only_when_the_source_had_one(pair, link_bots, bot_id, fresh):
    before = before_state(pair)
    result = link(pair, USER, bot_id, U_PAPER1, new_group=True).assert_same()
    twin = twin_of(before, result.rs_db)
    token = rows_by_id(result.rs_db, STATE)[twin["id"]]["token"]
    body = result.rs.json
    if fresh:
        # A new secret (never the source's), shown once in the response and stored on the twin only.
        assert token == "<new-token>" and body["webhook_configured"] is True
        assert isinstance(body["webhook_token"], str) and len(body["webhook_token"]) == 43
        assert body["webhook_token"] != "wh-1103" and rows_by_id(result.rs_db, STATE)[1103]["token"] == "wh-1103"
        assert result.py.json["webhook_token"] != body["webhook_token"]  # independent randomness
    else:
        assert token is None and body["webhook_configured"] is False and body["webhook_token"] is None


ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?$")


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _db_rows(pair, sql):
    """Rows straight from the run database: after `pair.call` it holds the RUST side's final state."""
    return json.loads(pgcluster.psql(f"SELECT coalesce(json_agg(row_to_json(t)), '[]') FROM ({sql}) t", pair.run_db))


def _fresh(stamp, *, where):
    """A naive-UTC ISO timestamp (Python's `utcnow()` convention) written just now."""
    assert isinstance(stamp, str) and ISO.match(stamp), (where, stamp)
    moment = datetime.fromisoformat(stamp)
    assert abs(_now() - moment) < timedelta(minutes=2), (where, stamp)
    return moment


@pytest.mark.covers(PATH)
def test_timestamps_and_ids_are_fresh_and_the_response_matches_what_was_stored(pair, link_bots):
    """The table compare masks every timestamp and the webhook secret (they are random / clock based),
    so pin here what the mask hides: the twin, its pair rows and the source's bump carry real,
    just-now naive-UTC times, and the secret the response reveals is the one that was stored."""
    result = link(pair, USER, 1103, U_PAPER1, new_group=True).assert_same()
    assert result.rs.status == 201
    twin = _db_rows(pair, f"SELECT * FROM trading.bots WHERE id >= {FIRST_NEW_ID}")
    assert [row["id"] for row in twin] == [FIRST_NEW_ID]
    row = twin[0]
    created = _fresh(row["created_at"], where="twin.created_at")
    updated = _fresh(row["updated_at"], where="twin.updated_at")
    assert abs(created - updated) < timedelta(seconds=5)
    body, py_body = result.rs.json, result.py.json
    for side in (body, py_body):                       # both backends answer in the same shape and clock
        _fresh(side["created_at"], where="response.created_at")
        _fresh(side["updated_at"], where="response.updated_at")
        assert side["last_signal_check"] is None
    assert datetime.fromisoformat(body["created_at"]) == created
    assert datetime.fromisoformat(body["updated_at"]) == updated
    # The one-time secret in the response is the stored one, and a different one from the source's.
    assert body["webhook_token"] == row["webhook_token"] and row["webhook_token"] != "wh-1103"
    # Trading-pair rows: sequence ids continue from the pinned value, timestamps are real.
    pairs = _db_rows(pair, f"SELECT * FROM trading.bot_products WHERE bot_id = {FIRST_NEW_ID} ORDER BY id")
    assert [(p["id"], p["product_id"]) for p in pairs] == [(9000, "ETH-USD"), (9001, "BTC-USD")]  # list order
    for pair_row in pairs:
        _fresh(pair_row["created_at"], where="bot_products.created_at")
    # The source got its group and a bump, nothing else of it changed.
    source = _db_rows(pair, "SELECT * FROM trading.bots WHERE id = 1103")[0]
    _fresh(source["updated_at"], where="source.updated_at")
    assert source["link_group_id"] == row["link_group_id"] == body["link_group_id"]
    assert re.fullmatch(r"[0-9a-f]{32}", source["link_group_id"])


@pytest.mark.covers(PATH)
@pytest.mark.parametrize("bot_id", [1106, 1107, 1108, 1109, 1110, 1119, 1120, 1123])
def test_source_shapes_follow_the_clone_semantics(pair, link_bots, bot_id):
    """NULL / JSON-null / list columns, blank pairs, dex fields: same row and response as Python."""
    before = before_state(pair)
    result = link(pair, USER, bot_id, U_PAPER1, new_group=True).assert_same()
    assert result.rs.status == 201
    twin = twin_of(before, result.rs_db)
    assert_stopped_clean_twin(twin, account_id=U_PAPER1, owner_id=USER)
    assert_only_twin_added(before, result.rs_db, twin["id"], written={bot_id})
    state = rows_by_id(result.rs_db, STATE)[twin["id"]]
    assert state["cfg_type"] == "object" and state["pids_type"] == "array"       # never SQL NULL / JSON null
    if bot_id == 1106:
        assert twin["product_id"] == "ETH-BTC" and twin["market_type"] == "spot"
        assert twin["check_interval_seconds"] == 300
        assert twin["strategy_config"] == {} and twin["product_ids"] == [] and pairs_of(result.rs_db, twin["id"]) == []
        assert twin["split_budget_across_pairs"] is False and twin["budget_percentage"] == 0.0
    if bot_id == 1110:
        assert (twin["chain_id"], twin["dex_router"], twin["rpc_url"], twin["wallet_address"]) == (
            8453, "0xrouter", "https://rpc.example", "0xwallet")
        assert twin["wallet_private_key"] is None and rows_by_id(result.rs_db, BOTS)[1110]["wallet_private_key"]
    if bot_id in (1107, 1120):
        assert twin["product_ids"] == [] and pairs_of(result.rs_db, twin["id"]) == [
            "SOL-USD" if bot_id == 1107 else "DOGE-USD"]
    if bot_id == 1119:
        assert twin["product_ids"] == ["", "SOL-USD"] and pairs_of(result.rs_db, twin["id"]) == ["SOL-USD"]
    if bot_id == 1123:  # a list holding only blanks is not empty: the single product_id is NOT a fallback
        assert pairs_of(result.rs_db, twin["id"]) == []
    if bot_id == 1109:
        assert twin["strategy_config"] == {}


@pytest.mark.covers(PATH)
def test_source_without_an_account_can_be_linked_anywhere_owned(pair, link_bots):
    result = link(pair, USER, 1117, U_PAPER1, new_group=True).assert_same()
    assert result.rs.status == 201 and result.rs.json["linked_account_ids"] == [U_PAPER1]


# ---------------------------------------------------------------------------
# Ownership: the twin belongs to the target account's owner
# ---------------------------------------------------------------------------

@pytest.mark.covers(PATH)
def test_manager_target_account_gives_the_twin_to_the_account_owner(pair, link_bots):
    """USER manages ADMIN's paper account 2: the twin is ADMIN's, not USER's (rule 12)."""
    before = before_state(pair)
    result = link(pair, USER, 1100, PAPER_ADMIN, new_group=True).assert_same()
    assert result.rs.status == 201
    twin = twin_of(before, result.rs_db)
    assert_stopped_clean_twin(twin, account_id=PAPER_ADMIN, owner_id=ADMIN)
    assert twin["name"] == "Src plain"                      # names are checked against ADMIN's bots only
    assert_only_twin_added(before, result.rs_db, twin["id"], written={1100})
    # Owner-scoped link metadata: the group spans two owners, the twin only sees its own owner's rows.
    assert result.rs.json["linked_account_ids"] == [PAPER_ADMIN]


@pytest.mark.covers(PATH)
def test_manager_target_name_collision_suffixes_against_the_owners_bots(pair, link_bots):
    """ADMIN already has 'Admin Grid' (seed bot 11); USER does not use that name on the target."""
    before = before_state(pair)
    result = link(pair, USER, 1116, PAPER_ADMIN, new_group=True).assert_same()
    assert twin_of(before, result.rs_db)["name"] == "Admin Grid (Copy)"


@pytest.mark.covers(PATH)
@pytest.mark.parametrize("bot_id,target,ack,owner", [
    (1140, U_PAPER1, MISSING, USER),                  # source is ADMIN's: writable through the manager membership
    (1143, U_PAPER1, MISSING, USER),                  # ...also on ADMIN's live account (source side needs no ack)
    (1160, U_PAPER1, MISSING, USER),                  # ownerless legacy source on USER's account
    (1170, U_PAPER1, MISSING, USER),                  # owned bot on an observer-only account: owner may write
    (1100, NOOWNER, MISSING, USER),                   # ownerless target account: the caller owns the twin
    (1100, PROP3, True, ADMIN),                       # live manager target: acknowledged, ADMIN's twin
])
def test_manager_and_ownerless_paths(pair, link_bots, bot_id, target, ack, owner):
    before = before_state(pair)
    result = link(pair, USER, bot_id, target, ack, new_group=True).assert_same()
    assert result.rs.status == 201
    twin = twin_of(before, result.rs_db)
    assert_stopped_clean_twin(twin, account_id=target, owner_id=owner)
    assert_only_twin_added(before, result.rs_db, twin["id"], written={bot_id})


# ---------------------------------------------------------------------------
# Unique names
# ---------------------------------------------------------------------------

@pytest.mark.covers(PATH)
@pytest.mark.parametrize("bot_id,expected", [
    (1111, "Dup (Copy 3)"),                                           # (Copy) and (Copy 2) are taken
    (1114, LONG_ASCII[:193] + " (Copy)"),                             # truncated to 200 characters
    (1115, LONG_UNICODE[:193] + " (Copy)"),                           # by characters, not bytes
])
def test_copy_suffix_counts_up_and_truncates_to_200_characters(pair, link_bots, bot_id, expected):
    before = before_state(pair)
    result = link(pair, USER, bot_id, U_PAPER1, new_group=True).assert_same()
    twin = twin_of(before, result.rs_db)
    assert twin["name"] == expected and len(twin["name"]) <= 200
    assert result.rs.json["name"] == expected


@pytest.mark.covers(PATH)
def test_too_many_copies_is_409_and_rolls_the_new_group_back(pair, many_bots):
    before = before_state(pair)
    result = link(pair, USER, 1150, U_PAPER1).assert_same()
    assert result.rs.status == 409 and result.rs.json["detail"] == "Too many copies on target account"
    assert_nothing_written(before, result.rs_db)       # the source did not keep its freshly created group


# ---------------------------------------------------------------------------
# Single transaction: nothing survives a failure
# ---------------------------------------------------------------------------

@pytest.mark.covers(PATH)
@pytest.mark.parametrize("bot_id", [1121, 1122])
def test_unstorable_pairs_roll_everything_back(pair, link_bots, bot_id):
    """A duplicate pair (unique key) or a non-string pair makes the junction insert fail: 500, and no
    twin, no pairs and no group on the source remain."""
    before = before_state(pair)
    result = link(pair, USER, bot_id, U_PAPER1).assert_same()
    assert result.rs.status == 500
    assert_nothing_written(before, result.rs_db)


@pytest.mark.covers(PATH)
def test_null_name_source_same_owner_is_a_500_with_nothing_written(pair, link_bots):
    before = before_state(pair)
    result = link(pair, USER, 1130, U_PAPER1).assert_same()
    assert result.rs.status == 500
    assert_nothing_written(before, result.rs_db)


@pytest.mark.covers(PATH)
@pytest.mark.parametrize("bot_id", [1124, 1130, 1131])
def test_response_validation_failure_after_commit_keeps_the_twin(pair, link_bots, bot_id):
    """The twin is committed before the response is built; a NULL name / strategy_type or a pair list
    that is not `List[str]` fails the BotResponse validation like on Python (a quirk of legacy rows,
    mirrored not fixed)."""
    before = before_state(pair)
    result = link(pair, USER, bot_id, PAPER_ADMIN, new_group=True).assert_same()
    assert result.rs.status == 500
    twin = twin_of(before, result.rs_db)
    assert twin["account_id"] == PAPER_ADMIN and twin["user_id"] == ADMIN


# ---------------------------------------------------------------------------
# Target resolution and refusals (nothing is written by any of them)
# ---------------------------------------------------------------------------

REFUSED = [
    # (caller, bot, target, status, detail)
    (USER, 1100, U_PAPER1 + 1000, 404, "Target account not found or not accessible"),    # no such account
    (USER, 1100, 0, 404, "Target account not found or not accessible"),                  # 0 is not 'absent'
    (USER, 1100, -1, 404, "Target account not found or not accessible"),
    (USER, 1100, OTHER_PAPER, 404, "Target account not found or not accessible"),        # another user's account
    (USER, 1100, PROP, 404, "Target account not found or not accessible"),               # observer only
    (USER, 1100, PROP2, 404, "Target account not found or not accessible"),              # expired manager
    (USER, 1100, A_PAPER1, 404, "Target account not found or not accessible"),           # a stranger's second account
    (ADMIN, 1140, U_PAPER1, 404, "Target account not found or not accessible"),          # superuser has no access
    (USER, 1141, U_PAPER1, 404, "Bot not found"),                                        # source: observer only
    (USER, 1142, U_PAPER1, 404, "Bot not found"),                                        # source: expired manager
    (USER, 1144, U_PAPER1, 404, "Bot not found"),                                        # another user's bot
    (USER, 999999, U_PAPER1, 404, "Bot not found"),
    (USER, 999999, 2 ** 40, 404, "Bot not found"),                                       # source is looked up first
    (ADMIN, 1100, U_PAPER1, 404, "Bot not found"),                                       # superuser has no access
    (USER, 1100, LIVE, 400, "Target account must be different from source account"),     # beats the live-risk check
    (USER, 1100, OLD, 400, "Target account is inactive"),                                # beats the live-risk check
    (USER, 1100, NULL_ACTIVE, 400, "Target account is inactive"),                        # NULL is inactive
    (USER, 1118, LIVE, 400, "Target includes non-paper (live) account(s) (User CB). Pass acknowledge_live_risk=true "
                            "to confirm you understand this affects live configuration."),
    (USER, 1118, U_NULLFLAG, 400, "Target includes non-paper (live) account(s) (Unflagged U). Pass "
                                  "acknowledge_live_risk=true to confirm you understand this affects live "
                                  "configuration."),
    (USER, 1100, PROP3, 400, "Target includes non-paper (live) account(s) (Admin Prop 3). Pass "
                             "acknowledge_live_risk=true to confirm you understand this affects live configuration."),
    (USER, 1100, 2 ** 40, 500, "An internal error occurred"),                            # int4 overflow, like Python
    (USER, 1100, 2 ** 70, 500, "An internal error occurred"),                            # beyond int8: still 500
    (USER, 1100, -(2 ** 70), 500, "An internal error occurred"),
]


@pytest.mark.covers(PATH)
@pytest.mark.parametrize("user_id,bot_id,target,status,detail", REFUSED)
def test_refusals_write_nothing(pair, link_bots, user_id, bot_id, target, status, detail):
    before = before_state(pair)
    result = link(pair, user_id, bot_id, target).assert_same()
    assert result.rs.status == status and result.rs.json["detail"] == detail
    assert_nothing_written(before, result.rs_db)


@pytest.mark.covers(PATH)
@pytest.mark.parametrize("ack,status", [
    (True, 201), ("yes", 201), (1, 201), ("true", 201),
    (False, 400), (0, 400), ("no", 400), (MISSING, 400),
    ("maybe", 422), (None, 422), (2, 422),
])
def test_live_target_needs_the_acknowledgement(pair, link_bots, ack, status):
    before = before_state(pair)
    result = link(pair, USER, 1118, LIVE, ack, new_group=True).assert_same()
    assert result.rs.status == status
    if status == 201:
        assert twin_of(before, result.rs_db)["account_id"] == LIVE
    else:
        assert_nothing_written(before, result.rs_db)


@pytest.mark.covers(PATH)
def test_unflagged_account_is_live_and_acknowledged_link_works(pair, link_bots):
    before = before_state(pair)
    result = link(pair, USER, 1118, U_NULLFLAG, True, new_group=True).assert_same()
    assert result.rs.status == 201 and twin_of(before, result.rs_db)["account_id"] == U_NULLFLAG


@pytest.mark.covers(PATH)
def test_a_paper_target_needs_no_acknowledgement_and_a_flag_does_no_harm(pair, link_bots):
    for ack in (MISSING, False, True):
        assert link(pair, USER, 1100, U_PAPER2, ack, new_group=True).assert_same().rs.status == 201


# ---------------------------------------------------------------------------
# Request validation, permission precedence, authentication
# ---------------------------------------------------------------------------

@pytest.mark.covers(PATH)
@pytest.mark.parametrize("body", [
    MISSING, None, {}, [], "text", 5, {"acknowledge_live_risk": True},
    {"target_account_id": None}, {"target_account_id": "abc"}, {"target_account_id": 1.5},
    {"target_account_id": []}, {"target_account_id": {}}, {"target_account_id": ""},
    {"target_account_id": "abc", "acknowledge_live_risk": "maybe"},
    {"acknowledge_live_risk": "maybe"},
])
def test_bad_body_is_422_and_writes_nothing(pair, link_bots, body):
    before = before_state(pair)
    result = link(pair, USER, 1100, body=body).assert_same()
    assert result.rs.status == 422
    assert_nothing_written(before, result.rs_db)


@pytest.mark.covers(PATH)
@pytest.mark.parametrize("target", ["71", " 71 ", 71.0, "71.0", True])
def test_target_id_is_coerced_like_pydantic_lax_int(pair, link_bots, target):
    # `True` is account 1, the source's own account: refused as the same account (400), not 422.
    result = link(pair, USER, 1100, body={"target_account_id": target}, new_group=True).assert_same()
    assert result.rs.status == (400 if target is True else 201)


@pytest.mark.covers(PATH)
def test_extra_body_fields_are_ignored(pair, link_bots):
    body = {"target_account_id": U_PAPER1, "bogus": {"x": 1}, "user_id": ADMIN, "is_active": True}
    assert link(pair, USER, 1100, body=body, new_group=True).assert_same().rs.status == 201


@pytest.mark.covers(PATH)
@pytest.mark.parametrize("bot_id", ["abc", "1.5", "99999999999999999999", 2 ** 40])
def test_bad_or_huge_bot_id(pair, link_bots, bot_id):
    """Path errors come first and are reported together with the body errors; an id beyond int4 is 500."""
    assert link(pair, USER, bot_id, body={}).assert_same().rs.status in (422, 500)
    assert link(pair, USER, bot_id, U_PAPER1).assert_same().rs.status in (422, 500)


@pytest.mark.covers(PATH)
@pytest.mark.parametrize("body", [{"target_account_id": U_PAPER1}, MISSING, {"target_account_id": "x"}, {}])
def test_missing_bots_write_permission_is_403_before_anything_else(pair, link_bots, body):
    """OTHER holds no bots:write: 403 wins over the body validation and the lookups (even for a bot
    id that does not exist) and nothing is written."""
    before = before_state(pair)
    for bot_id in (1100, 999999):
        result = link(pair, OTHER, bot_id, body=body).assert_same()
        assert result.rs.status == 403 and result.rs.json["detail"] == "Permission required: bots:write"
        assert_nothing_written(before, result.rs_db)


@pytest.mark.covers(PATH)
@pytest.mark.parametrize("body", [{"target_account_id": U_PAPER1}, MISSING])
def test_unauthenticated_is_401(pair, link_bots, body):
    before = before_state(pair)
    result = link(pair, None, 1100, body=body).assert_same()
    assert result.rs.status == 401
    assert_nothing_written(before, result.rs_db)


@pytest.mark.covers(PATH)
def test_nothing_is_created_for_other_accounts_or_users(pair, link_bots):
    """Every success above leaves exactly one new bot; sweep all writable sources x reachable targets and
    prove the twin always lands on the requested account under that account's owner, never elsewhere."""
    reachable = {U_PAPER1: USER, U_PAPER2: USER, PAPER_ADMIN: ADMIN, NOOWNER: USER}
    for target, owner in reachable.items():
        before = before_state(pair)
        result = link(pair, USER, 1100, target, new_group=True).assert_same()
        assert result.rs.status == 201
        twin = twin_of(before, result.rs_db)
        assert (twin["account_id"], twin["user_id"]) == (target, owner)
        assert_only_twin_added(before, result.rs_db, twin["id"], written={1100})
        for row in result.rs_db[BOTS]:       # no stray bot on any other account of any user
            if row["id"] != twin["id"]:
                assert (row["id"], row["account_id"], row["user_id"]) in {
                    (r["id"], r["account_id"], r["user_id"]) for r in before[BOTS]}
