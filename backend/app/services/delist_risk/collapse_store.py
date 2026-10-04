"""Persistence + new-deal gate for daily collapse-risk results.

One JSON row in system.settings (no schema change): the classifier writes the
flagged coins once a day; the trader's new-deal path reads it through a short
in-process cache. Per coin only -- it carries no account data. Data older than
STALE_SECONDS is ignored (fail open): a dead classifier must never freeze
trading.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
import time
from typing import Dict, List, Optional

from sqlalchemy import select

from app.models import Settings
from app.services.delist_risk.collapse_signals import COLLAPSE_BLOCK_SCORE

logger = logging.getLogger(__name__)

COLLAPSE_RISK_KEY = "coin_collapse_risk"
STALE_SECONDS = 48 * 60 * 60
_CACHE_TTL = 60.0

_cache: Optional[tuple] = None  # (monotonic_ts, parsed payload)


@dataclass(frozen=True)
class CollapseRisk:
    score: int
    signals: List[str]
    reasons: List[str]
    computed_at: datetime

    @property
    def blocking(self) -> bool:
        return self.score >= COLLAPSE_BLOCK_SCORE

    def describe(self) -> str:
        return f"collapse risk {self.score} ({', '.join(self.signals)})"


def reset_collapse_cache() -> None:
    """Forget the cached payload (tests, and after a write)."""
    global _cache
    _cache = None


async def save_collapse_risk(db, coins: Dict[str, dict], computed_at: datetime) -> None:
    """coins = {SYMBOL: {score, signals, reasons}}. Caller commits."""
    payload = json.dumps({"computed_at": computed_at.astimezone(timezone.utc).isoformat(), "coins": coins})
    row = (await db.execute(select(Settings).where(Settings.key == COLLAPSE_RISK_KEY))).scalars().first()
    if row is None:
        db.add(Settings(key=COLLAPSE_RISK_KEY, value=payload, value_type="json",
                        description="Daily per-coin collapse-risk scores (advisory; >=5 blocks new deals)"))
    else:
        row.value = payload
        row.value_type = "json"
    reset_collapse_cache()


async def _load_payload(db) -> Optional[dict]:
    global _cache
    if _cache is not None and time.monotonic() - _cache[0] < _CACHE_TTL:
        return _cache[1]
    row = (await db.execute(select(Settings).where(Settings.key == COLLAPSE_RISK_KEY))).scalars().first()
    data = None
    if row is not None and row.value:
        try:
            data = json.loads(row.value)
        except (TypeError, ValueError):
            logger.warning("Ignoring malformed collapse-risk payload")
    _cache = (time.monotonic(), data)
    return data


async def get_collapse_risks(db, now: Optional[datetime] = None) -> Dict[str, CollapseRisk]:
    """All stored coins, or {} when missing/malformed/stale (fail open)."""
    data = await _load_payload(db)
    if not data:
        return {}
    try:
        computed_at = datetime.fromisoformat(data["computed_at"])
        if computed_at.tzinfo is None:
            computed_at = computed_at.replace(tzinfo=timezone.utc)
        coins = data["coins"]
    except (KeyError, TypeError, ValueError, AttributeError):
        return {}
    if not isinstance(coins, dict):
        return {}
    now = now or datetime.now(timezone.utc)
    if (now - computed_at).total_seconds() > STALE_SECONDS:
        logger.debug("Collapse-risk data is stale (computed %s); not blocking", computed_at.isoformat())
        return {}
    out = {}
    for sym, v in coins.items():
        try:
            out[sym.upper()] = CollapseRisk(int(v["score"]), list(v.get("signals", [])),
                                            list(v.get("reasons", [])), computed_at)
        except (KeyError, TypeError, ValueError):
            continue
    return out


async def get_new_deal_block(db, base_symbol: str, now: Optional[datetime] = None) -> Optional[CollapseRisk]:
    """The coin's CollapseRisk if it must not receive NEW deals, else None."""
    risk = (await get_collapse_risks(db, now)).get(base_symbol.upper())
    return risk if risk is not None and risk.blocking else None
