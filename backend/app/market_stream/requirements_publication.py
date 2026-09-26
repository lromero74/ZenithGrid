"""Publish the stream series the trader warms, for external quote warmers.

Decision D (docs/MODULAR_SERVICES.md): the market stream moves into its own
Rust service. Until strategy requirement derivation is ported, the trader
stays the single source of truth for WHICH series to warm and publishes the
resolved set here; the external service reads it instead of re-deriving it.
"""

import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Any, Mapping

logger = logging.getLogger(__name__)

STREAM_REQUIREMENTS_KEY = "zenith:market-stream:requirements"


def requirements_document(requirements: Mapping[tuple[str, str], int], *, updated_at: str) -> dict:
    """Sorted [product, timeframe, lookback] triples plus a content version."""
    triples = [[product, timeframe, int(lookback)] for (product, timeframe), lookback in sorted(requirements.items())]
    version = hashlib.sha256(json.dumps(triples, separators=(",", ":")).encode()).hexdigest()[:16]
    return {"version": version, "updated_at": updated_at, "requirements": triples}


async def publish_stream_requirements(redis: Any, requirements: Mapping[tuple[str, str], int]) -> None:
    """Advisory publication: failures are logged, never raised (the trader's
    own warming must not depend on an external consumer)."""
    doc = requirements_document(requirements, updated_at=datetime.now(timezone.utc).isoformat())
    try:
        await redis.set(STREAM_REQUIREMENTS_KEY, json.dumps(doc, separators=(",", ":")))
    except Exception as exc:
        logger.warning("Stream requirements publication failed: %s", exc)
