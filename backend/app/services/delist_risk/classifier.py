"""Delist-risk classifier: metrics screen → AI fundamentals pass → tag coins
DELIST_RISK on the global (user_id NULL) category rows.

Exchange scope (critical — a Coinbase delisting is still tradeable on Binance):
- Runs are scoped to one exchange (default "coinbase", the only wired one).
  Only rows with exchange NULL (human bans, legacy rows) or matching the run
  are read; rows the run touches are stamped with the exchange. Human rows
  (NULL/unprefixed reason) are never touched and stay global.
- AI-confirmed actually-delisted coins are written as BLACKLISTED rows
  (exchange-scoped, final — never auto-restored).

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

from sqlalchemy import or_, select

from app.constants import DELIST_RISK_CATEGORY
from app.services.coin_category_filter import category_of
from app.models import BlacklistedCoin, Settings
from app.services.coin_review_service import ai_review_delist_candidates, get_tracked_coins
from app.services.delist_risk.coingecko_supply import fetch_supply_table
from app.services.delist_risk.collapse_signals import COLLAPSE_BLOCK_SCORE
from app.services.delist_risk.collapse_store import save_collapse_risk
from app.services.delist_risk.metrics import (
    compute_coin_metrics,
    fetch_book_context,
    is_metric_candidate,
)

logger = logging.getLogger(__name__)

_WAS_RE = re.compile(r"\(was ([A-Z_]+)\)")
DELIST_RISK_LAST_COMPLETED_KEY = "delist_risk_classifier_last_completed_at"
# Stamped when a real run starts, success or not: a run that keeps failing
# (e.g. AI provider out of credits) must not re-scan every hourly tick.
DELIST_RISK_LAST_ATTEMPTED_KEY = "delist_risk_classifier_last_attempted_at"
DELIST_RISK_MIN_INTERVAL_SECONDS = 23 * 60 * 60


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


# Only coinbase is wired today: metrics read Coinbase USD books and the AI
# prompt is Coinbase-worded. Other exchanges return zeros (explicit, tested).
WIRED_DELIST_EXCHANGES = ("coinbase",)


def _normalize_exchange(exchange: Optional[str]) -> str:
    return (exchange or "coinbase").strip().lower() or "coinbase"


def _in_scope(row_exchange: object, scope: str) -> bool:
    """Whether a blacklist row belongs to this run's exchange scope."""
    if row_exchange is None:
        return True
    if not isinstance(row_exchange, str) or not row_exchange.strip():
        return True
    return row_exchange.strip().lower() == scope


def build_delist_blacklist_reason(ai_reason: str, prior: Optional[str], exchange: str) -> str:
    """Compose the BLACKLISTED reason for an AI-confirmed delisting.

    No [CATEGORY] prefix — BLACKLISTED rows carry plain reasons by
    convention, and the suffix still records the prior category for humans.
    These rows are final: recovery never touches non-DELIST_RISK rows.
    """
    venue = exchange.strip().capitalize() or "Coinbase"
    ai = f": {ai_reason}" if ai_reason else ""
    return f"Delisted from {venue} per AI review{ai} (was {prior or 'NONE'})"[:500]


async def _get_last_delist_risk_run_timestamp(db, key: str = DELIST_RISK_LAST_COMPLETED_KEY) -> Optional[datetime]:
    result = await db.execute(select(Settings).where(Settings.key == key))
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


async def _record_delist_risk_run_timestamp(
    db, completed_at: datetime, key: str = DELIST_RISK_LAST_COMPLETED_KEY,
) -> None:
    result = await db.execute(select(Settings).where(Settings.key == key))
    setting = result.scalars().first()
    value = completed_at.astimezone(timezone.utc).isoformat()
    if setting is None:
        what = "completion" if key == DELIST_RISK_LAST_COMPLETED_KEY else "attempt"
        db.add(Settings(
            key=key,
            value=value,
            value_type="datetime",
            description=f"Durable {what} time for the global daily delist-risk classifier",
        ))
    else:
        setting.value = value
        setting.value_type = "datetime"


async def run_delist_risk_classifier_once(
    session_maker=None,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    initialize_missing_cadence: bool = False,
    exchange: str = "coinbase",
) -> Dict[str, int]:
    """Score the coin universe, tag confirmed delist-risk coins, blacklist
    AI-confirmed delistings, and restore any that have recovered.
    Returns {flagged, restored, candidates, delisted}.

    The run is scoped to one exchange: only rows with exchange NULL or
    matching are read, and rows it touches are stamped with the exchange.
    Metrics and the AI prompt are Coinbase-wired, so any other exchange is
    an explicit no-op until its sources exist.
    """
    scope = _normalize_exchange(exchange)
    stats = {"flagged": 0, "restored": 0, "candidates": 0, "delisted": 0}
    if scope not in WIRED_DELIST_EXCHANGES:
        logger.info("Delist-risk classifier: exchange %r not wired yet, skipping run", scope)
        return stats
    from app.database import async_session_maker as _default_sm
    sm = session_maker or _default_sm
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
            last_attempted_at = await _get_last_delist_risk_run_timestamp(db, DELIST_RISK_LAST_ATTEMPTED_KEY)
        for label, last_at in (("completed", last_completed_at), ("attempted", last_attempted_at)):
            if last_at is None:
                continue
            age_seconds = (started_at - last_at).total_seconds()
            if 0 <= age_seconds < DELIST_RISK_MIN_INTERVAL_SECONDS:
                logger.info(
                    "Delist-risk classifier: last %s %.1fh ago, skipping this tick",
                    label, age_seconds / 3600,
                )
                return stats
        async with sm() as db:
            await _record_delist_risk_run_timestamp(db, started_at, DELIST_RISK_LAST_ATTEMPTED_KEY)
            await db.commit()

        # 1. Universe: tracked coins ∪ currently-categorized global coins.
        try:
            tracked = {s.upper() for s in await get_tracked_coins(session_maker=sm)}
        except Exception as e:
            logger.warning(f"Delist-risk: could not load tracked coins: {e}")
            tracked = set()
        async with sm() as db:
            existing_rows = (await db.execute(
                select(BlacklistedCoin).where(
                    BlacklistedCoin.user_id.is_(None),
                    or_(BlacklistedCoin.exchange.is_(None), BlacklistedCoin.exchange == scope),
                )
            )).scalars().all()
        # A legacy NULL row and a stamped row can coexist for one symbol;
        # the stamped row wins for this run.
        ordered = sorted(
            existing_rows,
            key=lambda r: 0 if ((r.exchange or "").strip().lower() == scope) else 1,
        )
        existing_by_sym = {}
        for c in ordered:
            existing_by_sym.setdefault(c.symbol.upper(), (c.reason or ""))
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
        try:
            supply_table = await fetch_supply_table()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(f"Delist-risk: CoinGecko supply unavailable: {e}")
            supply_table = {}
        candidates: Dict[str, List[str]] = {}
        collapse_watch: Dict[str, List[str]] = {}
        collapse_scores: Dict[str, dict] = {}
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
                m = await compute_coin_metrics(f"{sym}-USD", book_ctx=book_context.get(sym),
                                               supply=supply_table.get(sym))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.debug(f"Delist-risk: metrics failed for {sym}: {e}")
                continue
            flagged, reasons = is_metric_candidate(m)
            if flagged:
                candidates[sym] = reasons
            if m.collapse is not None and m.collapse.flagged:
                collapse_watch[sym] = m.collapse.reasons  # no category/blacklist change
                collapse_scores[sym] = {"score": m.collapse.score, "signals": m.collapse.signals,
                                        "reasons": m.collapse.reasons}
        stats["candidates"] = len(candidates)
        if collapse_watch:
            logger.warning("Collapse-risk watch (score >= %d blocks NEW deals): %s", COLLAPSE_BLOCK_SCORE, {
                s: "; ".join(r) for s, r in sorted(collapse_watch.items())})

        # 3. AI fundamentals pass — only on metric candidates (cost).
        ai = await ai_review_delist_candidates(candidates) if candidates else {}
        confirmed = {s: candidates[s] for s in candidates if ai.get(s, {}).get("risk")}
        delisted_syms = {s for s in candidates if ai.get(s, {}).get("delisted")}

        # 4. Apply (single transaction). Re-read to avoid stale state.
        async with sm() as db:
            scoped = (await db.execute(
                select(BlacklistedCoin).where(
                    BlacklistedCoin.user_id.is_(None),
                    or_(BlacklistedCoin.exchange.is_(None), BlacklistedCoin.exchange == scope),
                )
            )).scalars().all()
            rows: dict = {}
            for c in sorted(
                scoped,
                key=lambda r: 0 if ((r.exchange or "").strip().lower() == scope) else 1,
            ):
                rows.setdefault(c.symbol.upper(), c)

            for sym in confirmed.keys() | delisted_syms:
                cur = rows.get(sym)
                cur_reason = (cur.reason if cur else "") or ""
                if not cur_reason or not any(cur_reason.startswith(f"[{c}]") for c in
                                             ["APPROVED", "BORDERLINE", "QUESTIONABLE", "MEME",
                                              DELIST_RISK_CATEGORY]):
                    continue  # human blacklist (null or no prefix) wins — final
                prior = category_of(cur_reason) if cur else None
                if sym in delisted_syms:
                    # AI says actually delisted: blacklist (scoped, final).
                    new_reason = build_delist_blacklist_reason(
                        str(ai.get(sym, {}).get("reason", "")), prior, scope,
                    )
                    if cur:
                        cur.reason = new_reason
                        cur.exchange = scope
                    else:
                        db.add(BlacklistedCoin(symbol=sym, user_id=None, reason=new_reason,
                                               exchange=scope))
                    stats["delisted"] += 1
                    continue
                if cur_reason.startswith(f"[{DELIST_RISK_CATEGORY}]"):
                    continue  # already flagged (idempotent)
                reasons = confirmed[sym]
                new_reason = build_delist_reason(reasons, str(ai.get(sym, {}).get("reason", "")), prior)
                if cur:
                    cur.reason = new_reason
                    cur.exchange = scope
                else:
                    db.add(BlacklistedCoin(symbol=sym, user_id=None, reason=new_reason,
                                           exchange=scope))
                stats["flagged"] += 1

            # Restore coins that were flagged but are no longer confirmed (recovered).
            # Only DELIST_RISK rows: BLACKLISTED rows (human or AI-delisted) are final.
            for sym, cur in rows.items():
                if (cur.reason or "").startswith(f"[{DELIST_RISK_CATEGORY}]") and sym not in confirmed:
                    prior = parse_prior_category(cur.reason)
                    if prior in (None, "NONE"):
                        await db.delete(cur)  # classifier created it; nothing to restore
                    else:
                        cur.reason = f"[{prior}] (restored from delist-risk watch)"
                        cur.exchange = scope
                    stats["restored"] += 1

            await save_collapse_risk(db, collapse_scores, clock())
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
