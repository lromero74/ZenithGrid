"""Delist-risk classifier: metrics screen → AI fundamentals pass → tag coins
DELIST_RISK on the global (user_id NULL) category rows.

Precedence rules (critical — live trading + human overrides):
- Never overwrite a human-set [BLACKLISTED] (final).
- Only touch GLOBAL rows (user_id IS NULL); per-user overrides are the user's.
- When flagging, store the coin's PRIOR category in the note ("(was X)") so
  recovery can restore it. If the coin had no category, "(was NONE)" → on
  recovery the classifier-created row is deleted.
- Idempotent; graceful on shutdown (CancelledError).
"""
import asyncio
from datetime import datetime, timezone
import logging
import re
from typing import Callable, Dict, List, Optional

from sqlalchemy import select

from app.constants import DELIST_RISK_CATEGORY, VALID_CATEGORIES
from app.models import BlacklistedCoin, Settings
from app.services.coin_review_service import ai_review_delist_candidates, get_tracked_coins
from app.services.delist_risk.metrics import (
    compute_coin_metrics,
    fetch_book_context,
    is_metric_candidate,
)

logger = logging.getLogger(__name__)

_WAS_RE = re.compile(r"\(was ([A-Z_]+)\)")
DELIST_RISK_LAST_COMPLETED_KEY = "delist_risk_classifier_last_completed_at"
DELIST_RISK_MIN_INTERVAL_SECONDS = 23 * 60 * 60


def category_of(reason: Optional[str]) -> Optional[str]:
    """The [CATEGORY] prefix of a reason, or None if unprefixed/unknown."""
    if not reason:
        return None
    for cat in VALID_CATEGORIES:
        if reason.startswith(f"[{cat}]"):
            return cat
    return None


def parse_prior_category(reason: Optional[str]) -> Optional[str]:
    """Extract the '(was X)' prior category stored when we flagged the coin."""
    if not reason:
        return None
    m = _WAS_RE.search(reason)
    return m.group(1) if m else None


def build_delist_reason(metric_reasons: List[str], ai_reason: str, prior: Optional[str]) -> str:
    """Compose the [DELIST_RISK] reason, preserving the prior category."""
    metrics = "; ".join(metric_reasons[:2])
    ai = f" — {ai_reason}" if ai_reason else ""
    return f"[{DELIST_RISK_CATEGORY}] {metrics}{ai} (was {prior or 'NONE'})"[:500]


async def _get_last_delist_risk_run_timestamp(db) -> Optional[datetime]:
    result = await db.execute(select(Settings).where(Settings.key == DELIST_RISK_LAST_COMPLETED_KEY))
    setting = result.scalars().first()
    if setting is None or not setting.value:
        return None
    try:
        completed_at = datetime.fromisoformat(setting.value)
    except (TypeError, ValueError):
        logger.warning("Ignoring malformed durable delist-risk completion timestamp")
        return None
    if completed_at.tzinfo is None or completed_at.utcoffset() is None:
        completed_at = completed_at.replace(tzinfo=timezone.utc)
    return completed_at.astimezone(timezone.utc)


async def _record_delist_risk_run_timestamp(db, completed_at: datetime) -> None:
    result = await db.execute(select(Settings).where(Settings.key == DELIST_RISK_LAST_COMPLETED_KEY))
    setting = result.scalars().first()
    value = completed_at.astimezone(timezone.utc).isoformat()
    if setting is None:
        db.add(Settings(
            key=DELIST_RISK_LAST_COMPLETED_KEY,
            value=value,
            value_type="datetime",
            description="Durable completion time for the global daily delist-risk classifier",
        ))
    else:
        setting.value = value
        setting.value_type = "datetime"


async def run_delist_risk_classifier_once(
    session_maker=None,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    initialize_missing_cadence: bool = False,
) -> Dict[str, int]:
    """Score the coin universe, tag confirmed delist-risk coins, and restore any
    that have recovered. Returns {flagged, restored, candidates}."""
    from app.database import async_session_maker as _default_sm
    sm = session_maker or _default_sm
    stats = {"flagged": 0, "restored": 0, "candidates": 0}
    try:
        started_at = clock()
        if started_at.tzinfo is None or started_at.utcoffset() is None:
            raise ValueError("delist-risk classifier clock must be timezone-aware")
        started_at = started_at.astimezone(timezone.utc)
        async with sm() as db:
            last_completed_at = await _get_last_delist_risk_run_timestamp(db)
            if last_completed_at is None and initialize_missing_cadence:
                await _record_delist_risk_run_timestamp(db, started_at)
                await db.commit()
                logger.info("Delist-risk classifier: initialized durable cadence without a startup rerun")
                return stats
        if last_completed_at is not None:
            age_seconds = (started_at - last_completed_at).total_seconds()
            if 0 <= age_seconds < DELIST_RISK_MIN_INTERVAL_SECONDS:
                logger.info(
                    "Delist-risk classifier: last completed %.1fh ago, skipping restart-triggered run",
                    age_seconds / 3600,
                )
                return stats

        # 1. Universe: tracked coins ∪ currently-categorized global coins.
        try:
            tracked = {s.upper() for s in await get_tracked_coins(session_maker=sm)}
        except Exception as e:
            logger.warning(f"Delist-risk: could not load tracked coins: {e}")
            tracked = set()
        async with sm() as db:
            existing_rows = (await db.execute(
                select(BlacklistedCoin).where(BlacklistedCoin.user_id.is_(None))
            )).scalars().all()
        existing_by_sym = {c.symbol.upper(): (c.reason or "") for c in existing_rows}
        universe = tracked | set(existing_by_sym.keys())

        # 2. Metrics screen (per-coin resilient) — never let one bad coin abort the run.
        # Book/catalog context comes from ONE cached call, not per coin.
        try:
            book_context = await fetch_book_context(sorted(universe))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug(f"Delist-risk: book context unavailable: {e}")
            book_context = {}
        candidates: Dict[str, List[str]] = {}
        for sym in sorted(universe):
            # Skip human blacklist — final, never re-evaluated.
            # A human blacklist has either a NULL reason or a reason without
            # any [CATEGORY] prefix (category_of returns None for both).
            # We must NOT skip [DELIST_RISK] coins — those need re-evaluation.
            sym_reason = existing_by_sym.get(sym, "")
            if sym_reason and not sym_reason.startswith(f"[{DELIST_RISK_CATEGORY}]"):
                if not any(sym_reason.startswith(f"[{c}]") for c in
                           ["APPROVED", "BORDERLINE", "QUESTIONABLE", "MEME"]):
                    # No known category prefix → human blacklist (null or raw text)
                    continue
            elif not sym_reason:
                # NULL reason → human blacklist with no reason text
                continue
            try:
                m = await compute_coin_metrics(f"{sym}-USD", book_ctx=book_context.get(sym))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.debug(f"Delist-risk: metrics failed for {sym}: {e}")
                continue
            flagged, reasons = is_metric_candidate(m)
            if flagged:
                candidates[sym] = reasons
        stats["candidates"] = len(candidates)

        # 3. AI fundamentals pass — only on metric candidates (cost).
        ai = await ai_review_delist_candidates(candidates) if candidates else {}
        confirmed = {s: candidates[s] for s in candidates if ai.get(s, {}).get("risk")}

        # 4. Apply (single transaction). Re-read to avoid stale state.
        async with sm() as db:
            rows = {c.symbol.upper(): c for c in (await db.execute(
                select(BlacklistedCoin).where(BlacklistedCoin.user_id.is_(None))
            )).scalars().all()}

            for sym, reasons in confirmed.items():
                cur = rows.get(sym)
                cur_reason = (cur.reason if cur else "") or ""
                if not cur_reason or not any(cur_reason.startswith(f"[{c}]") for c in
                                             ["APPROVED", "BORDERLINE", "QUESTIONABLE", "MEME",
                                              DELIST_RISK_CATEGORY]):
                    continue  # human blacklist (null or no prefix) wins
                if cur_reason.startswith(f"[{DELIST_RISK_CATEGORY}]"):
                    continue  # already flagged (idempotent)
                prior = category_of(cur_reason) if cur else None
                new_reason = build_delist_reason(reasons, str(ai.get(sym, {}).get("reason", "")), prior)
                if cur:
                    cur.reason = new_reason
                else:
                    db.add(BlacklistedCoin(symbol=sym, user_id=None, reason=new_reason))
                stats["flagged"] += 1

            # Restore coins that were flagged but are no longer confirmed (recovered).
            for sym, cur in rows.items():
                if (cur.reason or "").startswith(f"[{DELIST_RISK_CATEGORY}]") and sym not in confirmed:
                    prior = parse_prior_category(cur.reason)
                    if prior in (None, "NONE"):
                        await db.delete(cur)  # classifier created it; nothing to restore
                    else:
                        cur.reason = f"[{prior}] (restored from delist-risk watch)"
                    stats["restored"] += 1

            await _record_delist_risk_run_timestamp(db, clock())
            await db.commit()

        logger.info(f"Delist-risk classifier: {stats}")
        return stats
    except asyncio.CancelledError:
        logger.debug("Delist-risk classifier cancelled (shutdown)")
        return stats
    except Exception as e:
        logger.error(f"Delist-risk classifier error: {e}", exc_info=True)
        return stats
