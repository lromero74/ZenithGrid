"""
Slippage Guard — Order Book Depth Protection

Checks order book depth before market orders and blocks execution
if estimated slippage exceeds acceptable thresholds.

Buy side: walks ASK side, blocks if VWAP > max_buy_slippage_pct above best ask.
Sell side:
  - Minimum/Trailing mode: blocks if VWAP profit < take_profit_percentage (profit floor).
  - Fixed mode: blocks if VWAP > max_sell_slippage_pct below best bid.

Gracefully skips when book data is unavailable (paper trading, API errors).
"""

import inspect
import logging
from typing import Any, Dict, NamedTuple, Optional, Tuple

from app.services.pnl_service import fee_adjusted_tp_floor

logger = logging.getLogger(__name__)


def _fmt_price(price: float) -> str:
    """Format a price with enough decimals to be meaningful for any coin."""
    if price >= 1.0:
        return f"${price:.2f}"
    elif price >= 0.01:
        return f"${price:.4f}"
    elif price >= 0.0001:
        return f"${price:.6f}"
    else:
        return f"${price:.8f}"


def calculate_vwap_from_bids(
    bids: list, sell_amount: float
) -> Tuple[float, float, bool]:
    """
    Walk bid levels to calculate VWAP for selling `sell_amount` base currency.

    Args:
        bids: List of {"price": str, "size": str} dicts, highest price first.
        sell_amount: Amount of base currency to sell.

    Returns:
        (vwap, filled_amount, fully_filled)
        - vwap: Volume-weighted average price across filled levels.
        - filled_amount: Total base currency that could be filled.
        - fully_filled: Whether the entire sell_amount was filled.
    """
    if sell_amount <= 0 or not bids:
        return 0.0, 0.0, False

    remaining = sell_amount
    total_quote = 0.0
    total_base = 0.0

    for level in bids:
        price = float(level["price"])
        size = float(level["size"])

        if price <= 0 or size <= 0:
            continue

        fill = min(remaining, size)
        total_quote += fill * price
        total_base += fill
        remaining -= fill

        if remaining <= 0:
            break

    if total_base <= 0:
        return 0.0, 0.0, False

    vwap = total_quote / total_base
    fully_filled = remaining <= 1e-12  # float tolerance
    return vwap, total_base, fully_filled


def calculate_vwap_from_asks(
    asks: list, buy_quote_amount: float
) -> Tuple[float, float, bool]:
    """
    Walk ask levels to calculate VWAP for buying with `buy_quote_amount` quote currency.

    Args:
        asks: List of {"price": str, "size": str} dicts, lowest price first.
        buy_quote_amount: Amount of quote currency to spend.

    Returns:
        (vwap, filled_quote, fully_filled)
        - vwap: Volume-weighted average price across filled levels.
        - filled_quote: Total quote currency that could be spent.
        - fully_filled: Whether the entire buy_quote_amount was spent.
    """
    if buy_quote_amount <= 0 or not asks:
        return 0.0, 0.0, False

    remaining_quote = buy_quote_amount
    total_quote = 0.0
    total_base = 0.0

    for level in asks:
        price = float(level["price"])
        size = float(level["size"])

        if price <= 0 or size <= 0:
            continue

        level_quote = price * size  # Total quote available at this level
        spend = min(remaining_quote, level_quote)
        base_filled = spend / price

        total_quote += spend
        total_base += base_filled
        remaining_quote -= spend

        if remaining_quote <= 1e-12:
            break

    if total_base <= 0:
        return 0.0, 0.0, False

    vwap = total_quote / total_base
    fully_filled = remaining_quote <= 1e-12  # float tolerance
    return vwap, total_quote, fully_filled


SELL_BOOK_DEPTH = 250  # levels fetched for sell checks (default 50 understates depth)
DEPTH_BLOCK_PREFIX = "Insufficient book depth"


async def fetch_sell_book(exchange: Any, product_id: str) -> Dict[str, Any]:
    """Fetch the book for a sell check, deeper when the client accepts ``limit``."""
    try:
        has_limit = "limit" in inspect.signature(exchange.get_product_book).parameters
    except (TypeError, ValueError):
        has_limit = False
    if has_limit:
        return await exchange.get_product_book(product_id, limit=SELL_BOOK_DEPTH)
    return await exchange.get_product_book(product_id)


class SellFloor(NamedTuple):
    """Lowest acceptable sell VWAP and the numbers behind it."""
    min_price: float
    mode: str  # "profit" or "slippage"
    tp_pct: float = 0.0
    tp_floor: float = 0.0
    max_slip: float = 0.0
    ref_price: float = 0.0  # avg buy (profit) or best bid (slippage)


def sell_floor(position: Any, config: Dict[str, Any], best_bid: float) -> Optional[SellFloor]:
    """Single source of the 'acceptable VWAP' price for a market sell (None = no floor)."""
    take_profit_mode = config.get("take_profit_mode")
    if take_profit_mode is None:
        if config.get("trailing_take_profit", False):
            take_profit_mode = "trailing"
        elif config.get("min_profit_for_conditions") is not None:
            take_profit_mode = "minimum"
        else:
            take_profit_mode = "fixed"

    if take_profit_mode in ("minimum", "trailing"):
        # Minimum/Trailing: TP% is the profit floor
        tp_pct = config.get("take_profit_percentage") or 3.0
        tp_floor = fee_adjusted_tp_floor(position, tp_pct)
        avg_price = position.average_buy_price
        if avg_price and avg_price > 0:
            return SellFloor(avg_price * (1 + tp_floor / 100), "profit", tp_pct, tp_floor,
                             ref_price=avg_price)
        return None
    # Fixed mode: raw slippage below best bid
    max_sell_slip = config.get("max_sell_slippage_pct") or 0.5
    if best_bid > 0:
        return SellFloor(best_bid * (1 - max_sell_slip / 100), "slippage", max_slip=max_sell_slip,
                         ref_price=best_bid)
    return None


async def check_sell_slippage(
    exchange: Any,
    product_id: str,
    position: Any,
    config: Dict[str, Any],
) -> Tuple[bool, Optional[str]]:
    """
    Check order book depth before a market sell.

    Returns:
        (proceed, reason) — proceed=True means OK to sell, False means block.
        A reason starting with DEPTH_BLOCK_PREFIX means the book is too thin for the
        full size (a candidate for a chunked exit); other reasons are hard holds.
    """
    if not hasattr(exchange, 'get_product_book'):
        return True, None

    try:
        book_data = await fetch_sell_book(exchange, product_id)
    except Exception as e:
        # Fail CLOSED: if we can't fetch the order book, block the trade.
        # During exchange API instability (when slippage is most dangerous),
        # executing a market order with zero slippage protection is unsafe.
        logger.warning(f"Slippage guard: could not fetch book for {product_id}: {e}")
        return False, f"Slippage guard: order book fetch failed for {product_id}: {e}"

    pricebook = book_data.get("pricebook", book_data)
    bids = pricebook.get("bids", [])

    if not bids:
        logger.debug("Slippage guard: no bids in book, skipping check")
        return True, None

    sell_amount = position.total_base_acquired
    if not sell_amount or sell_amount <= 0:
        return True, None

    vwap, filled, fully_filled = calculate_vwap_from_bids(bids, sell_amount)

    if vwap <= 0:
        return True, None

    if not fully_filled:
        reason = (
            f"{DEPTH_BLOCK_PREFIX}: only {filled:.8f} of {sell_amount:.8f}"
            f" base fillable at VWAP {_fmt_price(vwap)}"
        )
        logger.warning(f"Slippage guard BLOCKED sell: {reason}")
        return False, reason

    best_bid = float(bids[0]["price"])
    floor = sell_floor(position, config, best_bid)
    if floor is not None and vwap < floor.min_price:
        if floor.mode == "profit":
            vwap_profit_pct = ((vwap - floor.ref_price) / floor.ref_price) * 100
            reason = (
                f"VWAP profit {vwap_profit_pct:.2f}% < fee-adjusted TP floor {floor.tp_floor:.2f}%"
                f" (for {floor.tp_pct}% net; VWAP {_fmt_price(vwap)} vs avg {_fmt_price(floor.ref_price)})"
            )
        else:
            slip_pct = ((best_bid - vwap) / best_bid) * 100
            reason = (
                f"Sell slippage {slip_pct:.2f}% > max {floor.max_slip}%"
                f" (VWAP {_fmt_price(vwap)} vs best bid {_fmt_price(best_bid)})"
            )
        logger.warning(f"Slippage guard BLOCKED sell: {reason}")
        return False, reason

    return True, None


async def check_buy_slippage(
    exchange: Any,
    product_id: str,
    quote_amount: float,
    config: Dict[str, Any],
) -> Tuple[bool, Optional[str]]:
    """
    Check order book depth before a market buy.

    Returns:
        (proceed, reason) — proceed=True means OK to buy, False means block.
    """
    if not hasattr(exchange, 'get_product_book'):
        return True, None

    try:
        book_data = await exchange.get_product_book(product_id)
    except Exception as e:
        # Fail CLOSED: if we can't fetch the order book, block the trade.
        # During exchange API instability (when slippage is most dangerous),
        # executing a market order with zero slippage protection is unsafe.
        logger.warning(f"Slippage guard: could not fetch book for {product_id}: {e}")
        return False, f"Slippage guard: order book fetch failed for {product_id}: {e}"

    pricebook = book_data.get("pricebook", book_data)
    asks = pricebook.get("asks", [])

    if not asks:
        logger.debug("Slippage guard: no asks in book, skipping check")
        return True, None

    if not quote_amount or quote_amount <= 0:
        return True, None

    vwap, filled_quote, fully_filled = calculate_vwap_from_asks(asks, quote_amount)

    if vwap <= 0:
        return True, None

    if not fully_filled:
        reason = (
            f"Insufficient book depth: only {_fmt_price(filled_quote)} of"
            f" {_fmt_price(quote_amount)} fillable at VWAP {_fmt_price(vwap)}"
        )
        logger.warning(f"Slippage guard BLOCKED buy: {reason}")
        return False, reason

    best_ask = float(asks[0]["price"])
    max_buy_slip = config.get("max_buy_slippage_pct", 0.5)

    if best_ask > 0:
        slip_pct = ((vwap - best_ask) / best_ask) * 100
        if slip_pct > max_buy_slip:
            reason = (
                f"Buy slippage {slip_pct:.2f}% > max {max_buy_slip}%"
                f" (VWAP {_fmt_price(vwap)} vs best ask {_fmt_price(best_ask)})"
            )
            logger.warning(f"Slippage guard BLOCKED buy: {reason}")
            return False, reason

    return True, None
