"""Canonical, side-effect-free inputs for REST/stream decision comparison."""

import hashlib
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
import re
from decimal import Decimal
from typing import Any

from app.market_stream.models import is_valid_product_id
from app.market_stream.shadow_state import MAX_INDICATOR_STATE_BYTES, ShadowRoute
from app.utils.candle_utils import TIMEFRAME_MAP


DECISION_COMPARISON_SCHEMA = 1
MAX_DECISION_STATE_BYTES = MAX_INDICATOR_STATE_BYTES + 1_024
MAX_DECISION_CONTEXT_BYTES = 65_536
_MISSING = object()
_FINGERPRINT_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_STRATEGY_SIGNALS = frozenset({"base_order", "safety_order", "take_profit"})


@dataclass(frozen=True)
class StrategyAnalysisObservation:
    route: ShadowRoute
    candle_start: int
    source: str
    input_fingerprint: str
    config_fingerprint: str
    prior_fingerprint: str
    position_fingerprint: str
    decision_fingerprint: str
    strategy_signals: tuple[str, ...]
    observed_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.route, ShadowRoute):
            raise ValueError("decision observation route is invalid")
        if (
            not isinstance(self.candle_start, int)
            or isinstance(self.candle_start, bool)
            or self.candle_start < 0
            or self.candle_start % TIMEFRAME_MAP[self.route.timeframe]
        ):
            raise ValueError("decision observation candle start is invalid")
        if self.source not in {"rest", "stream"}:
            raise ValueError("decision observation source is invalid")
        fingerprints = (
            self.input_fingerprint,
            self.config_fingerprint,
            self.prior_fingerprint,
            self.position_fingerprint,
            self.decision_fingerprint,
        )
        if any(not isinstance(item, str) or not _FINGERPRINT_PATTERN.fullmatch(item) for item in fingerprints):
            raise ValueError("decision observation fingerprint is invalid")
        if (
            not isinstance(self.strategy_signals, tuple)
            or len(self.strategy_signals) != len(set(self.strategy_signals))
            or any(item not in _STRATEGY_SIGNALS for item in self.strategy_signals)
        ):
            raise ValueError("decision observation strategy signals are invalid")
        if self.observed_at.tzinfo is None or self.observed_at.utcoffset() is None:
            raise ValueError("decision observation timestamp must be timezone-aware")

    @property
    def comparison_field(self) -> str:
        return f"{self.route.route_field}:start:{self.candle_start}"

    @property
    def observation_fingerprint(self) -> str:
        return _fingerprint(self._payload(include_observed_at=False))

    def serialized_payload(self) -> str:
        return _encoded(self._payload(include_observed_at=True)).decode("utf-8")

    def _payload(self, *, include_observed_at: bool) -> dict[str, Any]:
        payload = {
            "account_id": self.route.account_id,
            "bot_id": self.route.bot_id,
            "category_user_id": self.route.category_user_id,
            "product_id": self.route.product_id,
            "timeframe": self.route.timeframe,
            "candle_start": self.candle_start,
            "source": self.source,
            "input_fingerprint": self.input_fingerprint,
            "config_fingerprint": self.config_fingerprint,
            "prior_fingerprint": self.prior_fingerprint,
            "position_fingerprint": self.position_fingerprint,
            "decision_fingerprint": self.decision_fingerprint,
            "strategy_signals": self.strategy_signals,
        }
        if include_observed_at:
            payload["observed_at"] = self.observed_at.isoformat()
            payload["observation_fingerprint"] = self.observation_fingerprint
        return payload


@dataclass(frozen=True)
class DecisionComparisonResult:
    route: ShadowRoute
    candle_start: int
    classification: str
    rest_observation_fingerprint: str
    stream_observation_fingerprint: str
    compared_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.route, ShadowRoute):
            raise ValueError("decision comparison route is invalid")
        if (
            not isinstance(self.candle_start, int)
            or isinstance(self.candle_start, bool)
            or self.candle_start < 0
            or self.candle_start % TIMEFRAME_MAP[self.route.timeframe]
        ):
            raise ValueError("decision comparison candle start is invalid")
        allowed = {
            "decision_match", "decision_divergence", "input_mismatch", "config_mismatch",
            "prior_mismatch", "position_mismatch",
        }
        if self.classification not in allowed:
            raise ValueError("decision comparison classification is invalid")
        fingerprints = (self.rest_observation_fingerprint, self.stream_observation_fingerprint)
        if any(not isinstance(item, str) or not _FINGERPRINT_PATTERN.fullmatch(item) for item in fingerprints):
            raise ValueError("decision comparison source fingerprint is invalid")
        if self.compared_at.tzinfo is None or self.compared_at.utcoffset() is None:
            raise ValueError("decision comparison timestamp must be timezone-aware")

    @property
    def comparable(self) -> bool:
        return self.classification in {"decision_match", "decision_divergence"}


def candle_input_fingerprint(
    product_id: str,
    candles_by_timeframe: Mapping[str, Any],
    requirements: Mapping[str, int],
    *,
    as_of_end: int,
    current_price: Any,
) -> str:
    """Hash the exact closed OHLCV tails required at one decision boundary."""
    if not is_valid_product_id(product_id):
        raise ValueError("decision candle product is invalid")
    if not isinstance(as_of_end, int) or isinstance(as_of_end, bool) or as_of_end <= 0:
        raise ValueError("decision candle boundary is invalid")
    if not isinstance(candles_by_timeframe, Mapping) or not isinstance(requirements, Mapping):
        raise ValueError("decision candle inputs must be mappings")
    if not requirements:
        raise ValueError("decision candle requirements are empty")
    try:
        normalized_price = float(current_price)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("decision current price is invalid") from exc
    if not math.isfinite(normalized_price) or normalized_price <= 0:
        raise ValueError("decision current price is invalid")

    series_payload = []
    for timeframe in sorted(requirements, key=lambda item: (TIMEFRAME_MAP.get(item, 0), item)):
        lookback = requirements[timeframe]
        if (
            timeframe not in TIMEFRAME_MAP
            or not isinstance(lookback, int)
            or isinstance(lookback, bool)
            or lookback <= 0
        ):
            raise ValueError("decision candle requirement is invalid")
        raw_candles = candles_by_timeframe.get(timeframe)
        if not isinstance(raw_candles, (list, tuple)):
            raise ValueError(f"decision candle history is missing for {timeframe}")
        normalized = [_normalize_candle(candle, timeframe) for candle in raw_candles]
        starts = [item["start"] for item in normalized]
        if starts != sorted(starts) or len(starts) != len(set(starts)):
            raise ValueError(f"decision candle history is not strictly ordered for {timeframe}")
        interval = TIMEFRAME_MAP[timeframe]
        if any(item["start"] + interval > as_of_end for item in normalized):
            raise ValueError(f"decision candle extends beyond its boundary for {timeframe}")
        if len(normalized) < lookback:
            raise ValueError(f"decision candle history is insufficient for {timeframe}")
        closed = normalized[-lookback:]
        expected_latest = ((as_of_end // interval) * interval) - interval
        if not closed or closed[-1]["start"] != expected_latest:
            raise ValueError(f"decision candle latest close is missing for {timeframe}")
        series_payload.append({"timeframe": timeframe, "lookback": lookback, "candles": closed})

    return _fingerprint({
        "schema": DECISION_COMPARISON_SCHEMA,
        "product_id": product_id,
        "as_of_end": as_of_end,
        "current_price": normalized_price.hex(),
        "series": series_payload,
    })


def strategy_decision_fingerprint(signal: Mapping[str, Any] | None) -> str:
    """Hash raw phase flags and bounded indicators, excluding prose/reasoning."""
    if signal is not None and not isinstance(signal, Mapping):
        raise ValueError("strategy decision must be a mapping or null")
    signal = signal or {}
    phases = {}
    for field in ("base_order_signal", "safety_order_signal", "take_profit_signal"):
        value = signal.get(field, _MISSING)
        if value is not _MISSING and value is not None and not isinstance(value, bool):
            raise ValueError("strategy decision phase flags must be boolean or null")
        phases[field] = {"present": value is not _MISSING, "value": None if value is _MISSING else value}
    signal_type = signal.get("signal_type", _MISSING)
    if signal_type is not _MISSING and signal_type is not None and not isinstance(signal_type, str):
        raise ValueError("strategy decision signal type is invalid")
    indicators = signal.get("indicators", _MISSING)
    if indicators is not _MISSING and indicators is not None and not isinstance(indicators, Mapping):
        raise ValueError("strategy decision indicators must be a mapping")
    payload = {
        "schema": DECISION_COMPARISON_SCHEMA,
        "phases": phases,
        "signal_type": {
            "present": signal_type is not _MISSING,
            "value": None if signal_type is _MISSING else signal_type,
        },
        "indicators": {
            "present": indicators is not _MISSING,
            "value": None if indicators is _MISSING else _canonical_json_value(indicators),
        },
    }
    if "entry_signals" in signal:
        entry_signals = signal["entry_signals"]
        if (not isinstance(entry_signals, Mapping) or set(entry_signals) != {"long", "short"}
                or any(not isinstance(value, bool) for value in entry_signals.values())):
            raise ValueError("strategy decision directional flags must contain long and short booleans")
        payload["entry_signals"] = dict(entry_signals)
    encoded = _encoded(payload)
    if len(encoded) > MAX_DECISION_STATE_BYTES:
        raise ValueError("strategy decision indicator state exceeds its memory bound")
    return hashlib.sha256(encoded).hexdigest()


def decision_state_fingerprint(domain: str, state: Any) -> str:
    """Hash bounded config, prior-indicator, or position context with domain separation."""
    if domain not in {"config", "prior", "position"}:
        raise ValueError("decision state fingerprint domain is invalid")
    payload = {
        "schema": DECISION_COMPARISON_SCHEMA,
        "domain": domain,
        "state": _canonical_json_value(state),
    }
    encoded = _encoded(payload)
    if len(encoded) > MAX_DECISION_CONTEXT_BYTES:
        raise ValueError("decision state exceeds its memory bound")
    return hashlib.sha256(encoded).hexdigest()


def strategy_signal_names(signal: Mapping[str, Any] | None) -> tuple[str, ...]:
    if signal is not None and not isinstance(signal, Mapping):
        raise ValueError("strategy decision must be a mapping or null")
    signal = signal or {}
    return tuple(
        name
        for name, field in (
            ("base_order", "base_order_signal"),
            ("safety_order", "safety_order_signal"),
            ("take_profit", "take_profit_signal"),
        )
        if signal.get(field) is True
    )


def position_decision_context(position: Any | None) -> dict[str, Any] | None:
    """Return only position/trade fields consumed by supported strategy analysis."""
    if position is None:
        return None
    fields = (
        "id", "account_id", "bot_id", "product_id", "status", "opened_at", "direction",
        "average_buy_price", "short_average_sell_price", "short_total_sold_quote",
        "short_total_sold_base", "total_quote_spent", "total_base_acquired", "max_quote_allowed",
        "entry_fees_quote",
        "highest_price_since_entry", "highest_price_since_tp", "trailing_tp_active",
        "tp_condition_armed", "entry_stop_loss", "entry_take_profit_target",
        "trailing_stop_loss_price", "trailing_stop_loss_active",
    )
    trades = [
        {
            "id": getattr(trade, "id", None),
            "side": getattr(trade, "side", None),
            "price": getattr(trade, "price", None),
            "quote_amount": getattr(trade, "quote_amount", None),
            "timestamp": getattr(trade, "timestamp", None),
            "dca_levels": getattr(trade, "dca_levels", None),
        }
        for trade in (getattr(position, "trades", None) or ())
    ]
    trades.sort(key=lambda item: (str(item["timestamp"] or ""), item["id"] or 0))
    return {
        "position": {field: getattr(position, field, None) for field in fields},
        "trades": trades,
    }


def _normalize_candle(candle: Any, timeframe: str) -> dict[str, Any]:
    def value(name: str, default: Any = _MISSING) -> Any:
        if isinstance(candle, Mapping):
            return candle.get(name, default)
        return getattr(candle, name, default)

    raw_start = value("start")
    try:
        start = int(raw_start)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"decision candle start is invalid for {timeframe}") from exc
    if isinstance(raw_start, bool) or str(start) != str(raw_start).split(".", 1)[0] or start < 0:
        raise ValueError(f"decision candle start is invalid for {timeframe}")
    normalized = {"start": start}
    for field in ("open", "high", "low", "close", "volume"):
        raw = value(field)
        try:
            number = float(raw)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"decision candle {field} is invalid for {timeframe}") from exc
        if not math.isfinite(number) or (field != "volume" and number <= 0) or (field == "volume" and number < 0):
            raise ValueError(f"decision candle {field} is invalid for {timeframe}")
        normalized[field] = number.hex()
    for field in ("_synthetic", "_synthetic_count", "_synthetic_total"):
        raw = value(field)
        if raw is not _MISSING and raw not in (False, 0):
            normalized[field] = _canonical_json_value(raw)
    return normalized


def _canonical_json_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            return {"$datetime": value.isoformat(), "$timezone": "naive"}
        return {"$datetime": value.isoformat()}
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("strategy decision indicator state must be finite JSON")
        return {"$float": number.hex()}
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) or not key for key in value):
            raise ValueError("strategy decision indicator keys must be non-empty strings")
        return {key: _canonical_json_value(value[key]) for key in sorted(value)}
    if isinstance(value, (list, tuple)):
        return [_canonical_json_value(item) for item in value]
    raise ValueError("strategy decision indicator state must be finite JSON")


def _encoded(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _fingerprint(value: Any) -> str:
    return hashlib.sha256(_encoded(value)).hexdigest()
