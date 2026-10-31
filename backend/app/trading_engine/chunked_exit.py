"""Chunked exit — sell a position larger than book depth in floor-respecting pieces.

When the slippage guard blocks a market take-profit ONLY because the book cannot
absorb the whole position, sell the largest chunk whose VWAP still clears the same
floor the guard uses (``book_depth_guard.sell_floor``); the rest follows on later
cycles through the existing partial-sell path.
"""

import logging
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import select

from app.models import Trade
from app.services.order_validation import get_product_minimums
from app.trading_engine.book_depth_guard import _fmt_price, fetch_sell_book, sell_floor
from app.utils.timeutil import utcnow

logger = logging.getLogger(__name__)


def max_sellable_chunk(
    bids: List[Dict[str, Any]], max_base: float, min_vwap_price: float, min_base: float,
) -> Tuple[float, float]:
    """Largest base amount <= max_base sellable into ``bids`` (best first) with
    cumulative VWAP >= min_vwap_price. Returns (chunk_base, vwap); (0, 0) if the
    chunk is below ``min_base`` or would strand a remainder under ``min_base``
    that cannot be sold together with it."""
    base = quote = 0.0
    for level in bids:
        price, size = float(level["price"]), float(level["size"])
        if price <= 0 or size <= 0:
            continue
        take = min(size, max_base - base)
        limited = False
        if price < min_vwap_price:
            slack = quote - min_vwap_price * base  # quote we may give up vs the floor
            allowed = slack / (min_vwap_price - price) if slack > 0 else 0.0
            if allowed < take:
                take, limited = max(allowed, 0.0), True
        base += take
        quote += take * price
        if limited or base >= max_base - 1e-12:
            break
    if base >= max_base - 1e-12:
        base = max_base
    elif max_base - base < min_base:
        base = max_base - min_base  # never strand sub-minimum dust
    if base <= 0 or base < min_base:
        return 0, 0
    return base, _vwap(bids, base)


def _quote_for(bids: List[Dict[str, Any]], amount: float) -> float:
    remaining, total = amount, 0.0
    for level in bids:
        fill = min(remaining, float(level["size"]))
        if fill > 0:
            total += fill * float(level["price"])
            remaining -= fill
        if remaining <= 1e-12:
            break
    return total


def _vwap(bids: List[Dict[str, Any]], amount: float) -> float:
    return _quote_for(bids, amount) / amount


async def plan_chunked_exit(
    exchange: Any, product_id: str, position: Any, config: Dict[str, Any],
    progress: Optional[Dict[str, Any]] = None,
) -> Tuple[float, str]:
    """Plan a chunk for a depth-blocked sell. Returns (chunk_base, message);
    chunk_base == 0 means pause (message is the hold reason).

    ``progress`` is caller-side ``get_exit_progress`` output (same pattern as
    the slippage inputs: this module does no DB reads). When it shows sold
    chunks and a last fill older than the optional ``chunk_stall_minutes``
    config (default 30), the plan adds a stall note but continues to sell any
    chunk that is otherwise fillable.
    """
    try:
        book = await fetch_sell_book(exchange, product_id)
        pricebook = book.get("pricebook", book)
        bids = pricebook.get("bids", [])
        total = float(position.total_base_acquired or 0.0)
        if not bids or total <= 0:
            return 0.0, "Chunked exit paused: no bids"
        floor = sell_floor(position, config, float(bids[0]["price"]))
        floor_price = floor.min_price if floor else 0.0
        mins = await get_product_minimums(exchange, product_id)
        min_base = float(mins["base_min_size"])
    except Exception as e:
        return 0.0, f"Chunked exit paused: book/minimums unavailable ({e})"
    # Dust terminus: only a sub-minimum crumb remains, so chunking is complete.
    # Hold here. The full-amount close lifecycle is the SOLE owner of dust
    # closes (sell_executor._prepare_market_sell_amount ->
    # _close_sell_position_as_dust; full-close rule in
    # sell_bookkeeping._create_sell_trade_record ~L121). This branch never sets
    # an override and never closes: it must not fight the executor's
    # dust-close path. Do NOT change the close lifecycle.
    if 0 < total < min_base:
        return 0.0, (f"Chunked exit paused: dust remainder {total} "
                     f"below minimum {min_base} — chunking complete")
    # Stall note: chunks were sold but no fill has landed within
    # chunk_stall_minutes (optional bot/strategy config, default 30). A fill
    # records a partial_sell, so last_chunk_at is the progress signal
    # (progress["remaining_base"] is always the live total_base_acquired,
    # identical to ``total`` here, so comparing the two is a tautology and
    # carries no stall information). A stall cannot latch a hold because a
    # paused plan sells nothing and therefore cannot advance last_chunk_at.
    stall_note = None
    if progress:
        try:
            stall_raw = config.get("chunk_stall_minutes", 30)
            stall_minutes = float(30 if stall_raw is None else stall_raw)
            prog_chunks = int(progress.get("chunks") or 0)
            last_chunk_at = progress.get("last_chunk_at")
            last_naive = (last_chunk_at.replace(tzinfo=None) if last_chunk_at.tzinfo
                          else last_chunk_at)
            age_minutes = (utcnow() - last_naive).total_seconds() / 60.0
            if prog_chunks > 0 and age_minutes > stall_minutes:
                stall_note = (f"stalled — no fill progress since {last_chunk_at} "
                              f"({prog_chunks} chunks sold)")
        except (TypeError, ValueError, AttributeError):
            pass  # malformed progress/config: skip the stall signal, chunk normally
    chunk, vwap = max_sellable_chunk(bids, total, floor_price, min_base)
    if chunk <= 0:
        message = (f"Chunked exit paused: no chunk >= min {min_base} fillable at floor "
                   f"{_fmt_price(floor_price)}")
        if stall_note:
            message = f"{message}; {stall_note}"
        return 0.0, message
    message = (f"Chunked exit: selling {chunk:.8f} of {total:.8f} base "
               f"(VWAP {_fmt_price(vwap)} >= floor {_fmt_price(floor_price)})")
    if stall_note:
        message = f"{message}; {stall_note}"
    return chunk, message


async def get_exit_progress(
    db: Any, position: Any, min_base: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """Sale-in-progress state from 'partial_sell' trades since the position's last buy.

    ``min_base`` is the optional exchange base minimum: when given and the
    remainder sits strictly below it, ``is_dust_remainder`` is True (the dust
    terminus in ``plan_chunked_exit``). Callers without minimums get False.
    """
    rows = (await db.execute(
        select(Trade).where(Trade.position_id == position.id).order_by(Trade.timestamp)
    )).scalars().all()
    last_buy = max((t.timestamp for t in rows if t.side == "buy"), default=None)
    chunks = [t for t in rows if t.trade_type == "partial_sell"
              and (last_buy is None or t.timestamp > last_buy)]
    if not chunks:
        return None
    sold = sum(float(t.base_amount or 0.0) for t in chunks)
    quote = sum(float(t.quote_amount or 0.0) for t in chunks)
    remaining = float(position.total_base_acquired or 0.0)
    try:
        is_dust = min_base is not None and 0 < remaining < float(min_base)
    except (TypeError, ValueError):
        is_dust = False
    return {
        "sold_base": sold,
        "chunks": len(chunks),
        "avg_price": quote / sold if sold > 0 else 0.0,
        "remaining_base": remaining,
        "started_at": chunks[0].timestamp,
        "last_chunk_at": chunks[-1].timestamp,
        "is_dust_remainder": bool(is_dust),
    }
