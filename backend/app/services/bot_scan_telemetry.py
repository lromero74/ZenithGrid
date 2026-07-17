"""Redis-backed latest-pass telemetry shared by web and trader processes."""

import json
import logging
from typing import Any, Dict, Optional

from app.redis_client import get_redis

logger = logging.getLogger(__name__)
BOT_SCAN_TELEMETRY_TTL_SECONDS = 86400
_COUNT_FIELDS = {
    "configured_pairs", "eligible_pairs", "selected_pairs", "completed_pairs", "timed_out_pairs",
    "error_pairs", "not_completed_pairs", "deferred_pairs",
}
_ALLOWED_FIELDS = _COUNT_FIELDS | {
    "account_id", "bot_id", "started_at", "finished_at", "unsupported_reason",
}


def _telemetry_key(account_id: int | None, bot_id: int) -> str:
    if not isinstance(bot_id, int) or isinstance(bot_id, bool) or bot_id <= 0:
        raise ValueError("bot scan telemetry bot_id must be a positive integer")
    if account_id is None:
        return f"zenith:bot-scan-telemetry:legacy-bot:{bot_id}"
    if not isinstance(account_id, int) or isinstance(account_id, bool) or account_id <= 0:
        raise ValueError("bot scan telemetry account_id must be a positive integer or None")
    return f"zenith:bot-scan-telemetry:account:{account_id}:bot:{bot_id}"


def _valid_telemetry_payload(payload: Any, account_id: int | None, bot_id: int) -> bool:
    if not isinstance(payload, dict) or set(payload) - _ALLOWED_FIELDS:
        return False
    stored_account_id = payload.get("account_id")
    stored_bot_id = payload.get("bot_id")
    if account_id is None:
        if stored_account_id is not None:
            return False
    elif (
        not isinstance(stored_account_id, int)
        or isinstance(stored_account_id, bool)
        or stored_account_id != account_id
    ):
        return False
    if not isinstance(stored_bot_id, int) or isinstance(stored_bot_id, bool) or stored_bot_id != bot_id:
        return False
    if any(
        not isinstance(payload[field_name], int)
        or isinstance(payload[field_name], bool)
        or payload[field_name] < 0
        for field_name in _COUNT_FIELDS & payload.keys()
    ):
        return False
    if any(
        field_name in payload and payload[field_name] is not None and not isinstance(payload[field_name], str)
        for field_name in ("started_at", "finished_at", "unsupported_reason")
    ):
        return False
    return True


async def update_bot_scan_telemetry(
    account_id: int | None,
    bot_id: int,
    **fields: Any,
) -> Optional[Dict[str, Any]]:
    """Merge fields into a bot's shared latest-pass snapshot."""
    try:
        redis = await get_redis()
        key = _telemetry_key(account_id, bot_id)
        existing = await redis.get(key)
        decoded = json.loads(existing) if existing else None
        snapshot = (
            decoded
            if _valid_telemetry_payload(decoded, account_id, bot_id)
            else {"account_id": account_id, "bot_id": bot_id}
        )
        snapshot.update(fields)
        if not _valid_telemetry_payload(snapshot, account_id, bot_id):
            raise ValueError("bot scan telemetry update fields are invalid")
        await redis.set(key, json.dumps(snapshot), ex=BOT_SCAN_TELEMETRY_TTL_SECONDS)
        return dict(snapshot)
    except Exception:
        logger.debug("Bot scan telemetry update failed for bot=%s", bot_id, exc_info=True)
        return None


async def get_bot_scan_telemetry(account_id: int | None, bot_id: int) -> Optional[Dict[str, Any]]:
    """Return the bot's shared latest-pass snapshot, if available."""
    try:
        redis = await get_redis()
        payload = await redis.get(_telemetry_key(account_id, bot_id))
        decoded = json.loads(payload) if payload else None
        return decoded if _valid_telemetry_payload(decoded, account_id, bot_id) else None
    except Exception:
        logger.debug("Bot scan telemetry read failed for bot=%s", bot_id, exc_info=True)
        return None
