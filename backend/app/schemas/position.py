"""Position-related Pydantic schemas"""

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, computed_field


class LadderStep(BaseModel):
    """One resting limit-ladder sell: placed (resting), filled, or cancelled."""

    price: float
    base_size: float
    filled_base: float = 0.0
    status: Literal["placed", "filled", "cancelled"]


class ExitProgress(BaseModel):
    """Sale in progress: partial_sell chunks since the last buy plus any limit-ladder steps."""

    sold_base: float
    chunks: int
    avg_price: float
    remaining_base: float
    started_at: datetime
    last_chunk_at: datetime
    is_dust_remainder: bool = False
    ladder_steps: List[LadderStep] = []


class PositionResponse(BaseModel):
    id: int
    bot_id: Optional[int] = None
    account_id: Optional[int] = None  # For multi-account support
    user_attempt_number: Optional[int] = None  # Sequential attempt number (ALL attempts: success + failed)
    user_deal_number: Optional[int] = None  # Deal number (SUCCESSFUL deals only)
    product_id: str = "ETH-BTC"
    status: str
    opened_at: datetime
    closed_at: Optional[datetime]
    strategy_config_snapshot: Optional[dict] = None  # Frozen config from bot at position creation
    initial_quote_balance: float  # BTC or USD
    max_quote_allowed: float  # BTC or USD
    total_quote_spent: float  # BTC or USD
    total_base_acquired: float  # ETH, ADA, etc.
    average_buy_price: float
    # Short-entry aggregates (mirror of the long buy aggregates above): the
    # whole-position basis for the cover-breakeven the UI draws for shorts.
    # Optional: absent on legacy rows / non-short positions.
    short_average_sell_price: Optional[float] = None
    short_total_sold_base: Optional[float] = None
    short_total_sold_quote: Optional[float] = None
    sell_price: Optional[float]
    total_quote_received: Optional[float]  # BTC or USD
    profit_quote: Optional[float]  # BTC or USD
    profit_percentage: Optional[float]
    entry_fees_quote: float = 0.0
    exit_fees_quote: float = 0.0
    btc_usd_price_at_open: Optional[float]
    btc_usd_price_at_close: Optional[float]
    profit_usd: Optional[float]
    trade_count: int = 0
    safety_orders_deployed: int = 0  # SO LEVELS filled (sums cascade levels, not trade rows)
    pending_orders_count: int = 0  # Count of unfilled limit orders
    first_buy_price: Optional[float] = None  # Price of first (base order) buy trade
    last_buy_price: Optional[float] = None  # Price of most recent buy trade
    last_error_message: Optional[str] = None  # Last error message
    last_error_timestamp: Optional[datetime] = None  # When error occurred
    notes: Optional[str] = None  # User notes
    exit_reason: Optional[str] = None
    exit_source: Optional[str] = None
    exit_trigger_reason: Optional[str] = None
    exit_process_role: Optional[str] = None
    exit_hostname: Optional[str] = None
    exit_order_id: Optional[str] = None
    closing_via_limit: bool = False  # Whether position is closing via limit order
    # Minimum-mode exit conditions currently met, waiting only on the profit floor
    # (drives the UI take-profit glow; null/False otherwise).
    tp_condition_armed: Optional[bool] = None
    # Price at which the take-profit gate's net-of-fees floor is cleared (long only; null = not computable).
    tp_min_profit_price: Optional[float] = None
    # ATR(14) on the deal's own candle timeframe, in quote price units (null = not computable).
    atr_14: Optional[float] = None
    limit_close_order_id: Optional[str] = None  # Coinbase order ID for limit close
    limit_order_details: Optional["LimitOrderDetails"] = None  # Details of limit close order
    execution_override: Optional[str] = None  # Per-deal execution mode (None = bot default)
    safety_order_plan: Optional[Dict[str, Any]] = None  # ATR SO targets locked at base-order fill
    live_orders: List["PendingOrderSummary"] = []  # Live limit orders (entry/safety/exit) w/ partial fills
    is_blacklisted: bool = False  # Whether the coin is in the blacklist
    blacklist_reason: Optional[str] = None  # Reason the coin is blacklisted (if applicable)
    # Coin category from blacklist (APPROVED/BORDERLINE/QUESTIONABLE/MEME/BLACKLISTED)
    coin_category: Optional[str] = None
    computed_max_budget: Optional[float] = None  # Pre-computed resize budget for UI

    model_config = ConfigDict(from_attributes=True)


class LimitOrderFill(BaseModel):
    price: float
    base_amount: float
    quote_amount: float
    timestamp: datetime


class LimitOrderDetails(BaseModel):
    limit_price: float
    remaining_amount: float
    filled_amount: float
    fill_percentage: float
    fills: List[LimitOrderFill]
    status: str  # "pending", "partially_filled", "filled", "canceled"


class PendingOrderSummary(BaseModel):
    """UI-facing summary of a live limit order on a deal — how Coinbase shows a
    partial fill: which order, which side it rests on, and how much has filled."""
    order_kind: str          # "Entry", "Safety #N", or "Exit"
    side: str                # "BUY" / "SELL"
    resting_side: str        # "bid" (BUY) / "ask" (SELL)
    status: str              # "pending" / "partially_filled"
    is_post_only: bool
    limit_price: float
    filled_base: float
    remaining_base: float
    fill_pct: float          # 0..100

    @classmethod
    def from_pending(cls, po) -> "PendingOrderSummary":
        """Single source of truth for the label/side/fill mapping."""
        tt = (po.trade_type or "").lower()
        if tt in ("limit_close", "sell"):
            order_kind = "Exit"
        elif tt == "initial":
            order_kind = "Entry"
        elif tt.startswith("safety_order_"):
            order_kind = f"Safety #{tt.split('_')[-1]}"
        elif tt in ("dca", "safety"):
            order_kind = "Safety"
        else:
            order_kind = (po.trade_type or "order").replace("_", " ").title()

        side = (po.side or "").upper()
        filled = float(po.filled_base_amount or 0.0)
        remaining = po.remaining_base_amount
        if remaining is None:
            remaining = float(po.base_amount or 0.0) - filled
        remaining = max(float(remaining), 0.0)
        total = filled + remaining
        fill_pct = (filled / total * 100) if total > 0 else 0.0
        return cls(
            order_kind=order_kind,
            side=side,
            resting_side="bid" if side == "BUY" else "ask",
            status=po.status or "pending",
            is_post_only=bool(getattr(po, "is_post_only", False)),
            limit_price=float(po.limit_price or 0.0),
            filled_base=filled,
            remaining_base=remaining,
            fill_pct=round(fill_pct, 2),
        )


class TradeResponse(BaseModel):
    id: int
    position_id: int
    timestamp: datetime
    side: str
    quote_amount: float  # BTC or USD
    base_amount: float  # ETH, ADA, etc.
    price: float
    trade_type: str  # "initial", "dca", "safety_order_1", etc.
    order_id: Optional[str]
    dca_levels: int = 1  # how many SO levels this trade covers (>1 for a cascade)
    trigger_reason: Optional[str] = None  # why this order fired (None for pre-v3.15.1 trades)

    model_config = ConfigDict(from_attributes=True)

    @computed_field
    @property
    def trade_type_display(self) -> str:
        """Convert trade_type to user-friendly display name"""
        if self.side.upper() == "SELL":
            if self.trade_type == "dust":
                return "Dust Close"
            if "limit" in self.trade_type.lower():
                return "Take Profit (Limit)"
            return "Take Profit"

        # Buy side
        if self.trade_type == "initial":
            return "Base Order"
        elif self.trade_type == "dca":
            return "Safety Order"  # Generic DCA
        elif self.trade_type.startswith("safety_order_"):
            # Extract number: "safety_order_1" -> "Safety Order 1"
            num = self.trade_type.split("_")[-1]
            return f"Safety Order {num}"
        else:
            return self.trade_type.replace("_", " ").title()


class AIBotLogResponse(BaseModel):
    id: int
    bot_id: int
    position_id: Optional[int]
    timestamp: datetime
    thinking: str
    decision: str
    confidence: Optional[float]
    current_price: Optional[float]
    position_status: Optional[str]
    product_id: Optional[str]
    context: Optional[Dict[str, Any]]

    model_config = ConfigDict(from_attributes=True)


class AIOpinionLogResponse(BaseModel):
    """Shape of a single ai_opinion_log row — the per-call audit record written
    by AISpotOpinionEvaluator. `tool_calls` is a list of
    {name, input, output_summary, turn} entries (empty / null when the call
    took the single-shot path)."""

    id: int
    position_id: Optional[int]
    bot_id: Optional[int]
    product_id: str
    is_sell_check: bool
    signal: str
    confidence: int
    reasoning: Optional[str]
    ai_model: Optional[str]
    tool_calls: Optional[List[Dict[str, Any]]]
    created_at: datetime
    outcome: Optional[str]
    realized_pnl_pct: Optional[float]
    closed_at: Optional[datetime]

    model_config = ConfigDict(from_attributes=True)


class UpdatePositionSettingsRequest(BaseModel):
    """
    Request model for updating position settings (deal editing).

    Only certain fields are safe to modify on an open position:
    - take_profit_percentage: Target profit % from average buy price
    - max_safety_orders: Maximum number of safety orders allowed
    - trailing_take_profit: Enable/disable trailing take profit
    - trailing_tp_deviation: Trailing TP deviation percentage
    - stop_loss_enabled: Enable/disable stop loss
    - stop_loss_percentage: Stop loss percentage
    """
    take_profit_percentage: Optional[float] = None
    max_safety_orders: Optional[int] = None
    trailing_take_profit: Optional[bool] = None
    trailing_tp_deviation: Optional[float] = None
    stop_loss_enabled: Optional[bool] = None
    stop_loss_percentage: Optional[float] = None
    # Edit Deal: append N grace orders (grace_safety_orders += N). Never resizes the budget.
    add_grace_orders: Optional[int] = Field(default=None, ge=1)
    # Edit Deal: set the absolute grace total (grace_safety_orders = N). Allows
    # reducing test/extra grace back to zero. Mutually exclusive with add_grace_orders.
    # Never resizes the budget. Already-filled grace levels stay filled (history).
    grace_safety_orders: Optional[int] = Field(default=None, ge=0)
