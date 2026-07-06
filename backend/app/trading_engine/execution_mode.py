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
