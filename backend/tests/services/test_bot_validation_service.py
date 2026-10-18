"""
Tests for backend/app/services/bot_validation_service.py

Tests quote currency validation, AI market focus auto-correction,
and bidirectional budget configuration validation.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.exceptions import ValidationError

from app.services.bot_validation_service import (
    apply_quote_currency_to_strategy_config,
    auto_correct_market_focus,
    validate_quote_currency,
    validate_strategy_config_bounds,
)
from app.strategies import StrategyDefinition, StrategyParameter, StrategyRegistry


def _fake_definition():
    return StrategyDefinition(
        id="indicator_based", name="X", description="x",
        parameters=[
            StrategyParameter(name="scale", display_name="Scale", description="",
                              type="float", default=1.0, min_value=1.0, max_value=5.0),
            StrategyParameter(name="count", display_name="Count", description="",
                              type="int", default=3, min_value=0, max_value=50),
            StrategyParameter(name="mode", display_name="Mode", description="",
                              type="string", default="a", options=["a", "b"]),
            StrategyParameter(name="freeform", display_name="Free", description="",
                              type="float", default=0.0),  # no bounds
        ],
    )


class TestValidateStrategyConfigBounds:
    def setup_method(self):
        self._orig = StrategyRegistry.get_definition
        StrategyRegistry.get_definition = staticmethod(lambda _t: _fake_definition())

    def teardown_method(self):
        StrategyRegistry.get_definition = self._orig

    def test_in_range_config_passes(self):
        validate_strategy_config_bounds("indicator_based", {"scale": 3.0, "count": 10, "mode": "b"})

    def test_none_or_empty_config_is_noop(self):
        validate_strategy_config_bounds("indicator_based", None)
        validate_strategy_config_bounds("indicator_based", {})

    def test_unknown_keys_ignored(self):
        # budget / grace / etc. are not declared params — must not be rejected.
        validate_strategy_config_bounds("indicator_based", {"budget_percentage": 150, "grace": 9})

    @pytest.mark.parametrize("cfg,needle", [
        ({"scale": 1e10}, "≤ 5.0"),
        ({"scale": 0.0}, "≥ 1.0"),
        ({"count": -1}, "≥ 0"),
        ({"scale": float("inf")}, "finite"),
        ({"scale": "big"}, "expected a number"),
        ({"scale": True}, "expected a number"),  # bool is not a valid number
        ({"mode": "z"}, "one of"),
    ])
    def test_out_of_bounds_rejected(self, cfg, needle):
        with pytest.raises(ValidationError) as exc:
            validate_strategy_config_bounds("indicator_based", cfg)
        assert needle in str(exc.value)

    def test_freeform_param_without_bounds_accepts_any_finite(self):
        validate_strategy_config_bounds("indicator_based", {"freeform": 1e9})

    def test_unknown_strategy_does_not_raise(self):
        StrategyRegistry.get_definition = staticmethod(
            lambda _t: (_ for _ in ()).throw(ValueError("nope"))
        )
        validate_strategy_config_bounds("nonexistent", {"scale": 999})

    def test_bidirectional_limit_tp_rejected(self):
        """Short/bidirectional + limit TP is not implemented — reject at validation."""
        from app.exceptions import ValidationError
        with pytest.raises(ValidationError, match="limit or post-only"):
            validate_strategy_config_bounds(
                "indicator_based",
                {
                    "enable_bidirectional": True,
                    "take_profit_order_type": "limit",
                },
            )

    def test_long_only_limit_tp_allowed(self):
        validate_strategy_config_bounds(
            "indicator_based",
            {"take_profit_order_type": "limit"},
        )

    @pytest.mark.parametrize("value", [True, False])
    def test_streaming_preference_accepts_booleans(self, value):
        validate_strategy_config_bounds("indicator_based", {"streaming_enabled": value})

    @pytest.mark.parametrize("value", ["true", "false", 1, 0, None, [], {}])
    def test_streaming_preference_rejects_non_booleans(self, value):
        with pytest.raises(ValidationError, match="streaming_enabled.*boolean"):
            validate_strategy_config_bounds("indicator_based", {"streaming_enabled": value})

    def test_dynamic_allocation_rejected(self):
        from app.exceptions import ValidationError
        with pytest.raises(ValidationError, match="not implemented"):
            validate_strategy_config_bounds(
                "indicator_based",
                {"enable_dynamic_allocation": True},
            )


class TestFixedBtcAmountValidation:
    """base_order_btc / safety_order_btc are legacy config keys read verbatim by
    the sizing math (they have no declared StrategyParameter). A non-numeric
    value must be rejected at save time (→ 4xx) instead of reaching arithmetic
    mid-deal."""

    def test_fixed_btc_accepts_positive_btc(self):
        validate_strategy_config_bounds(
            "indicator_based",
            {"base_order_type": "fixed_btc", "base_order_btc": 0.0001},
        )

    @pytest.mark.parametrize("value", [None, "abc", "10", -1, 0, True])
    def test_fixed_btc_rejects_non_positive_or_non_numeric(self, value):
        with pytest.raises(ValidationError):
            validate_strategy_config_bounds(
                "indicator_based",
                {"base_order_type": "fixed_btc", "base_order_btc": value},
            )

    def test_fixed_btc_rejects_missing_btc(self):
        with pytest.raises(ValidationError):
            validate_strategy_config_bounds(
                "indicator_based", {"base_order_type": "fixed_btc"},
            )

    def test_other_base_types_without_btc_unaffected(self):
        validate_strategy_config_bounds(
            "indicator_based", {"base_order_type": "percentage"},
        )

    @pytest.mark.parametrize("value", ["abc", None, True])
    def test_present_btc_must_be_numeric_even_when_unused(self, value):
        with pytest.raises(ValidationError):
            validate_strategy_config_bounds(
                "indicator_based",
                {"base_order_type": "fixed", "base_order_btc": value},
            )

    def test_fixed_usd_routes_through_declared_base_order_fixed(self):
        # fixed_usd uses base_order_fixed, already covered by the declared
        # param bounds loop, so a valid config still passes.
        validate_strategy_config_bounds(
            "indicator_based",
            {"base_order_type": "fixed_usd", "base_order_fixed": 25.0},
        )

    def test_safety_fixed_btc_autocalc_does_not_require_safety_btc(self):
        validate_strategy_config_bounds(
            "indicator_based",
            {"safety_order_type": "fixed_btc", "auto_calculate_order_sizes": True},
        )

    def test_safety_fixed_btc_manual_requires_positive_safety_btc(self):
        with pytest.raises(ValidationError):
            validate_strategy_config_bounds(
                "indicator_based",
                {"safety_order_type": "fixed_btc", "auto_calculate_order_sizes": False},
            )

    def test_safety_fixed_btc_manual_accepts_positive(self):
        validate_strategy_config_bounds(
            "indicator_based",
            {"safety_order_type": "fixed_btc", "auto_calculate_order_sizes": False,
             "safety_order_btc": 0.0002},
        )

    def test_safety_fixed_btc_manual_rejects_string(self):
        with pytest.raises(ValidationError):
            validate_strategy_config_bounds(
                "indicator_based",
                {"safety_order_type": "fixed_btc", "auto_calculate_order_sizes": False,
                 "safety_order_btc": "10"},
            )


# ---------------------------------------------------------------------------
# validate_quote_currency
# ---------------------------------------------------------------------------


class TestValidateQuoteCurrency:
    """Tests for validate_quote_currency()."""

    def test_single_usd_pair(self):
        """Happy path: single USD-quoted pair returns 'USD'."""
        result = validate_quote_currency(["BTC-USD"])
        assert result == "USD"

    def test_multiple_same_quote(self):
        """Happy path: multiple pairs with same quote returns that quote."""
        result = validate_quote_currency(["ETH-BTC", "SOL-BTC", "ADA-BTC"])
        assert result == "BTC"

    def test_empty_pairs_returns_none(self):
        """Edge case: empty list returns None."""
        result = validate_quote_currency([])
        assert result is None

    def test_pair_without_dash_ignored(self):
        """Edge case: pairs without dash separator are ignored."""
        result = validate_quote_currency(["ETHBTC"])
        assert result is None

    def test_mixed_quote_currencies_raises(self):
        """Failure: mixed quote currencies raises ValidationError."""
        with pytest.raises(ValidationError) as exc_info:
            validate_quote_currency(["ETH-BTC", "SOL-USD"])
        assert exc_info.value.status_code == 400
        assert "same quote currency" in exc_info.value.message

    def test_single_pair_no_dash(self):
        """Edge case: single pair without dash returns None (no quotes found)."""
        result = validate_quote_currency(["BTCUSD"])
        assert result is None

    def test_mixed_with_three_currencies_raises(self):
        """Failure: three different quote currencies also raises."""
        with pytest.raises(ValidationError) as exc_info:
            validate_quote_currency(["ETH-BTC", "SOL-USD", "ADA-USDC"])
        assert exc_info.value.status_code == 400

    def test_normalizes_quote_currency_to_uppercase(self):
        """Happy path: lower-case product IDs still derive an upper-case quote."""
        result = validate_quote_currency(["btc-usd", "eth-usd"])
        assert result == "USD"


class TestApplyQuoteCurrencyToStrategyConfig:
    """Tests for apply_quote_currency_to_strategy_config()."""

    def test_sets_quote_currency_from_pairs(self):
        """Happy path: derived quote overwrites stale config quote."""
        config = {"quote_currency": "USDC", "max_concurrent_deals": 10}

        result = apply_quote_currency_to_strategy_config(config, "USD")

        assert result["quote_currency"] == "USD"
        assert result["max_concurrent_deals"] == 10

    def test_returns_copy_without_quote_when_no_quote(self):
        """Edge case: no configured pairs leaves config otherwise unchanged."""
        config = {"max_concurrent_deals": 10}

        result = apply_quote_currency_to_strategy_config(config, None)

        assert result == config
        assert result is not config


# ---------------------------------------------------------------------------
# auto_correct_market_focus
# ---------------------------------------------------------------------------


class TestAutoCorrectMarketFocus:
    """Tests for auto_correct_market_focus()."""

    def test_corrects_mismatch(self):
        """Happy path: corrects market_focus when it doesn't match quote."""
        config = {"market_focus": "BTC"}
        auto_correct_market_focus("ai_autonomous", config, "USD")
        assert config["market_focus"] == "USD"

    def test_no_correction_when_matching(self):
        """Happy path: no change when market_focus matches quote."""
        config = {"market_focus": "USD"}
        auto_correct_market_focus("ai_autonomous", config, "USD")
        assert config["market_focus"] == "USD"

    def test_skips_non_ai_strategy(self):
        """Edge case: non-AI strategy is not corrected."""
        config = {"market_focus": "BTC"}
        auto_correct_market_focus("macd_dca", config, "USD")
        assert config["market_focus"] == "BTC"  # unchanged

    def test_skips_when_no_quote_currency(self):
        """Edge case: no quote currency means no correction."""
        config = {"market_focus": "BTC"}
        auto_correct_market_focus("ai_autonomous", config, None)
        assert config["market_focus"] == "BTC"  # unchanged

    def test_skips_when_no_market_focus_key(self):
        """Edge case: config without market_focus key is left alone."""
        config = {"other_key": "value"}
        auto_correct_market_focus("ai_autonomous", config, "USD")
        assert "market_focus" not in config

    def test_correction_with_entity_name(self):
        """Happy path: entity_name parameter works (for logging)."""
        config = {"market_focus": "BTC"}
        auto_correct_market_focus("ai_autonomous", config, "USD", entity_name="TestBot")
        assert config["market_focus"] == "USD"


# ---------------------------------------------------------------------------
# validate_bidirectional_budget_config
# (requires extensive mocking of exchange and budget_calculator)
# ---------------------------------------------------------------------------


class TestValidateBidirectionalBudgetConfig:
    """Tests for validate_bidirectional_budget_config()."""

    @pytest.mark.asyncio
    @patch("app.services.budget_calculator.validate_bidirectional_budget")
    @patch("app.services.exchange_service.get_exchange_client_for_account")
    async def test_happy_path_usd_bot(self, mock_get_exchange, mock_validate, db_session):
        """Happy path: valid bidirectional config returns required amounts."""
        mock_exchange = AsyncMock()
        mock_exchange.get_account = AsyncMock(return_value={
            "USD": 5000.0, "USDC": 0.0, "USDT": 0.0, "BTC": 0.5
        })

        async def _agg_quote(currency, bypass_cache=False):
            return {"USD": 10000.0, "BTC": 0.5}.get(currency, 0.0)
        mock_exchange.calculate_market_budget = AsyncMock(side_effect=_agg_quote)
        mock_exchange.get_btc_usd_price = AsyncMock(return_value=50000.0)
        mock_get_exchange.return_value = mock_exchange
        mock_validate.return_value = (True, "")

        bot = MagicMock()
        bot.strategy_config = {
            "long_budget_percentage": 60.0,
            "short_budget_percentage": 40.0,
        }
        bot.budget_percentage = 50.0
        bot.account_id = 1
        bot.id = 1

        from app.services.bot_validation_service import validate_bidirectional_budget_config
        required_usd, required_btc = await validate_bidirectional_budget_config(
            db_session, bot, quote_currency="USD", is_update=False
        )

        # bot_budget_usd = 10000 * 0.5 = 5000
        # required_usd = 5000 * 0.6 = 3000
        assert required_usd == pytest.approx(3000.0)
        # bot_budget_btc = 0.5 * 0.5 = 0.25
        # required_btc = 0.25 * 0.4 = 0.1
        assert required_btc == pytest.approx(0.1)

    @pytest.mark.asyncio
    async def test_budget_percentages_not_summing_to_100_raises(self, db_session):
        """Failure: long + short percentages not summing to 100 raises."""
        bot = MagicMock()
        bot.strategy_config = {
            "long_budget_percentage": 60.0,
            "short_budget_percentage": 30.0,  # 60 + 30 = 90, not 100
        }

        from app.services.bot_validation_service import validate_bidirectional_budget_config
        with pytest.raises(ValidationError) as exc_info:
            await validate_bidirectional_budget_config(
                db_session, bot, quote_currency="USD"
            )
        assert exc_info.value.status_code == 400
        assert "sum to 100%" in exc_info.value.message

    @pytest.mark.asyncio
    @patch("app.services.exchange_service.get_exchange_client_for_account")
    async def test_no_exchange_client_raises(self, mock_get_exchange, db_session):
        """Failure: missing exchange client raises ValidationError."""
        mock_get_exchange.return_value = None

        bot = MagicMock()
        bot.strategy_config = {
            "long_budget_percentage": 50.0,
            "short_budget_percentage": 50.0,
        }
        bot.account_id = 1

        from app.services.bot_validation_service import validate_bidirectional_budget_config
        with pytest.raises(ValidationError) as exc_info:
            await validate_bidirectional_budget_config(
                db_session, bot, quote_currency="USD"
            )
        assert exc_info.value.status_code == 400

    @pytest.mark.asyncio
    @patch("app.services.exchange_service.get_exchange_client_for_account")
    async def test_zero_budget_percentage_raises(self, mock_get_exchange, db_session):
        """Failure: zero budget_percentage raises ValidationError."""
        mock_exchange = AsyncMock()
        mock_exchange.get_account = AsyncMock(return_value={
            "USD": 5000.0, "USDC": 0.0, "USDT": 0.0, "BTC": 0.5
        })

        async def _agg_quote(currency, bypass_cache=False):
            return {"USD": 10000.0, "BTC": 0.5}.get(currency, 0.0)
        mock_exchange.calculate_market_budget = AsyncMock(side_effect=_agg_quote)
        mock_exchange.get_btc_usd_price = AsyncMock(return_value=50000.0)
        mock_get_exchange.return_value = mock_exchange

        bot = MagicMock()
        bot.strategy_config = {
            "long_budget_percentage": 50.0,
            "short_budget_percentage": 50.0,
        }
        bot.budget_percentage = 0.0
        bot.account_id = 1

        from app.services.bot_validation_service import validate_bidirectional_budget_config
        with pytest.raises(ValidationError) as exc_info:
            await validate_bidirectional_budget_config(
                db_session, bot, quote_currency="USD"
            )
        assert exc_info.value.status_code == 400
        assert "Budget percentage must be > 0" in exc_info.value.message

    @pytest.mark.asyncio
    @patch("app.services.budget_calculator.validate_bidirectional_budget")
    @patch("app.services.exchange_service.get_exchange_client_for_account")
    async def test_insufficient_funds_raises(self, mock_get_exchange, mock_validate, db_session):
        """Failure: validate_bidirectional_budget returning invalid raises."""
        mock_exchange = AsyncMock()
        mock_exchange.get_account = AsyncMock(return_value={
            "USD": 100.0, "USDC": 0.0, "USDT": 0.0, "BTC": 0.001
        })

        async def _agg_quote(currency, bypass_cache=False):
            return {"USD": 1000.0, "BTC": 0.001}.get(currency, 0.0)
        mock_exchange.calculate_market_budget = AsyncMock(side_effect=_agg_quote)
        mock_exchange.get_btc_usd_price = AsyncMock(return_value=50000.0)
        mock_get_exchange.return_value = mock_exchange
        mock_validate.return_value = (False, "Insufficient USD for long side.")

        bot = MagicMock()
        bot.strategy_config = {
            "long_budget_percentage": 50.0,
            "short_budget_percentage": 50.0,
        }
        bot.budget_percentage = 100.0
        bot.account_id = 1
        bot.id = 1

        from app.services.bot_validation_service import validate_bidirectional_budget_config
        with pytest.raises(ValidationError) as exc_info:
            await validate_bidirectional_budget_config(
                db_session, bot, quote_currency="USD"
            )
        assert exc_info.value.status_code == 400
        assert "Insufficient USD" in exc_info.value.message


# ---------------------------------------------------------------------------
# per-safety-order overrides + grace-budget cap (T-so-per-order-backend)
# ---------------------------------------------------------------------------


def _so_cfg(**over):
    cfg = {"max_safety_orders": 3, "grace_safety_orders": 1}
    cfg.update(over)
    return cfg


def _override(order_number, mode="custom", conditions=None):
    return {"order_number": order_number, "mode": mode,
            "conditions": conditions if conditions is not None else [
                {"id": "c9", "type": "rsi", "operator": "less_than",
                 "value": 30, "timeframe": "FIVE_MINUTE"}]}


class TestSafetyOrderOverridesValidation:
    def test_absent_keys_pass_through(self):
        validate_strategy_config_bounds("indicator_based", _so_cfg())

    def test_valid_overrides_and_budgets_pass(self):
        validate_strategy_config_bounds("indicator_based", _so_cfg(
            safety_order_overrides=[
                {"order_number": 2, "mode": "escalate",
                 "conditions": [
                     {"id": "c1", "type": "rsi", "operator": "less_than",
                      "value": 30, "timeframe": "ONE_HOUR"}]},
                _override(3),
            ],
            grace_budget_pct=25.0,
            grace_budget_pct_by_market={"USD": 50.0, "BTC": None},
        ))

    @pytest.mark.parametrize("number", [0, -1, 5, "2", 2.0, True, None])
    def test_order_number_out_of_range_rejected(self, number):
        # ceiling = 3 + 1 grace = 4; non-int/<=0/>ceiling all rejected.
        with pytest.raises(ValidationError) as exc:
            validate_strategy_config_bounds("indicator_based", _so_cfg(
                safety_order_overrides=[_override(number)],
            ))
        assert "SO_OVERRIDE_ORDER_INVALID" in str(exc.value)

    def test_duplicate_order_number_rejected(self):
        with pytest.raises(ValidationError) as exc:
            validate_strategy_config_bounds("indicator_based", _so_cfg(
                safety_order_overrides=[_override(2), _override(2)],
            ))
        assert "SO_OVERRIDE_DUPLICATE_ORDER" in str(exc.value)

    def test_non_list_overrides_rejected(self):
        with pytest.raises(ValidationError) as exc:
            validate_strategy_config_bounds("indicator_based", _so_cfg(
                safety_order_overrides={"2": _override(2)},
            ))
        assert "SO_OVERRIDE_BAD_EXPRESSION" in str(exc.value)

    def test_empty_custom_conditions_rejected(self):
        with pytest.raises(ValidationError) as exc:
            validate_strategy_config_bounds("indicator_based", _so_cfg(
                safety_order_overrides=[_override(2, conditions=[])],
            ))
        assert "SO_OVERRIDE_BAD_EXPRESSION" in str(exc.value)

    def test_missing_conditions_rejected(self):
        entry = {"order_number": 2, "mode": "custom"}
        with pytest.raises(ValidationError) as exc:
            validate_strategy_config_bounds(
                "indicator_based", _so_cfg(safety_order_overrides=[entry]))
        assert "SO_OVERRIDE_BAD_EXPRESSION" in str(exc.value)

    def test_bad_mode_rejected(self):
        with pytest.raises(ValidationError) as exc:
            validate_strategy_config_bounds("indicator_based", _so_cfg(
                safety_order_overrides=[_override(2, mode="per_order_size")],
            ))
        assert "SO_OVERRIDE_MODE_INVALID" in str(exc.value)

    def test_per_order_sizing_key_rejected(self):
        entry = dict(_override(2), volume_scale=2.0)
        with pytest.raises(ValidationError) as exc:
            validate_strategy_config_bounds("indicator_based", _so_cfg(
                safety_order_overrides=[entry],
            ))
        assert "SO_OVERRIDE_FIELD_REJECTED" in str(exc.value)

    @pytest.mark.parametrize("key", ["so_custom_enabled", "so_mode",
                                     "so_draft", "so_custom_foo"])
    def test_ui_state_key_refused(self, key):
        with pytest.raises(ValidationError) as exc:
            validate_strategy_config_bounds(
                "indicator_based", _so_cfg(**{key: True}))
        assert "SO_UI_STATE_REFUSED" in str(exc.value)

    def test_warnings_carry_order_number(self):
        from app.services.bot_validation_service import (
            collect_safety_order_config_errors,
        )
        errors = collect_safety_order_config_errors(_so_cfg(
            safety_order_overrides=[_override(5)]))
        assert errors[0]["code"] == "SO_OVERRIDE_ORDER_INVALID"
        assert errors[0]["order_number"] == 5
        assert set(errors[0]) >= {"code", "order_number", "message"}

    @pytest.mark.parametrize("value", [0, -5, "25", "x", float("nan"), True])
    def test_bad_bot_grace_budget_rejected(self, value):
        with pytest.raises(ValidationError) as exc:
            validate_strategy_config_bounds(
                "indicator_based", _so_cfg(grace_budget_pct=value))
        assert "GRACE_BUDGET_INVALID" in str(exc.value)

    @pytest.mark.parametrize("value", [{"USD": 0}, {"USD": -1},
                                       {"USD": "50"}, [50]])
    def test_bad_market_grace_budget_rejected(self, value):
        with pytest.raises(ValidationError) as exc:
            validate_strategy_config_bounds(
                "indicator_based",
                _so_cfg(grace_budget_pct_by_market=value))
        assert "GRACE_BUDGET_INVALID" in str(exc.value)

    @pytest.mark.parametrize("value", [{"ETH-USD": 50.0}, {"USD": 10.0},
                                       None, {}])
    def test_pair_grace_budget_key_rejected(self, value):
        # grace_budget_pct_by_pair was dropped: no wire key, no UI.
        # Any presence is rejected fail-closed with the named code.
        with pytest.raises(ValidationError) as exc:
            validate_strategy_config_bounds(
                "indicator_based",
                _so_cfg(grace_budget_pct_by_pair=value))
        assert "GRACE_BUDGET_INVALID" in str(exc.value)

    def test_null_budgets_mean_unbounded(self):
        validate_strategy_config_bounds(
            "indicator_based", _so_cfg(grace_budget_pct=None,
                                       grace_budget_pct_by_market=None))
        validate_strategy_config_bounds(
            "indicator_based",
            _so_cfg(grace_budget_pct_by_market={"USD": None}))


class TestBlacklistedCategoryGuard:
    def test_blacklisted_in_allowed_categories_rejected(self):
        with pytest.raises(ValidationError, match="BLACKLISTED"):
            validate_strategy_config_bounds("macd_dca", {"allowed_categories": ["APPROVED", "blacklisted"]})

    def test_other_categories_allowed(self):
        validate_strategy_config_bounds("macd_dca", {"allowed_categories": ["APPROVED", "MEME", "DELIST_RISK"]})
