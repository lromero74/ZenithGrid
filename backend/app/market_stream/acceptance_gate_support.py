"""Normalization helpers for the market-stream acceptance gate."""

from typing import Any

from app.market_stream.acceptance import _deserialize_series, _serialize_series


def canonical_parity_snapshot(parity: dict[str, Any]) -> dict[str, Any]:
    """Return validated one-minute parity state plus metadata validity."""
    raw_series = parity.get("required_series")
    try:
        required = tuple(
            series
            for series in (_deserialize_series(value) for value in raw_series)
            if series[1] == "ONE_MINUTE"
        ) if isinstance(raw_series, list) else ()
    except ValueError:
        required = ()
    required_keys = [_serialize_series(series) for series in required]
    states = parity.get("series") if isinstance(parity.get("series"), dict) else {}
    canonical_states = {key: state for key, state in states.items() if key in required_keys}
    metadata_values = (parity.get("required_series_count"), parity.get("validated_series_count"))
    metadata_valid = all(
        isinstance(value, int) and not isinstance(value, bool) and value >= 0
        for value in metadata_values
    )
    return {
        "required": required,
        "required_keys": required_keys,
        "states": canonical_states,
        "metadata_valid": metadata_valid,
        "validated_count": sum(
            isinstance(state, dict) and state.get("validated") is True
            for state in canonical_states.values()
        ),
    }
