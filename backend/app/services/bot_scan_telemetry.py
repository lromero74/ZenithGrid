"""Redis-backed latest-pass telemetry shared by web and trader processes."""

import json
import logging
from typing import Any, Dict, Optional

from app.redis_client import get_redis

logger = logging.getLogger(__name__)
BOT_SCAN_TELEMETRY_TTL_SECONDS = 86400


async def update_bot_scan_telemetry(bot_id: int, **fields: Any) -> Optional[Dict[str, Any]]:
    """Merge fields into a bot's shared latest-pass snapshot."""
    try:
        redis = await get_redis()
        key = f"zenith:bot-scan-telemetry:{bot_id}"
        existing = await redis.get(key)
        snapshot = json.loads(existing) if existing else {"bot_id": bot_id}
        snapshot.update(fields)
        await redis.set(key, json.dumps(snapshot), ex=BOT_SCAN_TELEMETRY_TTL_SECONDS)
        return dict(snapshot)
    except Exception:
        logger.debug("Bot scan telemetry update failed for bot=%s", bot_id, exc_info=True)
        return None


async def get_bot_scan_telemetry(bot_id: int) -> Optional[Dict[str, Any]]:
    """Return the bot's shared latest-pass snapshot, if available."""
    try:
        redis = await get_redis()
        payload = await redis.get(f"zenith:bot-scan-telemetry:{bot_id}")
        return json.loads(payload) if payload else None
    except Exception:
        logger.debug("Bot scan telemetry read failed for bot=%s", bot_id, exc_info=True)
        return None
