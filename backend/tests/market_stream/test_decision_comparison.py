from decimal import Decimal
import json
from types import SimpleNamespace

import pytest

from app.market_stream.decision_comparison import (
    candle_input_fingerprint,
    decision_state_fingerprint,
    position_decision_context,
    strategy_decision_fingerprint,
)
from app.market_stream.models import ClosedCandle
from app.market_stream.rollups import rollup_closed_candles
from app.market_stream.shadow_state import MAX_INDICATOR_STATE_BYTES


def _stream_candle(start, *, timeframe="ONE_MINUTE", close="100"):
    return ClosedCandle(
        product_id="BTC-USD",
        timeframe=timeframe,
        start=start,
        open=Decimal("99"),
        high=Decimal("101"),
        low=Decimal("98"),
        close=Decimal(close),
        volume=Decimal("2.5"),
        trade_count=3,
    )


def _rest_candle(start, *, close=100.0):
    return {
        "start": str(start),
        "open": "99.0",
        "high": 101,
        "low": 98.0,
        "close": close,
        "volume": "2.5000",
    }


def test_candle_fingerprint_matches_rest_and_stream_for_identical_closed_inputs():
    stream = {
        "ONE_MINUTE": (_stream_candle(240), _stream_candle(300)),
        "THREE_MINUTE": (_stream_candle(180, timeframe="THREE_MINUTE"),),
    }
    rest = {
        "THREE_MINUTE": [_rest_candle(180)],
        "ONE_MINUTE": [_rest_candle(240), _rest_candle(300)],
    }
    requirements = {"ONE_MINUTE": 2, "THREE_MINUTE": 1}

    assert candle_input_fingerprint("BTC-USD", stream, requirements, as_of_end=360, current_price=100) == (
        candle_input_fingerprint("BTC-USD", rest, requirements, as_of_end=360, current_price=100)
    )


def test_candle_fingerprint_matches_sparse_synthetic_metadata_across_rest_and_stream():
    stream = ClosedCandle(
        product_id="BTC-USD",
        timeframe="ONE_MINUTE",
        start=60,
        open=Decimal("99"),
        high=Decimal("99"),
        low=Decimal("99"),
        close=Decimal("99"),
        volume=Decimal("0"),
        trade_count=0,
        _synthetic=True,
    )
    rest = dict(_rest_candle(60, close=99.0), open="99", high="99", low="99", volume="0", _synthetic=True)

    assert candle_input_fingerprint(
        "BTC-USD", {"ONE_MINUTE": (stream,)}, {"ONE_MINUTE": 1}, as_of_end=120, current_price=99,
    ) == candle_input_fingerprint(
        "BTC-USD", {"ONE_MINUTE": (rest,)}, {"ONE_MINUTE": 1}, as_of_end=120, current_price=99,
    )


def test_native_rollup_fingerprint_matches_direct_rest_without_internal_bucket_metadata():
    source = tuple(
        ClosedCandle(
            product_id="BTC-USD",
            timeframe="ONE_MINUTE",
            start=start,
            open=Decimal("99"),
            high=Decimal("99"),
            low=Decimal("99"),
            close=Decimal("99"),
            volume=Decimal("1"),
            trade_count=1,
        )
        for start in (0, 120, 180, 240)
    )
    stream = rollup_closed_candles(source, "FIVE_MINUTE", source_start=0, source_end=300)
    rest = [dict(_rest_candle(0, close=99), open="99", high="99", low="99", volume="4")]

    assert stream[0]._synthetic_count == 0
    assert candle_input_fingerprint(
        "BTC-USD", {"FIVE_MINUTE": stream}, {"FIVE_MINUTE": 1}, as_of_end=300, current_price=99,
    ) == candle_input_fingerprint(
        "BTC-USD", {"FIVE_MINUTE": rest}, {"FIVE_MINUTE": 1}, as_of_end=300, current_price=99,
    )


def test_candle_fingerprint_binds_the_exact_strategy_current_price():
    candles = {"ONE_MINUTE": [_rest_candle(60)]}
    requirements = {"ONE_MINUTE": 1}

    first = candle_input_fingerprint(
        "BTC-USD", candles, requirements, as_of_end=120, current_price=100,
    )
    second = candle_input_fingerprint(
        "BTC-USD", candles, requirements, as_of_end=120, current_price=101,
    )

    assert first != second


def test_candle_fingerprint_fails_closed_on_missing_latest_or_insufficient_history():
    requirements = {"ONE_MINUTE": 2}

    with pytest.raises(ValueError, match="history"):
        candle_input_fingerprint(
            "BTC-USD",
            {"ONE_MINUTE": [_rest_candle(60)]},
            requirements,
            as_of_end=120,
            current_price=100,
        )
    with pytest.raises(ValueError, match="latest"):
        candle_input_fingerprint(
            "BTC-USD",
            {"ONE_MINUTE": [_rest_candle(0), _rest_candle(60)]},
            requirements,
            as_of_end=180,
            current_price=100,
        )
    with pytest.raises(ValueError, match="boundary"):
        candle_input_fingerprint(
            "BTC-USD",
            {"ONE_MINUTE": [_rest_candle(0), _rest_candle(60), _rest_candle(120)]},
            requirements,
            as_of_end=120,
            current_price=100,
        )


def test_strategy_decision_fingerprint_ignores_reasoning_but_detects_signal_or_indicator_changes():
    first = {
        "base_order_signal": True,
        "safety_order_signal": False,
        "take_profit_signal": False,
        "signal_type": "buy",
        "reasoning": "first prose",
        "indicators": {"rsi_14": 29.5, "nested": {"cross": True}},
    }
    same = {**first, "reasoning": "different prose"}
    changed_signal = {**first, "base_order_signal": False}
    changed_indicator = {**first, "indicators": {"rsi_14": 30.0, "nested": {"cross": True}}}

    assert strategy_decision_fingerprint(first) == strategy_decision_fingerprint(same)
    assert strategy_decision_fingerprint(first) != strategy_decision_fingerprint(changed_signal)
    assert strategy_decision_fingerprint(first) != strategy_decision_fingerprint(changed_indicator)


def test_strategy_decision_fingerprint_accepts_a_boundary_sized_indicator_payload():
    indicators = {"state": "x" * (MAX_INDICATOR_STATE_BYTES - len('{"state":""}'))}

    assert len(json.dumps(indicators, separators=(",", ":")).encode("utf-8")) == MAX_INDICATOR_STATE_BYTES
    assert strategy_decision_fingerprint({"indicators": indicators})


@pytest.mark.parametrize("signal", [{"indicators": {"bad": float("nan")}}, {"indicators": [1, 2]}])
def test_strategy_decision_fingerprint_rejects_non_finite_or_non_mapping_indicators(signal):
    with pytest.raises(ValueError, match="indicator"):
        strategy_decision_fingerprint(signal)


def test_candle_fingerprint_detects_synthetic_metadata_and_rejects_bad_order_or_nonfinite_values():
    requirements = {"ONE_MINUTE": 2}
    plain = [_rest_candle(0), _rest_candle(60)]
    synthetic = [dict(_rest_candle(0), _synthetic=True), _rest_candle(60)]

    assert candle_input_fingerprint(
        "BTC-USD", plain_by_tf := {"ONE_MINUTE": plain}, requirements, as_of_end=120, current_price=100,
    ) != (
        candle_input_fingerprint(
            "BTC-USD", {"ONE_MINUTE": synthetic}, requirements, as_of_end=120, current_price=100,
        )
    )
    with pytest.raises(ValueError, match="ordered"):
        candle_input_fingerprint(
            "BTC-USD", {"ONE_MINUTE": list(reversed(plain))}, requirements,
            as_of_end=120, current_price=100,
        )
    bad = [dict(_rest_candle(0), close=float("inf")), _rest_candle(60)]
    with pytest.raises(ValueError, match="close"):
        candle_input_fingerprint(
            "BTC-USD", {"ONE_MINUTE": bad}, requirements, as_of_end=120, current_price=100,
        )
    assert plain_by_tf["ONE_MINUTE"] is plain


def test_decision_state_fingerprints_are_domain_separated_and_sensitive_to_exact_context():
    config = {"threshold": 30.0, "conditions": [{"type": "rsi"}]}

    assert decision_state_fingerprint("config", config) == decision_state_fingerprint(
        "config", {"conditions": [{"type": "rsi"}], "threshold": 30}
    )
    assert decision_state_fingerprint("config", config) != decision_state_fingerprint(
        "config", {**config, "threshold": 31}
    )
    assert decision_state_fingerprint("config", config) != decision_state_fingerprint("prior", config)
    assert decision_state_fingerprint("position", None) != decision_state_fingerprint(
        "position", {"position_id": 7, "direction": "long"}
    )


def test_decision_state_fingerprint_rejects_unknown_domain_and_unbounded_state():
    with pytest.raises(ValueError, match="domain"):
        decision_state_fingerprint("account", {})
    with pytest.raises(ValueError, match="memory bound"):
        decision_state_fingerprint("config", {"value": "x" * 70_000})


def test_position_context_includes_strategy_consumed_fee_and_trade_price_inputs():
    position = SimpleNamespace(
        entry_fees_quote=Decimal("1.25"),
        trades=[SimpleNamespace(
            id=1, side="buy", price=Decimal("100"), quote_amount=Decimal("50"),
            timestamp=None, dca_levels=1,
        )],
    )

    context = position_decision_context(position)

    assert context["position"]["entry_fees_quote"] == Decimal("1.25")
    assert context["trades"][0]["price"] == Decimal("100")


def test_directional_decision_fingerprint_binds_each_side():
    shared = {'base_order_signal': True, 'indicators': {'rsi': 50}}
    long = {**shared, 'entry_signals': {'long': True, 'short': False}}
    short = {**shared, 'entry_signals': {'long': False, 'short': True}}
    both = {**shared, 'entry_signals': {'long': True, 'short': True}}
    assert len({strategy_decision_fingerprint(signal) for signal in (shared, long, short, both)}) == 4
    reordered = {**shared, 'entry_signals': {'short': False, 'long': True}}
    assert strategy_decision_fingerprint(reordered) == strategy_decision_fingerprint(long)


@pytest.mark.parametrize('entry_signals', [
    None, [], {'long': True}, {'long': 1, 'short': False},
    {'long': True, 'short': False, 'other': True},
])
def test_directional_decision_fingerprint_rejects_invalid_signals(entry_signals):
    with pytest.raises(ValueError, match='directional'):
        strategy_decision_fingerprint({'entry_signals': entry_signals})
