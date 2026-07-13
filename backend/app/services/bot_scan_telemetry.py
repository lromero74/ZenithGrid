"""In-memory latest-pass telemetry for each trading bot."""

from typing import Any, Dict, Optional


_bot_scan_telemetry: Dict[int, Dict[str, Any]] = {}


def update_bot_scan_telemetry(bot_id: int, **fields: Any) -> Dict[str, Any]:
    """Merge fields into a bot's latest-pass snapshot and return a copy."""
    snapshot = _bot_scan_telemetry.setdefault(bot_id, {"bot_id": bot_id})
    snapshot.update(fields)
    return dict(snapshot)


def get_bot_scan_telemetry(bot_id: int) -> Optional[Dict[str, Any]]:
    """Return a copy of the bot's latest-pass snapshot, if available."""
    snapshot = _bot_scan_telemetry.get(bot_id)
    return dict(snapshot) if snapshot is not None else None
