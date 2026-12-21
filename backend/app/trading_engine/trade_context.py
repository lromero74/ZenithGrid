"""
Trade context dataclass — bundles the common parameters threaded through
signal processing and order execution functions.
"""

from dataclasses import dataclass
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.exchange_clients.base import ExchangeClient
from app.models import Bot
from app.strategies import TradingStrategy
from app.exchange_clients.trading_client import TradingClient
from app.market_stream.entry_authorizer import EntryAuthorizationSession


@dataclass
class TradeContext:
    """Common parameters for trading engine operations."""
    db: AsyncSession
    exchange: ExchangeClient
    trading_client: TradingClient
    bot: Bot
    product_id: str
    current_price: float
    strategy: Optional[TradingStrategy] = None
    entry_authorization: Optional[EntryAuthorizationSession] = None
    # Why the computed budget came out as it did, when the cause is worth naming
    # (e.g. a FULL-mode pair pool exhausted by sibling deals). Threaded into the
    # strategy's budget-blocker message so the persisted reason explains it.
    budget_note: Optional[str] = None
    # What the entry volume gate saw for this pair evaluation. Carried from
    # the preflight to position creation and stored in the position's
    # strategy_config_snapshot under "entry_volume_gate". None until the
    # preflight evaluates the gate for this evaluation.
    entry_volume_gate_audit: Optional[dict] = None
    # Deal-exchange split (Step 1c, trap T2): calculate_soft_ceiling returns
    # the COUNTING max (configured + net borrowed slots) for admission, and
    # records the pre-exchange SIZING max here. Per-position split divisors
    # must read this field, never the counting return value, so a borrowed
    # slot can never shrink a deal's budget.
    sizing_max_deals: Optional[int] = None
