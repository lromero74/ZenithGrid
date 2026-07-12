"""Authoritative resolver for a deal's execution mode + maker-side pricing.

Single source of truth for two things every execution path needs:

1. ``resolve_execution_type`` — which execution type a leg of a deal uses.
   A per-deal override (``positions.execution_override``) wins over the bot's
   frozen ``strategy_config_snapshot``; absent both, the safe default is
   ``market`` (taker, immediate fill).

2. ``passive_limit_price`` — the "join the touch" maker price for a post-only
   limit order: BUY rests at the best bid, SELL rests at the best ask. Combined
   with ``post_only=True`` on the order, this guarantees the maker fee (Coinbase
   rejects anything that would cross).

Keep this the ONLY place these two decisions are made — mirrored copies drift.
"""
from typing import Optional

MARKET = "market"
LIMIT = "limit"
POST_ONLY_LIMIT = "post_only_limit"

# Values a per-deal override may take. A junk/unknown override is ignored so a
# bad write can never silently change execution behavior.
_VALID_OVERRIDES = frozenset({MARKET, POST_ONLY_LIMIT})


def strategy_needs_live_spread(strategy_type: Optional[str], config: Optional[dict]) -> bool:
    """Return True when a strategy actually needs a live spread quote.

    Most candle-driven strategies never reference spread_pct, so fetching the
    ticker just to compute spread adds an avoidable API call on the pair
    timeout path. We keep live spread only for strategies or configs that can
    actually consume it.
    """
    if strategy_type in {"market_making", "spatial_arbitrage"}:
        return True
    if not config:
        return False

    stack = [config]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            if "spread_pct" in item:
                return True
            if item.get("type") == "spread_pct":
                return True
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return False


def resolve_execution_type(position, config: Optional[dict], leg: str) -> str:
    """Resolve the execution type for one leg of a deal.

    Args:
        position: the Position (read for ``execution_override``; may be None).
        config: the deal's frozen ``strategy_config_snapshot`` (may be None).
        leg: which leg — ``base_execution_type`` (entry), ``dca_execution_type``
            (safety), or ``take_profit_order_type`` (exit).

    Precedence: valid per-deal override → snapshot's per-leg value → ``market``.
    """
    override = getattr(position, "execution_override", None)
    if override in _VALID_OVERRIDES:
        return override
    if not config:
        return MARKET
    return config.get(leg, MARKET)


def passive_limit_price(side: str, ticker: dict) -> Optional[float]:
    """Maker-side "join the touch" price. BUY → best bid, SELL → best ask.

    Returns None when the needed side of the book is unavailable — callers must
    skip the cycle rather than guess (guessing risks crossing → taker, or a bad
    fill).
    """
    ticker = ticker or {}
    if side.upper() == "BUY":
        price = float(ticker.get("best_bid") or ticker.get("bid") or 0)
    else:
        price = float(ticker.get("best_ask") or ticker.get("ask") or 0)
    return price or None


def mid_price(ticker: dict) -> Optional[float]:
    """Mark price = midpoint of best bid/ask, or None when either is missing.

    The single implementation of the executors'/signal paths' (bid+ask)/2 —
    callers decide their own fallback when this returns None.
    """
    best_bid = float(ticker.get("best_bid", 0) or ticker.get("bid", 0) or 0)
    best_ask = float(ticker.get("best_ask", 0) or ticker.get("ask", 0) or 0)
    if best_bid > 0 and best_ask > 0:
        return (best_bid + best_ask) / 2
    return None


def ticker_spread_pct(ticker: dict) -> Optional[float]:
    """Live bid/ask spread as a percentage of the mid price, or None."""
    best_bid = float(ticker.get("best_bid", 0) or ticker.get("bid", 0) or 0)
    best_ask = float(ticker.get("best_ask", 0) or ticker.get("ask", 0) or 0)
    if best_bid > 0 and best_ask > 0:
        mid = (best_bid + best_ask) / 2
        if mid > 0:
            return (best_ask - best_bid) / mid * 100
    return None
