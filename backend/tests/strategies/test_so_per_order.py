"""Per-safety-order conditions + grace-budget cap (T-so-per-order-backend).

TDD suite: real IndicatorBasedStrategy objects + synthetic indicator dicts
and prices. No strategy-method mocking — positions are plain SimpleNamespace
stand-ins carrying exactly the attributes the engine reads.
"""

import pytest
from types import SimpleNamespace

from app.strategies.indicator_based import IndicatorBasedStrategy


def _base_config(**over):
    cfg = {
        "base_order_type": "percentage",
        "base_order_percentage": 10.0,
        "max_safety_orders": 5,
        "safety_order_type": "percentage_of_base",
        "safety_order_percentage": 100.0,
        "safety_order_volume_scale": 1.0,
        "safety_order_step_scale": 1.0,
        "price_deviation": 2.0,
        "take_profit_percentage": 3.0,
        "take_profit_mode": "fixed",
        "stop_loss_enabled": False,
        "trailing_stop_loss": False,
        "base_order_conditions": [],
        "base_order_logic": "and",
        "safety_order_conditions": [],
        "safety_order_logic": "and",
        "take_profit_conditions": [],
        "take_profit_logic": "and",
    }
    cfg.update(over)
    return cfg


def _trade(price, ts, side="buy", quote_amount=10.0, dca_levels=1):
    return SimpleNamespace(side=side, price=price, timestamp=ts,
                           quote_amount=quote_amount, dca_levels=dca_levels)


def _position(avg=100.0, num_entries=1, direction="long", max_quote=1000.0,
              product_id="ETH-USD"):
    side = "sell" if direction == "short" else "buy"
    pos = SimpleNamespace(
        id=1, product_id=product_id, direction=direction,
        average_buy_price=avg, short_average_sell_price=avg,
        total_quote_spent=10.0 * num_entries, total_base_acquired=0.1,
        short_total_sold_quote=10.0 * num_entries, short_total_sold_base=0.1,
        max_quote_allowed=max_quote, entry_stop_loss=None,
        highest_price_since_entry=None, previous_indicators=None,
        tp_condition_armed=False, safety_order_plan=None,
        trades=[_trade(avg - i * 2.0, 1000.0 + i, side=side)
                for i in range(num_entries)],
    )
    return pos


def _rsi_below_30(tf="FIVE_MINUTE", cid="c1"):
    return {"id": cid, "type": "rsi", "operator": "less_than",
            "value": 30, "timeframe": tf}


def _rsi_above_70(tf="FIVE_MINUTE", cid="c1"):
    return {"id": cid, "type": "rsi", "operator": "greater_than",
            "value": 70, "timeframe": tf}


class TestPerOrderIndex:
    def test_unset_key_builds_empty_index(self):
        strategy = IndicatorBasedStrategy(_base_config())
        assert strategy._so_override_index == {}

    def test_unset_key_safety_details_match_today(self):
        cfg = _base_config(safety_order_conditions=[_rsi_below_30()])
        strategy = IndicatorBasedStrategy(cfg)
        pos = _position()
        indicators = {"FIVE_MINUTE_rsi_14": 25.0}
        sink = {}
        result = strategy._evaluate_phase_conditions(
            dict(indicators), 97.0, pos, "long", level_sink=sink)
        _, _, safety_signal, safety_details, _, _ = result
        assert len(result) == 6  # no arity change
        assert safety_signal is True
        assert safety_details[0]["timeframe"] == "FIVE_MINUTE"
        assert safety_details[-1]["type"] == "price_drop"
        assert sink == {}  # unset key: no per-level map, today's shape only

    def test_escalated_timeframe_applies_to_so2_only(self):
        # Escalate carries the bumped timeframe inside conditions (wire list).
        cfg = _base_config(
            safety_order_conditions=[_rsi_below_30()],
            safety_order_overrides=[
                {"order_number": 2, "mode": "escalate",
                 "conditions": [_rsi_below_30(tf="ONE_HOUR")]},
            ],
        )
        strategy = IndicatorBasedStrategy(cfg)
        # FIVE_MINUTE says buy (25 < 30), ONE_HOUR says no (80 > 30).
        indicators = {"FIVE_MINUTE_rsi_14": 25.0, "ONE_HOUR_rsi_14": 80.0}
        # Next order #1 -> global set on FIVE_MINUTE -> True.
        res1 = strategy._evaluate_phase_conditions(
            dict(indicators), 97.0, _position(num_entries=1), "long")
        assert res1[2] is True
        # Next order #2 (one SO deployed) -> escalated to ONE_HOUR -> False.
        res2 = strategy._evaluate_phase_conditions(
            dict(indicators), 95.0, _position(num_entries=2), "long")
        assert res2[2] is False
        assert res2[3][0]["timeframe"] == "ONE_HOUR"

    def test_custom_set_replaces_shared_for_listed_order(self):
        cfg = _base_config(
            safety_order_conditions=[_rsi_below_30()],
            safety_order_overrides=[
                {"order_number": 1, "mode": "custom",
                 "conditions": [_rsi_above_70()]},
            ],
        )
        strategy = IndicatorBasedStrategy(cfg)
        indicators = {"FIVE_MINUTE_rsi_14": 25.0}  # global True, custom False
        res = strategy._evaluate_phase_conditions(
            dict(indicators), 97.0, _position(num_entries=1), "long")
        assert res[2] is False

    def test_in_range_gap_inherits_nearest_lower_order(self):
        cfg = _base_config(
            safety_order_conditions=[_rsi_below_30()],
            safety_order_overrides=[
                {"order_number": 2, "mode": "custom",
                 "conditions": [_rsi_above_70()]},
            ],
        )
        strategy = IndicatorBasedStrategy(cfg)
        indicators = {"FIVE_MINUTE_rsi_14": 25.0}
        index = strategy._so_override_index
        assert index[1]["source"] == "global"
        assert index[2]["source"] == "custom"
        assert index[3]["source"] == "custom"  # gap inherits SO2
        assert index[4]["source"] == "custom"
        # SO1 fires on global, SO3 is gated by the inherited custom set.
        res1 = strategy._evaluate_phase_conditions(
            dict(indicators), 97.0, _position(num_entries=1), "long")
        assert res1[2] is True
        res3 = strategy._evaluate_phase_conditions(
            dict(indicators), 90.0, _position(num_entries=3), "long")
        assert res3[2] is False


class TestCascadeAcrossBoundary:
    def _strategy(self):
        return IndicatorBasedStrategy(_base_config(
            max_safety_orders=3,
            safety_order_conditions=[_rsi_below_30()],
            safety_order_overrides=[
                {"order_number": 2, "mode": "custom",
                 "conditions": [_rsi_above_70()]},
            ],
        ))

    @pytest.mark.asyncio
    async def test_cascade_stops_at_failing_custom_set(self):
        strategy = self._strategy()
        pos = _position(num_entries=1)
        indicators = {"FIVE_MINUTE_rsi_14": 25.0}  # global True, SO2 custom False
        sink = {}
        strategy._evaluate_phase_conditions(
            dict(indicators), 90.0, pos, "long", level_sink=sink)
        signal = {"price": 90.0, "base_order_signal": False,
                  "safety_order_signal": True, "indicators": indicators,
                  "so_level_signals": sink}
        should, amount, reason = strategy._check_dca_conditions(
            signal, pos, 1000.0)
        assert should is True
        assert "#1" in reason and "#2" not in reason
        diag = signal["so_fill_diagnostics"]
        assert (diag["first_so"], diag["last_so"]) == (1, 1)
        assert [lvl["order"] for lvl in diag["levels"]] == [1]
        assert diag["levels"][0]["source"] == "global"

    @pytest.mark.asyncio
    async def test_cascade_covers_custom_level_when_it_passes(self):
        strategy = self._strategy()
        # One SO deployed -> next is SO2 whose custom set passes at rsi 80.
        pos = _position(num_entries=2)
        indicators = {"FIVE_MINUTE_rsi_14": 80.0}
        sink = {}
        strategy._evaluate_phase_conditions(
            dict(indicators), 90.0, pos, "long", level_sink=sink)
        signal = {"price": 90.0, "base_order_signal": False,
                  "safety_order_signal": True, "indicators": indicators,
                  "so_level_signals": sink}
        should, amount, reason = strategy._check_dca_conditions(
            signal, pos, 1000.0)
        assert should is True
        assert "#2" in reason and "#3" in reason  # SO3 inherits SO2's passing set
        diag = signal["so_fill_diagnostics"]
        assert (diag["first_so"], diag["last_so"]) == (2, 3)
        assert [lvl["source"] for lvl in diag["levels"]] == ["custom", "custom"]
        assert diag["levels"][0]["timeframes"] == ["FIVE_MINUTE"]


class TestGraceBudgetCap:
    def _strategy(self, **over):
        cfg = _base_config(max_safety_orders=2, grace_safety_orders=2, **over)
        return IndicatorBasedStrategy(cfg)

    def _graced_position(self):
        # Base (10) + SO1 (10) + SO2 (10): original configured budget = 30.
        pos = _position(num_entries=3, max_quote=30.0)
        for t in pos.trades:
            t.quote_amount = 10.0
        pos.total_quote_spent = 30.0
        return pos

    @pytest.mark.asyncio
    async def test_spend_beyond_cap_blocks_with_budget_reason(self):
        strategy = self._strategy(grace_budget_pct=10.0)  # cap = 3.0
        pos = self._graced_position()
        signal = {"price": 80.0, "base_order_signal": False,
                  "safety_order_signal": False}
        should, amount, reason = strategy._check_dca_conditions(
            signal, pos, 0.0)
        assert should is False
        assert "BUDGET" in reason
        assert "cap on extra grace spend" in reason
        assert pos.max_quote_allowed == 30.0  # untouched

    @pytest.mark.asyncio
    async def test_spend_within_cap_behaves_as_today(self):
        strategy = self._strategy(grace_budget_pct=50.0)  # cap = 15.0
        pos = self._graced_position()
        signal = {"price": 80.0, "base_order_signal": False,
                  "safety_order_signal": False}
        should, amount, reason = strategy._check_dca_conditions(
            signal, pos, 0.0)
        assert should is True
        # SO3's 10.0 fits the 15.0 cap (as today); SO4 would push extra to
        # 20.0, so the cascade stops after SO3.
        assert amount == pytest.approx(10.0)
        assert pos.max_quote_allowed == pytest.approx(40.0)

    @pytest.mark.asyncio
    async def test_market_cap_beats_bot_cap(self):
        strategy = self._strategy(
            grace_budget_pct=100.0,
            grace_budget_pct_by_market={"USD": 10.0},
        )
        pos = self._graced_position()  # ETH-USD -> quote USD
        signal = {"price": 80.0, "base_order_signal": False,
                  "safety_order_signal": False}
        should, _, reason = strategy._check_dca_conditions(signal, pos, 0.0)
        assert should is False
        assert "cap on extra grace spend" in reason

    @pytest.mark.asyncio
    async def test_pair_key_ignored_market_beats_bot(self):
        # grace_budget_pct_by_pair was dropped: no wire key, no UI.
        # Precedence is market > bot even when the stale key is present.
        strategy = self._strategy(
            grace_budget_pct=100.0,
            grace_budget_pct_by_market={"USD": 10.0},
            grace_budget_pct_by_pair={"ETH-USD": 50.0},
        )
        pos = self._graced_position()  # ETH-USD -> quote USD
        signal = {"price": 80.0, "base_order_signal": False,
                  "safety_order_signal": False}
        should, _, reason = strategy._check_dca_conditions(signal, pos, 0.0)
        assert should is False
        assert "cap on extra grace spend" in reason

    def _snapshotted(self, strategy, pos):
        # Prod freezes bot.strategy_config onto the position at creation;
        # the grace baseline recomputes from this snapshot every cycle.
        pos.strategy_config_snapshot = dict(strategy.config)
        return pos

    @pytest.mark.asyncio
    async def test_pre_expanded_fresh_object_still_enforces_cap(self):
        # The _shared.py JIT expansion may already have grown
        # max_quote_allowed before the cap is consulted: a fresh strategy
        # object (no transient state) must still measure spend against the
        # original configured budget, not the expanded value.
        strategy = IndicatorBasedStrategy(
            _base_config(max_safety_orders=2, grace_safety_orders=2,
                         grace_budget_pct=10.0))  # cap = 3.0 on 30.0
        pos = self._graced_position()
        pos.max_quote_allowed = 40.0  # JIT-expanded to cover SO3
        self._snapshotted(strategy, pos)
        signal = {"price": 80.0, "base_order_signal": False,
                  "safety_order_signal": False}
        should, _, reason = strategy._check_dca_conditions(signal, pos, 0.0)
        assert should is False
        assert "cap on extra grace spend" in reason
        assert pos.max_quote_allowed == pytest.approx(40.0)  # untouched

    @pytest.mark.asyncio
    async def test_restart_rebaseline_still_binds(self):
        # Positions are re-fetched each cycle, so a restart (fresh strategy
        # object, fresh position object carrying the expanded budget, no
        # transient) must bind identically — the cap must not reset to the
        # post-expansion value and let grace grow every cycle.
        strategy = IndicatorBasedStrategy(
            _base_config(max_safety_orders=2, grace_safety_orders=2,
                         grace_budget_pct=50.0))  # cap = 15.0 on 30.0
        cycle1 = self._snapshotted(strategy, self._graced_position())
        signal = {"price": 80.0, "base_order_signal": False,
                  "safety_order_signal": False}
        should1, amount1, _ = strategy._check_dca_conditions(
            signal, cycle1, 0.0)
        assert should1 is True  # SO3's 10.0 fits the 15.0 cap
        assert amount1 == pytest.approx(10.0)
        assert cycle1.max_quote_allowed == pytest.approx(40.0)

        # Cycle 2: SO3 filled (4 entries), budget carried over, everything
        # re-fetched — fresh strategy, fresh position, no transient state.
        restarted = IndicatorBasedStrategy(dict(strategy.config))
        cycle2 = self._position_after_so3_fill(restarted)
        assert not hasattr(cycle2, "_grace_baseline_quote")
        should2, _, reason2 = restarted._check_dca_conditions(
            dict(signal), cycle2, 0.0)
        assert should2 is False  # spent 10 + SO4's 10 > 15 cap
        assert "cap on extra grace spend" in reason2
        assert cycle2.max_quote_allowed == pytest.approx(40.0)

    def _position_after_so3_fill(self, strategy):
        pos = _position(num_entries=4, max_quote=40.0)
        for t in pos.trades:
            t.quote_amount = 10.0
        pos.total_quote_spent = 40.0
        return self._snapshotted(strategy, pos)

    @pytest.mark.asyncio
    async def test_evaluation_sets_no_transient_baseline(self):
        strategy = self._strategy(grace_budget_pct=50.0)
        pos = self._snapshotted(strategy, self._graced_position())
        signal = {"price": 80.0, "base_order_signal": False,
                  "safety_order_signal": False}
        strategy._check_dca_conditions(signal, pos, 0.0)
        assert not hasattr(pos, "_grace_baseline_quote")

    @pytest.mark.asyncio
    async def test_unset_cap_stays_unbounded(self):
        strategy = self._strategy()
        assert strategy._resolve_grace_cap_pct(_position()) is None
        pos = self._graced_position()
        signal = {"price": 80.0, "base_order_signal": False,
                  "safety_order_signal": False}
        should, _, _ = strategy._check_dca_conditions(signal, pos, 0.0)
        assert should is True


class TestShortSideUnmirrored:
    def test_short_uses_same_resolved_set_as_long(self):
        cfg = _base_config(
            enable_bidirectional=True,
            safety_order_conditions=[_rsi_above_70()],
            safety_order_overrides=[
                {"order_number": 1, "mode": "custom",
                 "conditions": [_rsi_below_30()]},
            ],
        )
        strategy = IndicatorBasedStrategy(cfg)
        indicators = {"FIVE_MINUTE_rsi_14": 25.0}  # custom True, global False
        long_pos = _position(direction="long")
        short_pos = _position(direction="short")
        long_res = strategy._evaluate_phase_conditions(
            dict(indicators), 97.0, long_pos, "long")
        short_res = strategy._evaluate_phase_conditions(
            dict(indicators), 103.0, short_pos, "short")
        assert long_res[2] is True
        assert short_res[2] is True  # unmirrored: same resolved custom set


class TestPreview:
    def test_preview_resolves_inheritance(self):
        from app.services.bot_validation_service import (
            build_so_condition_preview,
        )
        preview = build_so_condition_preview(_base_config(
            max_safety_orders=3,
            grace_safety_orders=1,
            safety_order_conditions=[_rsi_below_30()],
            safety_order_overrides=[
                {"order_number": 2, "mode": "custom",
                 "conditions": [_rsi_above_70()]},
            ],
        ))
        orders = preview["orders"]
        assert [o["order_number"] for o in orders] == [1, 2, 3, 4]
        assert orders[0]["source"] == "global"
        assert orders[0]["inherited"] is False
        assert orders[1]["source"] == "custom"
        assert orders[1]["inherited"] is False
        assert orders[1]["fills"][0]["label"] == "rsi greater_than 70 @ FIVE_MINUTE"
        # SO3 inherits SO2's custom set, resolved backend-side.
        assert orders[2]["source"] == "custom"
        assert orders[2]["inherited"] is True
        assert "inherits SO2" in orders[2]["summary"]
        # SO4 sits in the grace range without its own entry.
        assert orders[3]["source"] == "grace"
        assert orders[3]["inherited"] is True

    def test_preview_without_overrides_is_all_global(self):
        from app.services.bot_validation_service import (
            build_so_condition_preview,
        )
        preview = build_so_condition_preview(_base_config(max_safety_orders=2))
        assert [(o["order_number"], o["source"], o["inherited"])
                for o in preview["orders"]] == [(1, "global", False), (2, "global", False)]

    def test_preview_caps_resolver_work_with_override(self, monkeypatch):
        # Terra #7942: the preview loop was capped, but the ORIGINAL config
        # still reached resolve_safety_order_sets, which looped to the
        # unclamped ceiling (5000+5000 with one override -> 10,000 rows).
        # Spy on the real resolver: assert what IT was given and built,
        # not just the final preview row count.
        import copy
        import app.services.bot_validation_service as svc
        import app.strategies.safety_order_calculator as calc
        real_resolve = calc.resolve_safety_order_sets
        seen = {}
        given = _base_config(
            max_safety_orders=5000, grace_safety_orders=5000,
            safety_order_overrides=[{"order_number": 2, "mode": "custom",
                                     "conditions": [_rsi_above_70()]}])
        frozen = copy.deepcopy(given)

        def spy(config):
            seen["max"] = config.get("max_safety_orders")
            seen["grace"] = config.get("grace_safety_orders")
            result = real_resolve(config)
            seen["rows"] = len(result)
            return result
        monkeypatch.setattr(
            calc, "resolve_safety_order_sets", spy)
        preview = svc.build_so_condition_preview(given)
        assert seen["max"] <= 100 and seen["grace"] <= 100, seen
        assert seen["rows"] <= 200, seen
        assert len(preview["orders"]) == 200
        # The preview must not rewrite the caller's config: the input dict
        # is identical before and after (counts still 5000).
        assert given == frozen, (
            {k: (frozen.get(k), given.get(k)) for k in frozen
             if frozen.get(k) != given.get(k)})

    def test_preview_caps_huge_counts_at_declared_max(self):
        # Unbounded counts must not generate unbounded rows: each field is
        # capped at its declared strategy maximum (100), so generation is
        # bounded at 200 rows no matter the input.
        from app.services.bot_validation_service import (
            build_so_condition_preview,
        )
        preview = build_so_condition_preview(_base_config(
            max_safety_orders=5000, grace_safety_orders=5000))
        orders = preview["orders"]
        assert len(orders) == 200
        assert orders[0]["order_number"] == 1
        assert orders[-1]["order_number"] == 200
