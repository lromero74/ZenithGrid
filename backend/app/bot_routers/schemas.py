"""
Bot Router Pydantic Schemas

Shared request/response models for all bot router modules.
"""

from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field


class BotCreate(BaseModel):
    name: str
    description: Optional[str] = None
    account_id: Optional[int] = None  # Link bot to an account
    market_type: str = "spot"  # "spot" or "perps"
    strategy_type: str
    strategy_config: dict
    product_id: str = "ETH-BTC"  # Legacy - kept for backward compatibility
    product_ids: Optional[List[str]] = None  # Multi-pair support
    split_budget_across_pairs: bool = False  # Budget splitting toggle
    reserved_btc_balance: float = Field(0.0, ge=0)  # BTC allocated to this bot (legacy)
    reserved_usd_balance: float = Field(0.0, ge=0)  # USD allocated to this bot (legacy)
    # NO upper bound: >100% is intentional over-allocation (multiple bots can each
    # exceed 100% of the portfolio; the UI shows an "Intentional Over-Allocation"
    # warning). Only negatives are rejected.
    budget_percentage: float = Field(0.0, ge=0)  # % of aggregate portfolio value
    webhook_enabled: bool = False  # Enable TradingView webhook for this bot


class BotUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    account_id: Optional[int] = None
    market_type: Optional[str] = None  # "spot" or "perps"
    strategy_config: Optional[dict] = None
    product_id: Optional[str] = None
    product_ids: Optional[List[str]] = None
    split_budget_across_pairs: Optional[bool] = None
    reserved_btc_balance: Optional[float] = Field(None, ge=0)
    reserved_usd_balance: Optional[float] = Field(None, ge=0)
    # No upper bound — over-allocation (>100%) is intentional; see BotCreate.
    budget_percentage: Optional[float] = Field(None, ge=0)
    bot_rebalancer_enabled: Optional[bool] = None
    # Rebalancer target tracks per-bot allocation, which can exceed 100% when bots
    # over-allocate, so it is not capped at 100 either.
    bot_rebalancer_target_pct: Optional[float] = Field(None, ge=0)


class BotResponse(BaseModel):
    id: int
    name: str
    description: Optional[str]
    strategy_type: str
    strategy_config: dict
    market_type: str = "spot"  # "spot" or "perps"
    product_id: Optional[str] = None  # Optional for multi-pair strategies like bull_flag
    product_ids: Optional[List[str]] = None
    split_budget_across_pairs: bool = False
    reserved_btc_balance: float = 0.0
    reserved_usd_balance: float = 0.0
    budget_percentage: float = 0.0
    is_active: bool
    created_at: datetime
    updated_at: datetime
    last_signal_check: Optional[datetime]
    open_positions_count: int = 0
    total_positions_count: int = 0
    closed_positions_count: int = 0
    closed_today_count: int = 0
    trades_per_day: float = 0.0
    total_pnl_usd: float = 0.0
    total_pnl_btc: float = 0.0
    total_pnl_percentage: float = 0.0
    avg_daily_pnl_usd: float = 0.0
    avg_daily_pnl_btc: float = 0.0
    insufficient_funds: bool = False
    budget_utilization_percentage: float = 0.0
    # False when exchange aggregate could not be loaded for this bot's account
    # (do not treat 0% util as "empty" in that case).
    budget_data_available: bool = True
    win_rate: float = 0.0  # Percentage of profitable closed positions
    avg_daily_pnl_usd_active: float = 0.0  # PnL per active running day
    avg_daily_pnl_btc_active: float = 0.0
    aggregate_running_days: float = 0.0  # Total days bot has been in running state
    calendar_days: float = 0.0  # Calendar days since bot creation
    quote_currency: str = "BTC"  # Quote currency for this bot's pairs (BTC or USD)
    account_id: Optional[int] = None  # For multi-account support
    exchange_type: Optional[str] = None  # 'cex' or 'dex'
    rebalancer_gated: bool = False  # True when bot was gated on last cycle due to overweight quote
    bot_rebalancer_enabled: bool = False  # Participating in the bot budget rebalancer
    bot_rebalancer_target_pct: float = 0.0  # Target allocation % set by rebalancer slider
    rebalancer_bot_overweight: bool = False  # True when deployed > target + tolerance
    soft_ceiling_effective_max: Optional[int] = None  # Last computed SC deal cap (None = SC disabled or not yet run)
    # Deal exchange (bot list): net borrowed slots (+ borrowed / − lent) and
    # the resulting counting allowance (configured + net, floored at 0).
    # None = not a deal-exchange participant (or not computable) — the UI
    # then shows the configured max alone, exactly as before.
    deal_exchange_net_slots: Optional[int] = None
    effective_max_deals: Optional[int] = None
    soft_ceiling_dynamic_max: Optional[int] = None  # UNCLAMPED trailing-peak cap (None = off/learning)
    webhook_token: Optional[str] = None  # TradingView webhook token (only on fresh issuance, else None)
    webhook_configured: bool = False  # True when a token exists (safe to expose; the secret itself is not)
    check_interval_seconds: Optional[int] = None  # Seconds between signal checks
    link_group_id: Optional[str] = None  # Shared manual-sync group across accounts
    linked_account_ids: List[int] = []  # Distinct account IDs sharing this bot's link group
    in_sync: Optional[bool] = None  # None = unknown/ungrouped; else matches every linked sibling

    model_config = ConfigDict(from_attributes=True)


class BotStats(BaseModel):
    total_positions: int
    open_positions: int
    closed_positions: int
    max_concurrent_deals: int  # Max deals allowed simultaneously
    total_profit_btc: float  # Legacy field name
    total_profit_quote: float  # Profit in quote currency (BTC for BTC pairs, USD for USD pairs)
    quote_currency: str = "BTC"  # Quote currency for this bot's pairs
    win_rate: float
    # None = budget unknown (calculation failed); never a fabricated healthy value.
    insufficient_funds: Optional[bool] = None
    budget_utilization_percentage: Optional[float] = None  # % of allocated budget in open positions
    budget_data_available: bool = True  # False when the budget calculation failed


class AIBotLogCreate(BaseModel):
    thinking: str
    decision: str
    confidence: Optional[float] = None
    current_price: Optional[float] = None
    position_status: Optional[str] = None
    context: Optional[dict] = None


class AIBotLogResponse(BaseModel):
    id: int
    bot_id: int
    timestamp: datetime
    thinking: str
    decision: str
    confidence: Optional[float]
    current_price: Optional[float]
    position_status: Optional[str]
    product_id: Optional[str]
    context: Optional[dict]

    model_config = ConfigDict(from_attributes=True)


class ScannerLogCreate(BaseModel):
    product_id: str
    scan_type: str  # "volume_check", "pattern_check", "entry_signal", "exit_signal"
    decision: str  # "passed", "rejected", "triggered", "hold"
    reason: str
    current_price: Optional[float] = None
    volume_ratio: Optional[float] = None
    pattern_data: Optional[dict] = None


class ScannerLogResponse(BaseModel):
    id: int
    bot_id: int
    timestamp: datetime
    product_id: str
    scan_type: str
    decision: str
    reason: str
    current_price: Optional[float]
    volume_ratio: Optional[float]
    pattern_data: Optional[dict]

    model_config = ConfigDict(from_attributes=True)


class IndicatorLogResponse(BaseModel):
    """Response schema for indicator condition evaluation logs."""
    id: int
    bot_id: int
    timestamp: datetime
    product_id: str
    phase: str  # "base_order", "safety_order", "take_profit"
    evaluation_engine: Optional[str] = None
    candle_start: Optional[datetime] = None
    candle_close: Optional[datetime] = None
    evaluation_latency_ms: Optional[float] = None
    conditions_met: bool
    conditions_detail: List[dict]
    indicators_snapshot: Optional[dict]
    current_price: Optional[float]

    model_config = ConfigDict(from_attributes=True)


class ValidateBotConfigRequest(BaseModel):
    product_ids: List[str]
    strategy_config: dict
    quote_balance: Optional[float] = None  # Will use actual balance if not provided


class SoConditionPreviewRequest(BaseModel):
    """Drop-in preview builder input: the frontend posts its draft
    strategy_config (+ pairs) and renders the response verbatim."""

    strategy_config: dict
    product_ids: List[str] = []


class ValidationWarning(BaseModel):
    product_id: str
    issue: str
    suggested_minimum_pct: float
    current_pct: float


class ValidateBotConfigResponse(BaseModel):
    is_valid: bool
    warnings: List[ValidationWarning]
    message: str
    # Backend-resolved per-order preview (SoConditionPreviewResponse shape:
    # {orders: [{order_number, source, summary, inherited, fills}]}); the UI
    # only renders it. Always populated — every validate-config response.
    so_condition_preview: Optional[dict] = None


# ---------------------------------------------------------------------------
# Bot Budget Rebalancer schemas
# ---------------------------------------------------------------------------

class BotRebalancerGroupResponse(BaseModel):
    account_id: int
    base_currency: str
    max_total_pct: float
    overweight_tolerance_pct: float
    enabled: bool

    model_config = ConfigDict(from_attributes=True)


class BotRebalancerBotSlot(BaseModel):
    """Per-bot allocation in the rebalancer save request."""
    bot_id: int
    enabled: bool       # participates in rebalancer?
    target_pct: float   # slider value (0..max_total_pct)


class BotRebalancerSaveRequest(BaseModel):
    account_id: int
    base_currency: str
    max_total_pct: float                    # group-level max (1..300)
    overweight_tolerance_pct: float = 5.0   # % above target before gating kicks in
    # Adaptive mode toggle. None = leave unchanged (older clients omit it).
    adaptive_enabled: Optional[bool] = None
    # Deal-exchange opt-in toggle. None = leave unchanged (older clients omit it).
    deal_exchange_enabled: Optional[bool] = None
    # Adaptive intensity (light/medium/heavy). None = leave unchanged.
    adaptive_intensity: Optional[str] = None
    # Dynamic max floor (1..300, must be <= max_total_pct). None = leave unchanged.
    max_floor_pct: Optional[float] = None
    # Dynamic max master switch / suggest-only preview. None = leave unchanged.
    dynamic_max_enabled: Optional[bool] = None
    dynamic_max_suggest_only: Optional[bool] = None
    bots: List[BotRebalancerBotSlot]
