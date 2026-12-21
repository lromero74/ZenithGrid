"""
Tests for backend/app/services/speculative/speculative_bucket_service.py

Cost-basis accounting for the account-level speculative bucket. Follows
the query+fixture pattern used in test_budget_calculator.py.
"""

import pytest

from app.models import Account, Bot, Position, User
from app.services.speculative.speculative_bucket_service import (
    _get_quote_currency,
    get_speculative_bucket_info,
    validate_speculative_entry,
)


# ---------------------------------------------------------------------------
# Fixture helpers
# ---------------------------------------------------------------------------


async def _make_user_account(db_session, *, email="spec@test.com",
                             allocation_pct=5.0, name="SpecAcct",
                             rebalance_enabled=False, min_balance_usd=0.0,
                             min_balance_btc=0.0, min_balance_eth=0.0,
                             min_balance_usdc=0.0, min_balance_usdt=0.0):
    user = User(email=email, hashed_password="hash", is_active=True)
    db_session.add(user)
    await db_session.flush()

    account = Account(
        user_id=user.id, name=name, type="cex",
        is_active=True, is_default=True,
        speculative_allocation_pct=allocation_pct,
        rebalance_enabled=rebalance_enabled,
        min_balance_usd=min_balance_usd,
        min_balance_btc=min_balance_btc,
        min_balance_eth=min_balance_eth,
        min_balance_usdc=min_balance_usdc,
        min_balance_usdt=min_balance_usdt,
    )
    db_session.add(account)
    await db_session.flush()
    return user, account


async def _make_bot(db_session, *, user, account, name="SpecBot",
                    is_speculative=True, extra_config=None,
                    product_id="BTC-USD"):
    # Store as JSON string "true"/"false" to match the enable_bidirectional
    # convention — PG vs SQLite extract JSON bools differently (see
    # speculative_bucket_service._speculative_bot_filter docstring).
    cfg = {"is_speculative": "true" if is_speculative else "false"}
    if extra_config:
        cfg.update(extra_config)
    bot = Bot(
        user_id=user.id, account_id=account.id,
        name=name, strategy_type="indicator_based",
        strategy_config=cfg,
        product_id=product_id,
        is_active=True,
    )
    db_session.add(bot)
    await db_session.flush()
    return bot


async def _make_position(db_session, *, bot, product_id="HYPE-USD",
                         total_quote_spent=50.0, status="open",
                         average_buy_price=1.0, total_base_acquired=None):
    pos = Position(
        bot_id=bot.id,
        account_id=bot.account_id,
        product_id=product_id,
        status=status,
        initial_quote_balance=total_quote_spent,
        max_quote_allowed=total_quote_spent,
        total_quote_spent=total_quote_spent,
        total_base_acquired=(total_base_acquired if total_base_acquired is not None
                             else total_quote_spent / max(average_buy_price, 1e-9)),
        average_buy_price=average_buy_price,
    )
    db_session.add(pos)
    await db_session.flush()
    return pos


# ---------------------------------------------------------------------------
# get_speculative_bucket_info
# ---------------------------------------------------------------------------


class TestGetSpeculativeBucketInfo:
    """Bucket snapshot math — cost-basis only, account-scoped."""

    @pytest.mark.asyncio
    async def test_empty_account_returns_full_headroom(self, db_session):
        """Happy path: no speculative bots yet → bucket is fully available."""
        user, account = await _make_user_account(db_session, allocation_pct=5.0)

        info = await get_speculative_bucket_info(
            db_session, account.id, aggregate_usd_value=10_000.0,
        )

        assert info["bucket_pct"] == 5.0
        assert info["bucket_usd"] == 500.0
        assert info["deployed_cost_basis_usd"] == 0.0
        assert info["available_usd"] == 500.0
        assert info["active_bot_count"] == 0
        assert info["open_position_count"] == 0

    @pytest.mark.asyncio
    async def test_one_bot_one_position_deducts_cost_basis(self, db_session):
        """Happy path: a single open position reduces headroom by its cost basis."""
        user, account = await _make_user_account(db_session, allocation_pct=5.0)
        bot = await _make_bot(db_session, user=user, account=account)
        await _make_position(db_session, bot=bot, total_quote_spent=50.0)

        info = await get_speculative_bucket_info(
            db_session, account.id, aggregate_usd_value=10_000.0,
        )

        assert info["bucket_usd"] == 500.0
        assert info["deployed_cost_basis_usd"] == 50.0
        assert info["available_usd"] == 450.0
        assert info["active_bot_count"] == 1
        assert info["open_position_count"] == 1

    @pytest.mark.asyncio
    async def test_winner_does_not_expand_headroom(self, db_session):
        """Cost-basis semantics: a 2x winner still counts its original cost,
        NOT its mark-to-market value. This is the whole point of the bucket."""
        user, account = await _make_user_account(db_session, allocation_pct=5.0)
        bot = await _make_bot(db_session, user=user, account=account)
        # Cost basis = 100; current price doubled (average_buy_price=1.0,
        # base_acquired=100 → notional value at 2x = 200). But bucket math
        # should still say 100 is deployed.
        await _make_position(
            db_session, bot=bot, total_quote_spent=100.0,
            average_buy_price=1.0, total_base_acquired=100.0,
        )

        info = await get_speculative_bucket_info(
            db_session, account.id, aggregate_usd_value=10_000.0,
        )

        assert info["deployed_cost_basis_usd"] == 100.0  # not 200
        assert info["available_usd"] == 400.0  # 500 - 100, not 500 - 200

    @pytest.mark.asyncio
    async def test_multi_bot_aggregates_cost_basis(self, db_session):
        """Two speculative bots on the same account → their cost bases sum."""
        user, account = await _make_user_account(db_session, allocation_pct=5.0)
        bot_a = await _make_bot(db_session, user=user, account=account, name="A")
        bot_b = await _make_bot(db_session, user=user, account=account, name="B")

        await _make_position(db_session, bot=bot_a, total_quote_spent=75.0)
        await _make_position(db_session, bot=bot_a, total_quote_spent=25.0,
                             product_id="DOGE-USD")
        await _make_position(db_session, bot=bot_b, total_quote_spent=150.0,
                             product_id="SOL-USD")

        info = await get_speculative_bucket_info(
            db_session, account.id, aggregate_usd_value=10_000.0,
        )

        assert info["deployed_cost_basis_usd"] == 250.0  # 75 + 25 + 150
        assert info["available_usd"] == 250.0  # 500 - 250
        assert info["active_bot_count"] == 2
        assert info["open_position_count"] == 3

    @pytest.mark.asyncio
    async def test_non_speculative_bots_excluded(self, db_session):
        """A bot without is_speculative=true must not contribute to the bucket."""
        user, account = await _make_user_account(db_session, allocation_pct=5.0)
        spec_bot = await _make_bot(db_session, user=user, account=account,
                                   name="Spec", is_speculative=True)
        plain_bot = await _make_bot(db_session, user=user, account=account,
                                    name="Plain", is_speculative=False)

        await _make_position(db_session, bot=spec_bot, total_quote_spent=50.0)
        await _make_position(db_session, bot=plain_bot, total_quote_spent=500.0,
                             product_id="BTC-USD")

        info = await get_speculative_bucket_info(
            db_session, account.id, aggregate_usd_value=10_000.0,
        )

        assert info["deployed_cost_basis_usd"] == 50.0
        assert info["active_bot_count"] == 1
        assert info["open_position_count"] == 1

    @pytest.mark.asyncio
    async def test_closed_positions_excluded(self, db_session):
        """Only open positions count toward deployed cost basis."""
        user, account = await _make_user_account(db_session, allocation_pct=5.0)
        bot = await _make_bot(db_session, user=user, account=account)
        await _make_position(db_session, bot=bot, total_quote_spent=50.0, status="open")
        await _make_position(db_session, bot=bot, total_quote_spent=1000.0,
                             status="closed", product_id="OLD-USD")

        info = await get_speculative_bucket_info(
            db_session, account.id, aggregate_usd_value=10_000.0,
        )

        assert info["deployed_cost_basis_usd"] == 50.0
        assert info["open_position_count"] == 1

    @pytest.mark.asyncio
    async def test_account_isolation(self, db_session):
        """A speculative bot on account B must not affect account A's bucket."""
        user_a, account_a = await _make_user_account(
            db_session, email="a@test.com", allocation_pct=5.0, name="A",
        )
        user_b, account_b = await _make_user_account(
            db_session, email="b@test.com", allocation_pct=5.0, name="B",
        )
        bot_a = await _make_bot(db_session, user=user_a, account=account_a, name="BotA")
        bot_b = await _make_bot(db_session, user=user_b, account=account_b, name="BotB")

        await _make_position(db_session, bot=bot_a, total_quote_spent=100.0)
        await _make_position(db_session, bot=bot_b, total_quote_spent=400.0,
                             product_id="SOL-USD")

        info_a = await get_speculative_bucket_info(
            db_session, account_a.id, aggregate_usd_value=10_000.0,
        )
        info_b = await get_speculative_bucket_info(
            db_session, account_b.id, aggregate_usd_value=10_000.0,
        )

        assert info_a["deployed_cost_basis_usd"] == 100.0
        assert info_b["deployed_cost_basis_usd"] == 400.0

    @pytest.mark.asyncio
    async def test_zero_allocation_gives_zero_bucket(self, db_session):
        """Edge case: user hasn't configured an allocation — bucket is 0."""
        user, account = await _make_user_account(db_session, allocation_pct=0.0)

        info = await get_speculative_bucket_info(
            db_session, account.id, aggregate_usd_value=10_000.0,
        )

        assert info["bucket_pct"] == 0.0
        assert info["bucket_usd"] == 0.0
        assert info["available_usd"] == 0.0

    @pytest.mark.asyncio
    async def test_btc_quote_cost_basis_converted_to_usd(self, db_session):
        """A BTC-quote bot's cost basis must be multiplied by btc_usd_price."""
        user, account = await _make_user_account(db_session, allocation_pct=5.0)
        bot = await _make_bot(db_session, user=user, account=account)
        # 0.001 BTC cost basis; at $100k/BTC → $100 USD
        await _make_position(db_session, bot=bot, product_id="ETH-BTC",
                             total_quote_spent=0.001, average_buy_price=0.05)

        info = await get_speculative_bucket_info(
            db_session, account.id, aggregate_usd_value=10_000.0,
            btc_usd_price=100_000.0,
        )

        assert info["deployed_cost_basis_usd"] == pytest.approx(100.0)

    @pytest.mark.asyncio
    async def test_eth_quote_cost_basis_converted_to_usd(self, db_session):
        """An ETH-quote bot's cost basis must be multiplied by eth_usd_price."""
        user, account = await _make_user_account(db_session, allocation_pct=5.0)
        bot = await _make_bot(db_session, user=user, account=account)
        # 0.5 ETH cost basis; at $2000/ETH → $1000 USD
        await _make_position(db_session, bot=bot, product_id="LINK-ETH",
                             total_quote_spent=0.5, average_buy_price=0.01)

        info = await get_speculative_bucket_info(
            db_session, account.id, aggregate_usd_value=10_000.0,
            eth_usd_price=2000.0,
        )

        assert info["deployed_cost_basis_usd"] == pytest.approx(1000.0)

    @pytest.mark.asyncio
    async def test_multi_currency_quote_prices_dict(self, db_session):
        """quote_prices dict allows simultaneous multi-currency conversion."""
        user, account = await _make_user_account(db_session, allocation_pct=5.0)
        bot = await _make_bot(db_session, user=user, account=account)
        # 100 USD + 0.001 BTC ($100) + 0.05 ETH ($100) = $300 USD
        await _make_position(db_session, bot=bot, product_id="HYPE-USD", total_quote_spent=100.0)
        await _make_position(db_session, bot=bot, product_id="ETH-BTC", total_quote_spent=0.001)
        await _make_position(db_session, bot=bot, product_id="LINK-ETH", total_quote_spent=0.05)

        info = await get_speculative_bucket_info(
            db_session, account.id, aggregate_usd_value=10_000.0,
            quote_prices={"BTC-USD": 100_000.0, "ETH-USD": 2000.0},
        )

        assert info["deployed_cost_basis_usd"] == pytest.approx(300.0)
        assert info["available_usd"] == pytest.approx(200.0)

    @pytest.mark.asyncio
    async def test_unsupported_quote_currency_fallback(self, db_session):
        """Unknown quotes without price fall back to raw number and log warning."""
        user, account = await _make_user_account(db_session, allocation_pct=5.0)
        bot = await _make_bot(db_session, user=user, account=account)
        await _make_position(db_session, bot=bot, product_id="SOL-EUR", total_quote_spent=50.0)

        info = await get_speculative_bucket_info(
            db_session, account.id, aggregate_usd_value=10_000.0,
        )

        assert info["deployed_cost_basis_usd"] == pytest.approx(50.0)


# ---------------------------------------------------------------------------
# validate_speculative_entry
# ---------------------------------------------------------------------------


class TestValidateSpeculativeEntry:
    @pytest.mark.asyncio
    async def test_allowed_when_bucket_has_room(self, db_session):
        user, account = await _make_user_account(db_session, allocation_pct=5.0)
        bot = await _make_bot(db_session, user=user, account=account)

        allowed, reason = await validate_speculative_entry(
            db_session, bot, intended_cost_basis_usd=50.0,
            aggregate_usd_value=10_000.0,
        )

        assert allowed is True
        assert reason == ""

    @pytest.mark.asyncio
    async def test_blocked_when_bucket_full(self, db_session):
        """500 bucket - 450 deployed = 50 available; requesting 100 must fail."""
        user, account = await _make_user_account(db_session, allocation_pct=5.0)
        bot = await _make_bot(db_session, user=user, account=account)
        await _make_position(db_session, bot=bot, total_quote_spent=450.0)

        allowed, reason = await validate_speculative_entry(
            db_session, bot, intended_cost_basis_usd=100.0,
            aggregate_usd_value=10_000.0,
        )

        assert allowed is False
        assert "Speculative bucket full" in reason
        assert "100.00" in reason
        assert "50.00" in reason  # available

    @pytest.mark.asyncio
    async def test_blocked_when_no_bucket_configured(self, db_session):
        """allocation_pct=0 → always blocked with an actionable message."""
        user, account = await _make_user_account(db_session, allocation_pct=0.0)
        bot = await _make_bot(db_session, user=user, account=account)

        allowed, reason = await validate_speculative_entry(
            db_session, bot, intended_cost_basis_usd=10.0,
            aggregate_usd_value=10_000.0,
        )

        assert allowed is False
        assert "not configured" in reason.lower()

    @pytest.mark.asyncio
    async def test_allowed_when_intended_is_zero(self, db_session):
        """Edge case: a zero-cost-basis request is trivially allowed —
        downstream budget checks decide on the real order size."""
        user, account = await _make_user_account(db_session, allocation_pct=5.0)
        bot = await _make_bot(db_session, user=user, account=account)

        allowed, reason = await validate_speculative_entry(
            db_session, bot, intended_cost_basis_usd=0.0,
            aggregate_usd_value=10_000.0,
        )

        assert allowed is True
        assert reason == ""

    @pytest.mark.asyncio
    async def test_exact_headroom_allowed(self, db_session):
        """Boundary: intended == available must be allowed (<=, not <)."""
        user, account = await _make_user_account(db_session, allocation_pct=5.0)
        bot = await _make_bot(db_session, user=user, account=account)

        allowed, reason = await validate_speculative_entry(
            db_session, bot, intended_cost_basis_usd=500.0,  # exactly matches bucket
            aggregate_usd_value=10_000.0,
        )

        assert allowed is True


class TestRebalanceFloorWarning:
    """The bucket card surfaces a warning when the rebalancer's USD floor is
    set too low relative to the per-slot budget. If it is, the rebalancer can
    drain free cash out from under the speculative bot between entries, even
    though the bucket itself still shows headroom.

    Threshold: min_balance_usd must be at least 2x per_slot_budget_usd. That
    multiple is a rule of thumb — one slot's worth plus a cushion for fees
    and the next candidate entry. See accounts settings + PRP §F.
    """

    @pytest.mark.asyncio
    async def test_no_warning_when_rebalance_disabled(self, db_session):
        """If rebalance is off, min_balance_usd doesn't kick in → no warning
        regardless of its value."""
        user, account = await _make_user_account(
            db_session, allocation_pct=5.0,
            rebalance_enabled=False, min_balance_usd=0.0,
        )
        await _make_bot(db_session, user=user, account=account)

        info = await get_speculative_bucket_info(
            db_session, account.id, aggregate_usd_value=10_000.0,
        )

        codes = {w["code"] for w in info["warnings"]}
        assert "rebalance_floor_too_low" not in codes

    @pytest.mark.asyncio
    async def test_warning_when_floor_below_two_slots(self, db_session):
        """Rebalance on, per-slot=500, floor=100 → warn."""
        user, account = await _make_user_account(
            db_session, allocation_pct=5.0,
            rebalance_enabled=True, min_balance_usd=100.0,
        )
        # One bot with max_concurrent_deals=1 → per_slot_budget = bucket_usd.
        await _make_bot(db_session, user=user, account=account)

        info = await get_speculative_bucket_info(
            db_session, account.id, aggregate_usd_value=10_000.0,
        )

        codes = {w["code"] for w in info["warnings"]}
        assert "rebalance_floor_too_low" in codes
        warn = next(w for w in info["warnings"]
                    if w["code"] == "rebalance_floor_too_low")
        # Message must tell the user what the floor IS and what it SHOULD be.
        assert "100" in warn["message"]
        assert "1000" in warn["message"]  # 2x per-slot of 500

    @pytest.mark.asyncio
    async def test_no_warning_when_floor_meets_threshold(self, db_session):
        """Rebalance on, per-slot=500, floor=1000 → no warning (exactly 2x)."""
        user, account = await _make_user_account(
            db_session, allocation_pct=5.0,
            rebalance_enabled=True, min_balance_usd=1000.0,
        )
        await _make_bot(db_session, user=user, account=account)

        info = await get_speculative_bucket_info(
            db_session, account.id, aggregate_usd_value=10_000.0,
        )

        codes = {w["code"] for w in info["warnings"]}
        assert "rebalance_floor_too_low" not in codes

    @pytest.mark.asyncio
    async def test_no_warning_when_no_bucket_configured(self, db_session):
        """If bucket_pct is 0 there are no speculative entries to protect,
        so do not pester the user about their rebalance floor."""
        user, account = await _make_user_account(
            db_session, allocation_pct=0.0,
            rebalance_enabled=True, min_balance_usd=0.0,
        )

        info = await get_speculative_bucket_info(
            db_session, account.id, aggregate_usd_value=10_000.0,
        )

        codes = {w["code"] for w in info["warnings"]}
        assert "rebalance_floor_too_low" not in codes

    @pytest.mark.asyncio
    async def test_no_warning_when_target_is_100pct_usd(self, db_session):
        """A ~100% USD rebalance target only converts INTO USD, never drains it,
        so the floor warning must not fire even with a $0 USD floor."""
        user, account = await _make_user_account(
            db_session, allocation_pct=5.0,
            rebalance_enabled=True, min_balance_usd=0.0,
        )
        account.rebalance_target_usd_pct = 100.0
        account.rebalance_target_btc_pct = 0.0
        account.rebalance_target_eth_pct = 0.0
        account.rebalance_target_usdc_pct = 0.0
        account.rebalance_target_usdt_pct = 0.0
        await db_session.flush()
        await _make_bot(db_session, user=user, account=account)

        info = await get_speculative_bucket_info(
            db_session, account.id, aggregate_usd_value=10_000.0,
        )
        codes = {w["code"] for w in info["warnings"]}
        assert "rebalance_floor_too_low" not in codes

    @pytest.mark.asyncio
    async def test_no_warning_when_no_speculative_bots_exist(self, db_session):
        """Requirement A: If user configured speculative_allocation_pct > 0 and
        rebalance is enabled with min_balance_usd=0, but there are NO speculative
        bots, warning must be suppressed."""
        user, account = await _make_user_account(
            db_session, allocation_pct=5.0,
            rebalance_enabled=True, min_balance_usd=0.0,
        )
        account.rebalance_target_usd_pct = 50.0
        account.rebalance_target_btc_pct = 50.0
        await db_session.flush()

        info = await get_speculative_bucket_info(
            db_session, account.id, aggregate_usd_value=10_000.0,
        )

        assert info["warnings"] == []

    @pytest.mark.asyncio
    async def test_no_warning_when_only_non_speculative_bots_exist(self, db_session):
        """Requirement A: If bots exist on account but none are speculative,
        suppress speculative rebalance floor warning."""
        user, account = await _make_user_account(
            db_session, allocation_pct=5.0,
            rebalance_enabled=True, min_balance_usd=0.0,
        )
        account.rebalance_target_usd_pct = 50.0
        account.rebalance_target_btc_pct = 50.0
        await db_session.flush()
        await _make_bot(db_session, user=user, account=account, is_speculative=False)

        info = await get_speculative_bucket_info(
            db_session, account.id, aggregate_usd_value=10_000.0,
        )

        assert info["warnings"] == []

    @pytest.mark.asyncio
    async def test_warning_when_btc_floor_too_low(self, db_session):
        """Requirement B: BTC-quoted bot with rebalance draining BTC and floor < 2x per-slot."""
        user, account = await _make_user_account(
            db_session, allocation_pct=5.0,
            rebalance_enabled=True, min_balance_btc=0.005,
        )
        account.rebalance_target_usd_pct = 50.0
        account.rebalance_target_btc_pct = 50.0
        await db_session.flush()
        bot = await _make_bot(db_session, user=user, account=account)
        bot.product_ids = ["ETH-BTC"]
        await db_session.flush()

        # per_slot_budget_usd = 500. At 100k/BTC, 2x per-slot = 0.01 BTC. floor=0.005 -> warn
        info = await get_speculative_bucket_info(
            db_session, account.id, aggregate_usd_value=10_000.0,
            btc_usd_price=100_000.0,
        )

        codes = {w["code"] for w in info["warnings"]}
        assert "rebalance_floor_too_low_btc" in codes
        warn = next(w for w in info["warnings"] if w["code"] == "rebalance_floor_too_low_btc")
        assert "0.0050 BTC" in warn["message"]
        assert "0.0100 BTC" in warn["message"]

    @pytest.mark.asyncio
    async def test_no_warning_when_btc_floor_meets_threshold(self, db_session):
        """Requirement B: BTC-quoted bot with min_balance_btc >= 2x per-slot -> no warning."""
        user, account = await _make_user_account(
            db_session, allocation_pct=5.0,
            rebalance_enabled=True, min_balance_btc=0.015,
        )
        account.rebalance_target_usd_pct = 50.0
        account.rebalance_target_btc_pct = 50.0
        await db_session.flush()
        bot = await _make_bot(db_session, user=user, account=account)
        bot.product_ids = ["ETH-BTC"]
        await db_session.flush()

        info = await get_speculative_bucket_info(
            db_session, account.id, aggregate_usd_value=10_000.0,
            btc_usd_price=100_000.0,
        )

        codes = {w["code"] for w in info["warnings"]}
        assert "rebalance_floor_too_low_btc" not in codes

    @pytest.mark.asyncio
    async def test_warning_when_eth_floor_too_low(self, db_session):
        """Requirement B: ETH-quoted bot with rebalance draining ETH and floor < 2x per-slot."""
        user, account = await _make_user_account(
            db_session, allocation_pct=5.0,
            rebalance_enabled=True, min_balance_eth=0.1,
        )
        account.rebalance_target_usd_pct = 50.0
        account.rebalance_target_eth_pct = 50.0
        await db_session.flush()
        bot = await _make_bot(db_session, user=user, account=account)
        bot.product_ids = ["LINK-ETH"]
        await db_session.flush()

        # per_slot_budget_usd = 500. At 2000/ETH, 2x per-slot = 0.5 ETH. floor=0.1 -> warn
        info = await get_speculative_bucket_info(
            db_session, account.id, aggregate_usd_value=10_000.0,
            eth_usd_price=2000.0,
        )

        codes = {w["code"] for w in info["warnings"]}
        assert "rebalance_floor_too_low_eth" in codes
        warn = next(w for w in info["warnings"] if w["code"] == "rebalance_floor_too_low_eth")
        assert "0.1000 ETH" in warn["message"]
        assert "0.5000 ETH" in warn["message"]

    @pytest.mark.asyncio
    async def test_no_warning_when_eth_floor_meets_threshold(self, db_session):
        """Requirement B: ETH-quoted bot with min_balance_eth >= 2x per-slot -> no warning."""
        user, account = await _make_user_account(
            db_session, allocation_pct=5.0,
            rebalance_enabled=True, min_balance_eth=0.6,
        )
        account.rebalance_target_usd_pct = 50.0
        account.rebalance_target_eth_pct = 50.0
        await db_session.flush()
        bot = await _make_bot(db_session, user=user, account=account)
        bot.product_ids = ["LINK-ETH"]
        await db_session.flush()

        info = await get_speculative_bucket_info(
            db_session, account.id, aggregate_usd_value=10_000.0,
            eth_usd_price=2000.0,
        )

        codes = {w["code"] for w in info["warnings"]}
        assert "rebalance_floor_too_low_eth" not in codes

    @pytest.mark.asyncio
    async def test_warnings_field_is_always_a_list(self, db_session):
        """Shape contract: warnings is always a list, never missing or null."""
        user, account = await _make_user_account(db_session, allocation_pct=5.0)

        info = await get_speculative_bucket_info(
            db_session, account.id, aggregate_usd_value=10_000.0,
        )

        assert "warnings" in info
        assert isinstance(info["warnings"], list)


# ---------------------------------------------------------------------------
# realized_pnl_usd — backend-owned aggregate (code-quality FE M2)
# ---------------------------------------------------------------------------


class TestRealizedSpeculativePnl:
    """info["realized_pnl_usd"] sums profit_usd over the account's CLOSED
    positions whose strategy snapshot flags them speculative — the sum the
    Dashboard card used to compute client-side over a capped fetch."""

    async def _closed_position(self, db_session, *, bot, profit_usd,
                               snapshot, status="closed"):
        pos = Position(
            bot_id=bot.id,
            account_id=bot.account_id,
            product_id="HYPE-USD",
            status=status,
            initial_quote_balance=50.0,
            max_quote_allowed=50.0,
            total_quote_spent=50.0,
            total_base_acquired=50.0,
            average_buy_price=1.0,
            profit_usd=profit_usd,
            strategy_config_snapshot=snapshot,
        )
        db_session.add(pos)
        await db_session.flush()
        return pos

    @pytest.mark.asyncio
    async def test_sums_only_speculative_closed_positions(self, db_session):
        user, account = await _make_user_account(db_session, allocation_pct=5.0)
        bot = await _make_bot(db_session, user=user, account=account)
        await self._closed_position(db_session, bot=bot, profit_usd=45.0,
                                    snapshot={"is_speculative": "true"})
        await self._closed_position(db_session, bot=bot, profit_usd=-12.0,
                                    snapshot={"is_speculative": "true"})
        await self._closed_position(db_session, bot=bot, profit_usd=800.0,
                                    snapshot={})

        info = await get_speculative_bucket_info(
            db_session, account.id, aggregate_usd_value=10_000.0,
        )

        assert info["realized_pnl_usd"] == 33.0

    @pytest.mark.asyncio
    async def test_open_positions_are_excluded(self, db_session):
        user, account = await _make_user_account(db_session, allocation_pct=5.0)
        bot = await _make_bot(db_session, user=user, account=account)
        await self._closed_position(db_session, bot=bot, profit_usd=500.0,
                                    snapshot={"is_speculative": "true"},
                                    status="open")

        info = await get_speculative_bucket_info(
            db_session, account.id, aggregate_usd_value=10_000.0,
        )

        assert info["realized_pnl_usd"] == 0.0

    @pytest.mark.asyncio
    async def test_other_accounts_do_not_bleed_in(self, db_session):
        """Same user, second account (and a different user's account):
        their speculative closes never enter this account's total."""
        user, account = await _make_user_account(db_session, allocation_pct=5.0)
        bot = await _make_bot(db_session, user=user, account=account)
        await self._closed_position(db_session, bot=bot, profit_usd=10.0,
                                    snapshot={"is_speculative": "true"})

        _, account2 = await _make_user_account(
            db_session, email="second@test.com", allocation_pct=5.0, name="Second",
        )
        bot2 = await _make_bot(db_session, user=user, account=account2, name="SpecBot2")
        await self._closed_position(db_session, bot=bot2, profit_usd=999.0,
                                    snapshot={"is_speculative": "true"})

        other_user, account3 = await _make_user_account(
            db_session, email="other@test.com", allocation_pct=5.0, name="Other",
        )
        bot3 = await _make_bot(db_session, user=other_user, account=account3)
        await self._closed_position(db_session, bot=bot3, profit_usd=777.0,
                                    snapshot={"is_speculative": "true"})

        info = await get_speculative_bucket_info(
            db_session, account.id, aggregate_usd_value=10_000.0,
        )
        info2 = await get_speculative_bucket_info(
            db_session, account2.id, aggregate_usd_value=10_000.0,
        )

        assert info["realized_pnl_usd"] == 10.0
        assert info2["realized_pnl_usd"] == 999.0


# ---------------------------------------------------------------------------
# _get_quote_currency — delegates to app.currency_utils, USD-safe fallback
# ---------------------------------------------------------------------------


class TestGetQuoteCurrency:
    def test_usd_pair_returns_usd(self):
        assert _get_quote_currency("BTC-USD") == "USD"

    def test_btc_pair_returns_btc(self):
        assert _get_quote_currency("ETH-BTC") == "BTC"

    def test_lowercase_pair_is_normalized(self):
        assert _get_quote_currency("link-eth") == "ETH"

    def test_missing_pair_defaults_to_usd(self):
        assert _get_quote_currency(None) == "USD"
        assert _get_quote_currency("") == "USD"
        assert _get_quote_currency("MALFORMED") == "USD"
