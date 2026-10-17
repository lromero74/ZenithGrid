"""Entry-gate telemetry, quote-override and budget-blocker logging helpers.

Leaf helpers split out of buy_decision.py to keep that module under the
file-size cap. Behavior is unchanged.
"""

import logging
from typing import Any, Dict, Optional

from app.models import Position
from app.services.indicator_log_service import log_indicator_evaluation
from app.trading_engine.order_logger import OrderLogEntry, log_order_to_history
from app.trading_engine.signal_processor._shared import _is_duplicate_failed_order
from app.trading_engine.trade_context import TradeContext

logger = logging.getLogger(__name__)


async def _log_budget_blocker_if_applicable(
    ctx: TradeContext, signal_data: Dict[str, Any],
    position: Optional[Position], quote_amount: Optional[float],
    quote_balance: float, buy_reason: str,
    phase: str, trade_type: str,
) -> None:
    """Record a budget-blocker to indicator_logs + order_history (deduplicated).

    No-op if buy_reason isn't a budget/insufficient message.
    """
    reason_lower = (buy_reason or "").lower()
    if "insufficient" not in reason_lower and "budget" not in reason_lower:
        return

    db, bot = ctx.db, ctx.bot
    product_id, current_price = ctx.product_id, ctx.current_price

    await log_indicator_evaluation(
        db=db,
        bot_id=bot.id,
        product_id=product_id,
        phase=phase,
        conditions_met=False,
        conditions_detail=[{
            "type": "budget",
            "indicator": "Available Balance",
            "operator": "sufficient_for",
            "threshold": quote_amount if quote_amount else 0,
            "actual_value": quote_balance,
            "result": False,
            "reason": buy_reason,
        }],
        indicators_snapshot=signal_data.get("indicators", {}),
        current_price=current_price,
    )

    is_dup = await _is_duplicate_failed_order(
        db, bot.id, product_id, trade_type, buy_reason, position,
    )
    if not is_dup:
        await log_order_to_history(
            db=db, bot=bot, position=position,
            entry=OrderLogEntry(
                product_id=product_id, side="BUY", order_type="MARKET",
                trade_type=trade_type, quote_amount=0.0,
                price=current_price, status="failed",
                error_message=buy_reason,
            ),
        )
        await db.commit()


async def _log_entry_gate_telemetry(ctx, strategy, signal_data) -> None:
    """Phase 1 warn-only telemetry for confluence + trend-alignment gates.

    Runs post-signal on would-be entries. Logs what Phase 2 enforcement
    would block (low confluence, misaligned trend, missing trend data) so
    the flip can be sized from real traffic. Never blocks: entries proceed
    regardless. When ENTRY_GATE_ENFORCE flips True, this same evaluation
    must release the ceiling slot and return blocked instead (Phase 2).
    """
    # Telemetry must never break trading: any failure here degrades to
    # silence, never to a blocked buy or a leaked ceiling slot.
    try:
        from app.utils.entry_gates import (
            compute_confluence_score,
            effective_confluence_threshold,
            trend_allows_entry,
        )

        config = getattr(strategy, "config", None) or {}
        product_id = ctx.product_id

        threshold = effective_confluence_threshold(config)
        if threshold > 0:
            score, basis = compute_confluence_score(signal_data or {})
            if score is None:
                logger.info(
                    f"  📊 [telemetry] {product_id} confluence unevaluable ({basis}); "
                    f"threshold {threshold} not applied"
                )
            elif score < threshold:
                logger.warning(
                    f"  ⚠️ [would-block] {product_id} confluence {score:.1f} < "
                    f"{threshold} ({basis}); Phase 1 warn-only, entry proceeds"
                )

        if config.get("require_trend_alignment", False):
            trend = (signal_data or {}).get("trend_direction", "nodata")
            direction = (signal_data or {}).get("direction", "long")
            if trend == "nodata":
                logger.info(
                    f"  📊 [telemetry] {product_id} no trend data "
                    f"(timeframe {(signal_data or {}).get('trend_timeframe', 'unset')}); "
                    "alignment not applied"
                )
            elif not trend_allows_entry(direction, trend):
                logger.warning(
                    f"  ⚠️ [would-block] {product_id} trend {trend} misaligned with "
                    f"{direction}; Phase 1 warn-only, entry proceeds"
                )
    except Exception:
        logger.debug("entry-gate telemetry failed; entry proceeds", exc_info=True)


def _apply_quote_amount_override(
    signal_data: Dict[str, Any],
    quote_amount: Optional[float],
    quote_balance: float,
) -> Optional[float]:
    """Apply optional webhook/pre-analyzed quote size override (never oversizes).

    Cap order: min(override, engine_quote_amount if set, quote_balance if > 0).
    """
    raw = signal_data.get("_quote_amount_override") if signal_data else None
    if raw is None:
        return quote_amount
    try:
        override = float(raw)
    except (TypeError, ValueError):
        return quote_amount
    if override <= 0 or override != override:
        return quote_amount

    capped = override
    if quote_amount is not None and float(quote_amount) > 0:
        capped = min(capped, float(quote_amount))
    if quote_balance is not None and float(quote_balance) > 0:
        capped = min(capped, float(quote_balance))
    if capped <= 0:
        return quote_amount
    if abs(capped - override) > 1e-12:
        logger.info(
            "  Quote override capped: requested=%.8f applied=%.8f "
            "(engine=%.8f balance=%.8f)",
            override, capped, float(quote_amount or 0), float(quote_balance or 0),
        )
    return capped
