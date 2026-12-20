"""Parity: deal-exchange Step 1d — rebalancer GET exchange fields + ledger GET.

The design's worked example, seeded identically for both stacks: in the
USER_ACCOUNT USD group (deal_exchange_enabled), borrower A (the seed
USER_BOT, configured 40% / max 10) borrows one slot covered by lender B's
2 slots (configured 10% / max 5); C (10% / max 20) is untouched. Both
stacks must derive, from the same ledger rows: A net +1 / effective 44%,
B net -2 / effective 6%, C identity — Python via
deal_exchange.derive_state (Fraction-exact), Rust via its Decimal mirror
in bots.rs::derive_exchange_states.

The ledger endpoint (GET /api/bots/rebalancer/ledger) was born dual-stack
in this step; these scenarios pin its shape, pagination, and account
scoping (a second account's event, plus a poison row naming the first
account's group, must never leak into the first account's page).
"""

import pytest

import pgcluster
import seed

REBAL_GET = "GET /api/bots/rebalancer"
LEDGER_GET = "GET /api/bots/rebalancer/ledger"

LENDER_BOT = 1020
IDLE_BOT = 1021
T0 = "2026-09-01 12:00:00"

_BOT_COLUMNS = (
    "id, user_id, name, account_id, description, strategy_type, "
    "strategy_config, product_id, product_ids, split_budget_across_pairs, "
    "budget_percentage, exchange_type, market_type, check_interval_seconds, "
    "bot_rebalancer_enabled, bot_rebalancer_target_pct, is_active, "
    "reserved_btc_balance, reserved_usd_balance, created_at, updated_at"
)


def _clone_bot_sql(new_id, name, target_pct, max_deals):
    return (
        f"INSERT INTO trading.bots ({_BOT_COLUMNS}) "
        f"SELECT {new_id}, user_id, '{name}', account_id, description, "
        f"strategy_type, strategy_config, 'BTC-USD', '[\"BTC-USD\"]', "
        f"split_budget_across_pairs, budget_percentage, exchange_type, "
        f"market_type, check_interval_seconds, true, {target_pct}, false, "
        f"reserved_btc_balance, reserved_usd_balance, created_at, updated_at "
        f"FROM trading.bots WHERE id = {seed.USER_BOT}; "
        f"UPDATE trading.bots SET strategy_config = "
        f"'{{\"max_concurrent_deals\": {max_deals}}}' WHERE id = {new_id}; "
        f"INSERT INTO trading.bot_products (bot_id, product_id) "
        f"VALUES ({new_id}, 'BTC-USD');"
    )


@pytest.fixture
def exchange_group(pair, monkeypatch):
    """Seed the worked-example ledger on top of the standard seed."""
    reset = pair.reset

    def reset_with_exchange():
        reset()
        group = (
            "(SELECT id FROM trading.bot_rebalancer_groups "
            f"WHERE account_id = {seed.USER_ACCOUNT} AND base_currency = 'USD')"
        )
        pgcluster.psql(
            f"UPDATE trading.bot_rebalancer_groups SET deal_exchange_enabled = true "
            f"WHERE account_id = {seed.USER_ACCOUNT} AND base_currency = 'USD'; "
            f"UPDATE trading.bots SET bot_rebalancer_enabled = true, "
            f"bot_rebalancer_target_pct = 40.0, "
            f"strategy_config = '{{\"max_concurrent_deals\": 10}}' "
            f"WHERE id = {seed.USER_BOT}; "
            + _clone_bot_sql(LENDER_BOT, "Lender B", 10.0, 5)
            + _clone_bot_sql(IDLE_BOT, "Idle C", 10.0, 20)
            + f"INSERT INTO trading.deal_exchange_events "
              f"(id, account_id, group_id, cycle_key, kind, borrower_bot_id, "
              f"borrower_points, dust_after, reverses_event_id, created_at) VALUES "
              f"(1, {seed.USER_ACCOUNT}, {group}, 'c1', 'borrow', {seed.USER_BOT}, "
              f"4, NULL, NULL, '{T0}'); "
              f"INSERT INTO trading.deal_exchange_legs "
              f"(id, event_id, lender_bot_id, slots, points, dust_spent, "
              f"dust_created, created_at) VALUES "
              f"(1, 1, {LENDER_BOT}, 2, 4, 0, 0, '{T0}'); "
              # A second account's own group + event, and a poison row
              # carrying the second account_id with the FIRST account's
              # group_id: neither may leak into USER_ACCOUNT's reads.
              f"INSERT INTO trading.bot_rebalancer_groups "
              f"(account_id, base_currency, max_total_pct, "
              f"overweight_tolerance_pct, enabled, deal_exchange_enabled) VALUES "
              f"({seed.ADMIN_ACCOUNT}, 'USD', 100.0, 5.0, true, true); "
              f"INSERT INTO trading.deal_exchange_events "
              f"(id, account_id, group_id, cycle_key, kind, borrower_bot_id, "
              f"borrower_points, dust_after, reverses_event_id, created_at) VALUES "
              f"(2, {seed.ADMIN_ACCOUNT}, "
              f"(SELECT id FROM trading.bot_rebalancer_groups "
              f"WHERE account_id = {seed.ADMIN_ACCOUNT} AND base_currency = 'USD'), "
              f"'c1', 'borrow', {seed.ADMIN_BOT}, 99, NULL, NULL, '{T0}'), "
              f"(3, {seed.ADMIN_ACCOUNT}, {group}, 'c9', 'borrow', "
              f"{seed.ADMIN_BOT}, 99, NULL, NULL, '{T0}');",
            pair.run_db,
        )

    monkeypatch.setattr(pair, "reset", reset_with_exchange)
    return pair


@pytest.mark.covers(REBAL_GET)
def test_rebalancer_get_deal_exchange_worked_example(exchange_group):
    pair = exchange_group
    result = pair.call("GET", "/api/bots/rebalancer", token=seed.token(seed.USER_ID),
                       params={"account_id": seed.USER_ACCOUNT})
    result.assert_same()
    for side in (result.py.json, result.rs.json):
        groups = {g["base_currency"]: g for g in side}
        usd = groups["USD"]
        assert usd["deal_exchange_enabled"] is True
        bots = {b["id"]: b for b in usd["bots"]}
        a, b, c = bots[seed.USER_BOT], bots[LENDER_BOT], bots[IDLE_BOT]
        assert a["deal_exchange_net_slots"] == 1
        assert a["deal_exchange_points_gained"] == pytest.approx(4.0)
        assert a["deal_exchange_points_surrendered"] == pytest.approx(0.0)
        assert a["deal_exchange_dust_balance"] == pytest.approx(0.0)
        assert a["deal_exchange_effective_pct"] == pytest.approx(44.0)
        assert a["configured_max_deals"] == 10
        assert a["effective_max_deals"] == 11
        assert b["deal_exchange_net_slots"] == -2
        assert b["deal_exchange_points_surrendered"] == pytest.approx(4.0)
        assert b["deal_exchange_effective_pct"] == pytest.approx(6.0)
        assert b["configured_max_deals"] == 5
        assert b["effective_max_deals"] == 3
        assert c["deal_exchange_net_slots"] == 0
        assert c["deal_exchange_effective_pct"] == pytest.approx(10.0)
        assert c["effective_max_deals"] == 20


@pytest.mark.covers(LEDGER_GET)
def test_rebalancer_ledger_lists_events_with_legs(exchange_group):
    pair = exchange_group
    result = pair.call("GET", "/api/bots/rebalancer/ledger",
                       token=seed.token(seed.USER_ID),
                       params={"account_id": seed.USER_ACCOUNT})
    result.assert_same()
    for side in (result.py.json, result.rs.json):
        # Only the USER_ACCOUNT borrow: the ADMIN events (incl. the poison
        # row naming this group) never leak across accounts.
        assert side["total"] == 1
        assert side["limit"] == 50
        assert side["offset"] == 0
        (event,) = side["events"]
        assert event["kind"] == "borrow"
        assert event["base_currency"] == "USD"
        assert event["borrower_bot_id"] == seed.USER_BOT
        assert event["borrower_points"] == pytest.approx(4.0)
        assert event["dust_after"] is None
        assert event["reverses_event_id"] is None
        assert event["legs"] == [{
            "lender_bot_id": LENDER_BOT, "slots": 2,
            "points": pytest.approx(4.0), "dust_spent": pytest.approx(0.0),
            "dust_created": pytest.approx(0.0),
        }]


@pytest.fixture
def exchange_group_thirds(pair, monkeypatch):
    """The Q6 precision case seeded as a stored ledger: A (1% / max 3)
    borrowed one slot from B (2% / max 3); B surrendered 2/3 pts and
    holds 1/3 dust. The Numeric columns carry the rounded copies
    (0.333333 / 0.666667) and the *_frac columns (migration 122) the
    exact rationals — both stacks must derive the EXACT state (B dust
    1/3, effective 4/3 for both A and B), not the rounded one."""
    reset = pair.reset

    def reset_with_thirds():
        reset()
        group = (
            "(SELECT id FROM trading.bot_rebalancer_groups "
            f"WHERE account_id = {seed.USER_ACCOUNT} AND base_currency = 'USD')"
        )
        pgcluster.psql(
            f"UPDATE trading.bot_rebalancer_groups SET deal_exchange_enabled = true "
            f"WHERE account_id = {seed.USER_ACCOUNT} AND base_currency = 'USD'; "
            f"UPDATE trading.bots SET bot_rebalancer_enabled = true, "
            f"bot_rebalancer_target_pct = 1.0, "
            f"strategy_config = '{{\"max_concurrent_deals\": 3}}' "
            f"WHERE id = {seed.USER_BOT}; "
            + _clone_bot_sql(LENDER_BOT, "Lender B", 2.0, 3)
            + _clone_bot_sql(IDLE_BOT, "Idle C", 1.0, 3)
            + f"INSERT INTO trading.deal_exchange_events "
              f"(id, account_id, group_id, cycle_key, kind, borrower_bot_id, "
              f"borrower_points, borrower_points_frac, dust_after, "
              f"reverses_event_id, created_at) VALUES "
              f"(1, {seed.USER_ACCOUNT}, {group}, 'c1', 'borrow', {seed.USER_BOT}, "
              f"0.333333, '1/3', NULL, NULL, '{T0}'); "
              f"INSERT INTO trading.deal_exchange_legs "
              f"(id, event_id, lender_bot_id, slots, points, dust_spent, "
              f"dust_created, points_frac, dust_spent_frac, dust_created_frac, "
              f"created_at) VALUES "
              f"(1, 1, {LENDER_BOT}, 1, 0.666667, 0, 0.333333, "
              f"'2/3', '0', '1/3', '{T0}');",
            pair.run_db,
        )

    monkeypatch.setattr(pair, "reset", reset_with_thirds)
    return pair


@pytest.mark.covers(REBAL_GET)
def test_rebalancer_get_deal_exchange_thirds_exact(exchange_group_thirds):
    pair = exchange_group_thirds
    result = pair.call("GET", "/api/bots/rebalancer", token=<redacted>(seed.USER_ID),
                       params={"account_id": seed.USER_ACCOUNT})
    result.assert_same()
    third = pytest.approx(1.0 / 3.0)
    for side in (result.py.json, result.rs.json):
        groups = {g["base_currency"]: g for g in side}
        bots = {b["id"]: b for b in groups["USD"]["bots"]}
        a, b, c = bots[seed.USER_BOT], bots[LENDER_BOT], bots[IDLE_BOT]
        assert a["deal_exchange_net_slots"] == 1
        assert a["deal_exchange_points_gained"] == third
        assert a["deal_exchange_effective_pct"] == pytest.approx(4.0 / 3.0)
        assert a["effective_max_deals"] == 4
        assert b["deal_exchange_net_slots"] == -1
        assert b["deal_exchange_points_surrendered"] == pytest.approx(2.0 / 3.0)
        assert b["deal_exchange_dust_balance"] == third
        assert b["deal_exchange_effective_pct"] == pytest.approx(4.0 / 3.0)
        assert b["effective_max_deals"] == 2
        assert c["deal_exchange_net_slots"] == 0
        assert c["deal_exchange_effective_pct"] == pytest.approx(1.0)


@pytest.mark.covers(LEDGER_GET)
def test_rebalancer_ledger_thirds_exact(exchange_group_thirds):
    pair = exchange_group_thirds
    result = pair.call("GET", "/api/bots/rebalancer/ledger",
                       token=<redacted>(seed.USER_ID),
                       params={"account_id": seed.USER_ACCOUNT})
    result.assert_same()
    for side in (result.py.json, result.rs.json):
        (event,) = side["events"]
        assert event["borrower_points"] == pytest.approx(1.0 / 3.0)
        (leg,) = event["legs"]
        assert leg["points"] == pytest.approx(2.0 / 3.0)
        assert leg["dust_created"] == pytest.approx(1.0 / 3.0)


@pytest.mark.covers(LEDGER_GET)
def test_rebalancer_ledger_pagination(exchange_group):
    pair = exchange_group
    page = pair.call("GET", "/api/bots/rebalancer/ledger",
                     token=seed.token(seed.USER_ID),
                     params={"account_id": seed.USER_ACCOUNT,
                             "limit": 1, "offset": 1})
    page.assert_same()
    for side in (page.py.json, page.rs.json):
        assert side["total"] == 1
        assert side["events"] == []
        assert side["limit"] == 1
        assert side["offset"] == 1


@pytest.mark.covers(LEDGER_GET)
def test_rebalancer_ledger_inaccessible_account_404(exchange_group):
    pair = exchange_group
    pair.call("GET", "/api/bots/rebalancer/ledger", token=seed.token(seed.USER_ID),
              params={"account_id": seed.ADMIN_ACCOUNT}).assert_same()


@pytest.mark.covers(LEDGER_GET)
def test_rebalancer_ledger_requires_auth(exchange_group):
    pair = exchange_group
    pair.call("GET", "/api/bots/rebalancer/ledger",
              params={"account_id": seed.USER_ACCOUNT}).assert_same()
