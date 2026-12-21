"""Trading activity models: positions, trades, signals, orders, auxiliary records.

Split from app.models.trading (file-size cap): account/bot identity models
stay in trading.py; everything recording what happened (positions, trades,
signals, orders, opinions, automation, candle history) lives here. Table
names, schemas, relationships, and delete rules are unchanged.
"""

from app.utils.timeutil import utcnow

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship

from app.database import Base


class Position(Base):
    __tablename__ = "positions"
    __table_args__ = (
        # Realized-PnL aggregation scans an account's closed positions ordered by
        # close time (see portfolio_service._query_closed_pnl). Compound index
        # turns that from an account-index + heap filter into a range scan.
        Index("ix_positions_account_status_closed", "account_id", "status", "closed_at"),
        {'schema': 'trading'},
    )

    id = Column(Integer, primary_key=True, index=True)
    # Link to bot (nullable for backwards compatibility)
    # RESTRICT: a bot with positions can't be deleted out from under its financial history.
    bot_id = Column(Integer, ForeignKey("trading.bots.id", ondelete="RESTRICT"), nullable=True, index=True)
    # Link to account (for filtering)
    # RESTRICT: same — an account's positions are financial records, not disposable.
    account_id = Column(Integer, ForeignKey("trading.accounts.id", ondelete="RESTRICT"), nullable=True, index=True)
    # Owner (for user-specific deal numbers)
    user_id = Column(Integer, ForeignKey("auth.users.id"), nullable=True, index=True)
    # Sequential attempt number (ALL positions: success + failed)
    user_attempt_number = Column(Integer, nullable=True, index=True)
    # User-specific deal number (SUCCESSFUL deals only)
    user_deal_number = Column(Integer, nullable=True, index=True)
    product_id = Column(String, default="ETH-BTC")  # Trading pair (e.g., "ETH-BTC", "SOL-USD")
    status = Column(String, default="open")  # open, closed
    opened_at = Column(DateTime, default=utcnow)
    closed_at = Column(DateTime, nullable=True)

    # Bidirectional DCA Grid Bot - Direction Tracking
    # Indicates whether position is long (buying) or short (selling)
    direction = Column(String, default="long")  # "long" or "short"

    # Exchange configuration (frozen at position creation)
    exchange_type = Column(String, default="cex", nullable=False)  # "cex" or "dex"
    chain_id = Column(Integer, nullable=True)  # Blockchain chain ID (for DEX positions)
    dex_router = Column(String, nullable=True)  # DEX router address (for DEX positions)
    wallet_address = Column(String, nullable=True)  # Wallet address used (for DEX positions)

    # Strategy config snapshot (frozen at position creation)
    strategy_config_snapshot = Column(JSON, nullable=True)  # Bot's strategy_config at time of position creation

    # ATR safety-order ladder, hard-locked at base-order fill. Never updated
    # while the deal is open. See safety_order_spacing.lock_safety_order_plan.
    safety_order_plan = Column(JSON, nullable=True)

    # Per-deal execution override. NULL = use the frozen snapshot's execution
    # types. "market" or "post_only_limit" overrides ALL legs of this one deal
    # (entry/safety/exit) — set via the per-deal toggle. See execution_mode.py.
    execution_override = Column(String(32), nullable=True, default=None)

    # Initial balance tracking (quote currency = BTC for BTC pairs, USD for USD pairs)
    initial_quote_balance = Column(Float)
    max_quote_allowed = Column(Float)  # 25% of initial balance (configurable)

    # Position totals (LONG positions)
    total_quote_spent = Column(Float, default=0.0)  # Amount of quote currency spent (BTC or USD)
    total_base_acquired = Column(Float, default=0.0)  # Amount of base currency acquired (ETH, ADA, etc.)
    average_buy_price = Column(Float, default=0.0)  # Average price paid (quote/base)

    # Bidirectional DCA Grid Bot - Short Position Tracking
    # For short positions: we SELL base currency (e.g., BTC) to get quote currency (e.g., USD)
    # Then we buy back later at lower price to profit
    entry_price = Column(Float, nullable=True)  # Initial entry price (used for both long and short)
    short_entry_price = Column(Float, nullable=True)  # Price at first short (for short positions)
    short_average_sell_price = Column(Float, nullable=True)  # Average price of all short sells
    short_total_sold_quote = Column(Float, nullable=True)  # Total USD received from selling BTC
    short_total_sold_base = Column(Float, nullable=True)  # Total BTC sold

    # Closing metrics
    sell_price = Column(Float, nullable=True)
    total_quote_received = Column(Float, nullable=True)  # Amount of quote currency received from selling
    profit_quote = Column(Float, nullable=True)  # Profit in quote currency
    profit_percentage = Column(Float, nullable=True)
    entry_fees_quote = Column(Float, default=0.0, server_default="0", nullable=False)
    exit_fees_quote = Column(Float, default=0.0, server_default="0", nullable=False)

    # USD tracking
    btc_usd_price_at_open = Column(Float, nullable=True)  # BTC/USD price when position opened
    btc_usd_price_at_close = Column(Float, nullable=True)  # BTC/USD price when position closed
    profit_usd = Column(Float, nullable=True)  # Profit in USD

    # Trailing Take Profit tracking
    highest_price_since_tp = Column(Float, nullable=True)  # Highest price after hitting TP target
    trailing_tp_active = Column(Boolean, default=False)  # Whether we've entered trailing TP zone
    # Armed TP: set when a crossing signal fired but profit was below the floor.
    # On subsequent cycles the signal is re-evaluated as a stateful "below/above"
    # check so a near-miss crossing is not permanently lost.
    tp_condition_armed = Column(Boolean, nullable=True, default=False)

    # Trailing Stop Loss tracking
    highest_price_since_entry = Column(Float, nullable=True)  # Highest price since position opened (for trailing SL)

    # Error tracking (show errors in UI with tooltips)
    last_error_message = Column(String, nullable=True)  # Last error message (e.g., from failed DCA)
    last_error_timestamp = Column(DateTime, nullable=True)  # When the error occurred

    # Notes (user can add notes to positions)
    notes = Column(Text, nullable=True)  # User notes for this position

    # Limit close tracking
    closing_via_limit = Column(Boolean, default=False)  # Whether position is closing via limit order
    limit_close_order_id = Column(String, nullable=True)  # Coinbase order ID for limit close order

    # Bull Flag Strategy - Trailing Stop Loss tracking
    trailing_stop_loss_price = Column(Float, nullable=True)  # Current trailing stop loss price
    trailing_stop_loss_active = Column(Boolean, default=False)  # Whether TSL is active (disabled when TTP activates)

    # Bull Flag Strategy - Entry-time targets (set at position open)
    entry_stop_loss = Column(Float, nullable=True)  # Initial stop loss (pullback low)
    entry_take_profit_target = Column(Float, nullable=True)  # TTP activation target (2x risk)

    # Bull Flag Strategy - Pattern data (JSON)
    pattern_data = Column(Text, nullable=True)  # JSON: pole_high, pole_low, pullback_low, etc.

    # Exit reason tracking
    exit_reason = Column(String, nullable=True)  # "trailing_stop_loss", "trailing_take_profit", "manual", etc.
    exit_source = Column(String, nullable=True)
    exit_trigger_reason = Column(Text, nullable=True)
    exit_process_role = Column(String, nullable=True)
    exit_hostname = Column(String, nullable=True)
    exit_order_id = Column(String, nullable=True)

    # Perpetual futures fields
    product_type = Column(String, default="spot")  # "spot" or "future"
    leverage = Column(Integer, nullable=True)  # Leverage used (1-10x)
    perps_margin_type = Column(String, nullable=True)  # "CROSS" or "ISOLATED"
    liquidation_price = Column(Float, nullable=True)
    funding_fees_total = Column(Float, default=0.0)  # Accumulated funding fees (USDC)
    tp_order_id = Column(String, nullable=True)  # Take profit bracket order ID
    sl_order_id = Column(String, nullable=True)  # Stop loss bracket order ID
    tp_price = Column(Float, nullable=True)  # Take profit trigger price
    sl_price = Column(Float, nullable=True)  # Stop loss trigger price
    unrealized_pnl = Column(Float, nullable=True)  # Latest unrealized PnL from exchange

    # Crossing detection - store previous indicators for crossing_above/crossing_below operators
    previous_indicators = Column(JSON, nullable=True)  # JSON: Previous check's indicator values

    # Relationships
    bot = relationship("Bot", back_populates="positions")
    trades = relationship("Trade", back_populates="position", cascade="all, delete-orphan")
    signals = relationship("Signal", back_populates="position", cascade="all, delete-orphan")
    pending_orders = relationship("PendingOrder", back_populates="position", cascade="all, delete-orphan")

    def get_quote_currency(self) -> str:
        """Get the quote currency from product_id (e.g., 'BTC' from 'ETH-BTC', 'USD' from 'ADA-USD')"""
        if self.product_id and "-" in self.product_id:
            return self.product_id.split("-")[1]
        return "BTC"  # Default fallback

    def get_base_currency(self) -> str:
        """Get the base currency from product_id (e.g., 'ETH' from 'ETH-BTC', 'ADA' from 'ADA-USD')"""
        if self.product_id and "-" in self.product_id:
            return self.product_id.split("-")[0]
        return "ETH"  # Default fallback

    def update_averages(self):
        """Recalculate average buy/sell price and totals from trades (direction-aware).

        Reads self.trades; has no callers — do not call from async paths (lazy-loads -> MissingGreenlet)."""
        if self.direction == "long":
            # LONG: Track buy trades
            buy_trades = [t for t in self.trades if t.side == "buy"]
            if buy_trades:
                total_quote = sum(t.quote_amount for t in buy_trades)
                total_base = sum(t.base_amount for t in buy_trades)
                self.total_quote_spent = total_quote
                self.total_base_acquired = total_base
                self.average_buy_price = total_quote / total_base if total_base > 0 else 0.0
        else:
            # SHORT: Track sell trades
            sell_trades = [t for t in self.trades if t.side == "sell"]
            if sell_trades:
                total_quote = sum(t.quote_amount for t in sell_trades)  # USD received
                total_base = sum(t.base_amount for t in sell_trades)  # BTC sold
                self.short_total_sold_quote = total_quote
                self.short_total_sold_base = total_base
                self.short_average_sell_price = total_quote / total_base if total_base > 0 else 0.0


class Trade(Base):
    __tablename__ = "trades"
    __table_args__ = (
        # Position detail filters by position_id and orders by timestamp
        Index("ix_trades_position_timestamp", "position_id", "timestamp"),
        # Stable replay lookup filters by order_id, then joins through position_id.
        Index("ix_trades_order_id_position_id", "order_id", "position_id"),
        {'schema': 'trading'},
    )

    id = Column(Integer, primary_key=True, index=True)
    # RESTRICT: trades are the ledger — deleting a position can't drop them silently.
    position_id = Column(Integer, ForeignKey("trading.positions.id", ondelete="RESTRICT"), index=True)
    timestamp = Column(DateTime, default=utcnow)

    side = Column(String)  # buy, sell
    quote_amount = Column(Float)  # Amount of quote currency (BTC or USD)
    base_amount = Column(Float)  # Amount of base currency (ETH, ADA, etc.)
    price = Column(Float)  # Price (base/quote, e.g., ETH/BTC or ADA/USD)

    # Trade context
    trade_type = Column(String)  # initial, dca, sell
    order_id = Column(String, nullable=True)  # Coinbase order ID
    # Number of safety-order levels this trade deployed. A cascade fills several
    # SO levels in one order, so this is >1 there; normal trades are 1. Used to
    # count completed safety orders accurately (see count_deployed_safety_orders).
    dca_levels = Column(Integer, default=1, server_default="1", nullable=False)
    fee_quote = Column(Float, default=0.0, server_default="0", nullable=False)

    # MACD values at time of trade
    macd_value = Column(Float, nullable=True)
    macd_signal = Column(Float, nullable=True)
    macd_histogram = Column(Float, nullable=True)

    # Human-readable reason this order fired, captured at execution time
    # (e.g. the entry signal, or "Safety order — price -4.2% from avg"). Surfaced
    # in the position Decision History. Nullable: pre-v3.15.1 trades have none and
    # the UI derives a reason from the ledger instead.
    trigger_reason = Column(Text, nullable=True)

    position = relationship("Position", back_populates="trades")


class Signal(Base):
    __tablename__ = "signals"
    __table_args__ = {'schema': 'trading'}

    id = Column(Integer, primary_key=True, index=True)
    # SET NULL: a signal is analysis history — keep the row, just unlink it if the
    # position it referenced is deleted.
    position_id = Column(Integer, ForeignKey("trading.positions.id", ondelete="SET NULL"), nullable=True)
    timestamp = Column(DateTime, default=utcnow)

    signal_type = Column(String)  # macd_cross_up, macd_cross_down
    macd_value = Column(Float)
    macd_signal = Column(Float)
    macd_histogram = Column(Float)
    price = Column(Float)

    action_taken = Column(String, nullable=True)  # buy, sell, hold, none
    reason = Column(Text, nullable=True)  # Why action was or wasn't taken

    position = relationship("Position", back_populates="signals")


class PendingOrder(Base):
    """
    Pending limit orders that haven't been filled yet.
    Used by DCA strategies to track safety order limit orders.
    """

    __tablename__ = "pending_orders"
    __table_args__ = (
        # Pending-order counts filter by position_id(s) + status='pending'
        Index("ix_pending_orders_position_status", "position_id", "status"),
        # Open-order lookups during bot stop/cleanup filter by bot_id.
        Index("ix_pending_orders_bot_id", "bot_id"),
        {'schema': 'trading'},
    )

    id = Column(Integer, primary_key=True, index=True)
    # RESTRICT on both: a pending order is an open financial commitment — never let a
    # parent delete cascade it away unnoticed.
    position_id = Column(Integer, ForeignKey("trading.positions.id", ondelete="RESTRICT"), nullable=False)
    bot_id = Column(Integer, ForeignKey("trading.bots.id", ondelete="RESTRICT"), nullable=False)

    # Order details
    order_id = Column(String, nullable=False, unique=True, index=True)  # Coinbase order ID
    product_id = Column(String, nullable=False)  # e.g., "ETH-BTC"
    side = Column(String, nullable=False)  # "BUY" or "SELL"
    order_type = Column(String, nullable=False)  # "LIMIT", "STOP_LOSS", etc.

    # Amounts
    limit_price = Column(Float, nullable=False)  # Target price for limit order
    quote_amount = Column(Float, nullable=False)  # Amount of quote currency (BTC/USD)
    base_amount = Column(Float, nullable=True)  # Amount of base currency (ETH, etc.) - may be null until filled

    # Order purpose
    trade_type = Column(String, nullable=False)  # "safety_order_1", "safety_order_2", etc.

    # Status tracking
    status = Column(
        String, nullable=False, default="pending"
    )  # "pending", "partially_filled", "filled", "canceled", "expired"
    created_at = Column(DateTime, default=utcnow, nullable=False)
    filled_at = Column(DateTime, nullable=True)
    canceled_at = Column(DateTime, nullable=True)

    # Filled details (populated when order fills)
    filled_price = Column(Float, nullable=True)  # Actual fill price (average if multiple fills)
    filled_quote_amount = Column(Float, nullable=True)  # Actual quote spent (cumulative)
    filled_base_amount = Column(Float, nullable=True)  # Actual base acquired (cumulative)

    # Partial fill tracking
    fills = Column(JSON, nullable=True)  # Array of fill records: [{price, base_amount, quote_amount, timestamp}, ...]
    remaining_base_amount = Column(Float, nullable=True)  # Unfilled base amount for partial fills

    # Post-only limit tracking. is_post_only marks orders placed in
    # post_only_limit mode (maker-guaranteed); the monitor reprices these at the
    # new touch instead of crossing to the bid/taker. reprice_count caps the
    # passive chase (post_only_max_reprices) before the order is left resting.
    is_post_only = Column(Boolean, nullable=False, default=False)
    reprice_count = Column(Integer, nullable=False, default=0)

    # Capital Reservation (for grid trading bots)
    # These fields track capital locked in pending orders (not yet filled)
    # Buy orders: reserved_amount_quote = size * limit_price (capital needed to fill)
    # Sell orders: reserved_amount_base = size (base currency needed)
    reserved_amount_quote = Column(Float, nullable=False, default=0.0)
    reserved_amount_base = Column(Float, nullable=False, default=0.0)

    # Time-in-force settings (for honoring GTC/GTD on manual orders)
    time_in_force = Column(String, nullable=False, default="gtc")  # "gtc" or "gtd"
    end_time = Column(DateTime, nullable=True)  # For GTD orders - when order expires
    is_manual = Column(Boolean, nullable=False, default=False)  # True for manual limit close, False for automated

    # Relationships
    position = relationship("Position", back_populates="pending_orders")
    bot = relationship("Bot", back_populates="pending_orders")


class OrderHistory(Base):
    """
    Tracks all order attempts (successful and failed) for audit trail and debugging.
    Complete order history for audit trail.
    """

    __tablename__ = "order_history"
    __table_args__ = (
        # GET /api/order-history joins on bot_id then sorts by timestamp DESC.
        Index("ix_order_history_bot_id_timestamp", "bot_id", "timestamp"),
        {'schema': 'trading'},
    )

    id = Column(Integer, primary_key=True, index=True)
    timestamp = Column(DateTime, default=utcnow, nullable=False, index=True)

    # Bot and position references — both SET NULL: an audit row outlives the bot and
    # position it referenced, just unlinked (order history is a permanent audit ledger).
    bot_id = Column(Integer, ForeignKey("trading.bots.id", ondelete="SET NULL"), nullable=True)
    position_id = Column(
        Integer, ForeignKey("trading.positions.id", ondelete="SET NULL"), nullable=True
    )  # NULL for failed base orders

    # Order details
    product_id = Column(String, nullable=False)  # e.g., "ETH-BTC"
    side = Column(String, nullable=False)  # "BUY" or "SELL"
    order_type = Column(String, nullable=False)  # "MARKET", "LIMIT", etc.
    trade_type = Column(String, nullable=False)  # "initial", "dca", "safety_order_1", etc.

    # Amounts
    quote_amount = Column(Float, nullable=False)  # Amount attempted
    base_amount = Column(Float, nullable=True)  # Amount acquired (NULL for failed orders)
    price = Column(Float, nullable=True)  # Price at time of order

    # Status and result
    status = Column(String, nullable=False, index=True)  # "success", "failed", "canceled"
    order_id = Column(String, nullable=True)  # Coinbase order ID (NULL for failed orders)
    error_message = Column(Text, nullable=True)  # Error details if failed

    # Relationships
    bot = relationship("Bot")
    position = relationship("Position")


class AIOpinionLog(Base):
    """
    Per-call audit log of AI indicator decisions.

    Written after every successful `AISpotOpinionEvaluator.evaluate()` call.
    `outcome` + `realized_pnl_pct` are nullable and backfilled by a subscriber
    to POSITION_CLOSED — so rows tied to a position gain empirical outcome once
    the trade resolves. Rows without a position_id (pure buy-checks that did
    not enter) stay open-ended.

    Used by the `get_prior_ai_signals` tool to give the model feedback on its
    own past calls on a pair.
    """

    __tablename__ = "ai_opinion_log"
    __table_args__ = (
        # Per-account win-rate / speculative-calibration scoping.
        Index("ix_ai_opinion_log_account_id", "account_id"),
        # get_prior_ai_signals range scan: WHERE user_id=? AND product_id=? ORDER BY created_at.
        Index("idx_ai_opinion_log_user_product_created", "user_id", "product_id", "created_at"),
        {'schema': 'trading'},
    )

    id = Column(Integer, primary_key=True, index=True)
    # CASCADE: an opinion row is owned by its user — deleting the user removes their
    # opinion logs. Matches migration 080 (fresh-install parity). The account/bot/
    # position links below are SET NULL (analysis history outlives those).
    user_id = Column(Integer, ForeignKey("auth.users.id", ondelete="CASCADE"), nullable=False, index=True)
    # SET NULL on all three: an AI-opinion row is analysis history. When the
    # account/bot/position it referenced is deleted, keep the row (for win-rate
    # backtesting) but unlink it rather than cascading it away.
    account_id = Column(Integer, ForeignKey("trading.accounts.id", ondelete="SET NULL"), nullable=True)
    bot_id = Column(Integer, ForeignKey("trading.bots.id", ondelete="SET NULL"), nullable=True)
    position_id = Column(
        Integer, ForeignKey("trading.positions.id", ondelete="SET NULL"), nullable=True, index=True
    )

    product_id = Column(String, nullable=False, index=True)
    is_sell_check = Column(Boolean, nullable=False, default=False)

    signal = Column(String, nullable=False)   # "buy" | "sell" | "hold"
    confidence = Column(Integer, nullable=False, default=0)
    reasoning = Column(Text, nullable=True)
    ai_model = Column(String, nullable=True)  # "claude" | "gpt" | "gemini"
    model_used = Column(String, nullable=True)  # specific SDK model id (e.g. "claude-sonnet-4-20250514")
    input_tokens = Column(Integer, nullable=True, default=0)
    output_tokens = Column(Integer, nullable=True, default=0)
    cost_usd = Column(Float, nullable=True, default=0.0)
    tool_calls = Column(JSON, nullable=True)  # list[{name,input,output_summary,turn}]

    created_at = Column(DateTime, default=utcnow, nullable=False, index=True)

    # Backfilled on POSITION_CLOSED — null until the position actually closes.
    outcome = Column(String, nullable=True)   # "win" | "loss" | "breakeven"
    realized_pnl_pct = Column(Float, nullable=True)
    closed_at = Column(DateTime, nullable=True)

    # Speculative preset fields — null on non-speculative evaluations. Persisted
    # so speculative_calibration_monitor can compare per-component win rates
    # across closed positions and propose weight adjustments.
    doubling_probability_score = Column(Integer, nullable=True)
    speculative_score = Column(Integer, nullable=True)
    # List of [name, fired, contribution] triples from speculative_signals.components_for_log.
    speculative_components = Column(JSON, nullable=True)


class BlacklistedCoin(Base):
    """
    Blacklisted coins that bots should not open new positions for.
    Existing positions in blacklisted coins continue to work normally.
    """

    __tablename__ = "blacklisted_coins"
    __table_args__ = {'schema': 'trading'}

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("auth.users.id"), nullable=True, index=True)  # Owner (nullable for migration)
    symbol = Column(String, index=True)  # e.g., "ICP", "EOS", "DOGE" - unique per user, not globally
    reason = Column(Text, nullable=True)  # Why the coin is blacklisted
    # Exchange scope for machine category rows (delist risk / delisted):
    # NULL = applies to every exchange (human bans, legacy rows).
    # A stored string (e.g. "coinbase", "binance") scopes the row to that
    # exchange's view only — delisted on Coinbase is still tradeable on Binance.
    exchange = Column(String(20), nullable=True, default=None)
    created_at = Column(DateTime, default=utcnow)

    # Relationships
    user = relationship("User", back_populates="blacklisted_coins")


class ProposalStatus:
    """Stable state-machine values for SpeculativeWeightsProposal.status.

    Kept as a plain class of string constants (not an Enum) so SQLAlchemy's
    VARCHAR column and JSON-API responses serialize without adapter code.
    Call sites must import from here rather than hardcode — a typo like
    'appled' would otherwise slip through undetected.
    """
    PENDING = "pending"
    APPLIED = "applied"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"
    REVERTED = "reverted"

    ALL = (PENDING, APPLIED, REJECTED, SUPERSEDED, REVERTED)


class SpeculativeWeightsProposal(Base):
    """
    Audit + state-machine row for every speculative-preset weight change.

    One row per proposal. Status progresses:
        pending → applied    (user clicked the apply link in the email)
                ↘ rejected   (Phase 2+: user explicitly declined)
                ↘ superseded (newer pending arrived before decision)
                ↘ reverted   (Phase 2+: auto-revert on underperformance)

    The latest row with `status='applied'` for a given `user_id` defines
    the currently-effective scorer weights for that user. When no applied
    row exists, the scorer falls back to DEFAULT_WEIGHTS in
    app.indicators.speculative_signals.

    See PRPs/speculative-weights-auto-calibration.md.
    """

    __tablename__ = "speculative_weights_proposals"
    __table_args__ = (
        # "Latest applied proposal per account" drives every speculative scoring run.
        Index("ix_spec_prop_account_id", "account_id"),
        {'schema': 'trading'},
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("auth.users.id"), nullable=False, index=True)
    account_id = Column(Integer, ForeignKey("trading.accounts.id"), nullable=True)
    status = Column(String(20), nullable=False, default="pending")
    algorithm = Column(String(40), nullable=False)
    sample_size = Column(Integer, nullable=False)
    overall_win_rate_pct = Column(Float, nullable=False)
    # Snapshot of weights at the moment the proposal was computed —
    # NOT DEFAULT_WEIGHTS in general; reflects any prior applied proposal.
    baseline_weights = Column(JSON, nullable=False)
    proposed_weights = Column(JSON, nullable=False)
    divergence_pp = Column(Float, nullable=True)
    reason = Column(Text, nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    decided_at = Column(DateTime, nullable=True)
    decided_by = Column(Integer, ForeignKey("auth.users.id"), nullable=True)
    # Phase 2 reserved — left null by Phase 1 code paths.
    reverted_by_proposal_id = Column(
        Integer,
        ForeignKey("trading.speculative_weights_proposals.id"),
        nullable=True,
    )


class AutomationRule(Base):
    """User-configurable if-then automation rule.

    Trigger types: price_threshold, profitability_threshold, volatility_threshold,
    holding_threshold, period_check.

    Action types: cancel_open_orders, sell_all_positions, stop_trading,
    stop_strategies, send_notification, start_bot.

    Rules are scoped to an account (HARD RULE from AGENTS.md).
    """
    __tablename__ = "automation_rules"
    __table_args__ = {'schema': 'trading'}

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("auth.users.id"), nullable=False, index=True)
    account_id = Column(Integer, ForeignKey("trading.accounts.id"), nullable=False, index=True)

    name = Column(String, nullable=False)
    description = Column(Text, nullable=True)

    # Trigger configuration
    trigger_type = Column(String, nullable=False)  # e.g. "price_threshold"
    trigger_config = Column(JSON, nullable=False)
    # e.g. {"symbol": "BTC-USD", "target_price": 100000, "direction": "above"}

    # Action configuration
    action_type = Column(String, nullable=False)  # e.g. "sell_all_positions"
    action_config = Column(JSON, nullable=True)  # e.g. {"bot_id": 3}

    # Status
    enabled = Column(Boolean, default=True)
    last_fired_at = Column(DateTime, nullable=True)
    fire_count = Column(Integer, default=0)

    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    # Relationships
    user = relationship("User")
    account = relationship("Account")


class AITeamRun(Base):
    """Audit record for one full AI-team orchestrator run.

    Every column that filters or joins on account_id is indexed.
    All reads and writes are scoped to account_id (enforced in agent_memory.py).
    """
    __tablename__ = "ai_team_runs"
    __table_args__ = {'schema': 'trading'}

    id = Column(Integer, primary_key=True, index=True)

    # Ownership — account_id is mandatory and indexed for fast per-account queries
    account_id = Column(
        Integer, ForeignKey("trading.accounts.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    # Optional: link to the bot that triggered this run
    bot_id = Column(
        Integer, ForeignKey("trading.bots.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )

    product_id = Column(String, nullable=False, index=True)

    # Per-agent outputs stored as JSON for the full audit trail
    signal_output = Column(JSON, nullable=True)
    bull_output = Column(JSON, nullable=True)
    bear_output = Column(JSON, nullable=True)
    verdict_output = Column(JSON, nullable=True)
    plan_output = Column(JSON, nullable=True)

    # Denormalised final decision for fast queries / dashboards
    final_action = Column(String, nullable=False, default="hold")

    created_at = Column(DateTime, default=utcnow, index=True)

    # Relationships
    account = relationship("Account")
    bot = relationship("Bot", foreign_keys=[bot_id])


class StreamCandleHistory(Base):
    """Durable per-series window of closed streaming candles for restart resume.

    Keyed on (exchange, product_id, timeframe, start) since migration 108: one
    venue's closes must never collide with another's. Each series keeps its
    effective lookback plus the forming/live-edge candle; trim-on-write bounds
    the table. The only index is the primary key (C-058).
    """

    __tablename__ = "stream_candle_history"
    __table_args__ = ({"schema": "trading"},)

    exchange = Column(String, primary_key=True, nullable=False, default="coinbase", server_default="coinbase")
    product_id = Column(String, primary_key=True)
    timeframe = Column(String, primary_key=True)
    start = Column(BigInteger, primary_key=True)
    open = Column(Numeric, nullable=False)
    high = Column(Numeric, nullable=False)
    low = Column(Numeric, nullable=False)
    close = Column(Numeric, nullable=False)
    volume = Column(Numeric, nullable=False)
    trade_count = Column(Integer, nullable=False, default=0)
    is_synthetic = Column(Boolean, nullable=False, default=False)
    synthetic_count = Column(Integer, nullable=False, default=0)
    synthetic_total = Column(Integer, nullable=False, default=0)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)


class DealExchangeEvent(Base):
    """One append-only deal-exchange ledger event (migration 121).

    Deal-exchange rebalancing (docs/planning/deal-exchange-rebalancing/,
    SYNTHESIS §8): one row per borrow EVENT, with lender legs in
    deal_exchange_legs. kind is "borrow" or "giveback_reversal"; a
    reversal row points at the borrow it reverses via reverses_event_id.
    Dust moves inside legs (dust_spent / dust_created), never as its own
    event kind. Derived state is computed from these rows at read time
    by app.services.rebalance.deal_exchange.derive_state — there is no
    derived-state table and nothing derived is written to bots or config.

    Delete policies: account CASCADE (per-account history goes with the
    account, like the rebalancer group); group and borrower bot RESTRICT
    (group delete / bot delete are blocked while ledger rows exist —
    lifecycle settlement is explicit, synthesis §8); the reversal link
    RESTRICTs so a borrow cannot vanish from under its reversal.
    """

    __tablename__ = "deal_exchange_events"
    __table_args__ = (
        Index(
            "ix_deal_exchange_events_account_group_created",
            "account_id", "group_id", "created_at",
        ),
        UniqueConstraint(
            "account_id", "group_id", "cycle_key",
            name="uq_deal_exchange_events_cycle_key",
        ),
        {"schema": "trading"},
    )

    id = Column(Integer, primary_key=True, index=True)
    account_id = Column(
        Integer, ForeignKey("trading.accounts.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    group_id = Column(
        Integer, ForeignKey("trading.bot_rebalancer_groups.id", ondelete="RESTRICT"),
        nullable=False, index=True,
    )
    # Idempotency key for the pass/cycle that produced this event;
    # unique per (account_id, group_id) — enforced in migration 121.
    cycle_key = Column(String(128), nullable=False)
    kind = Column(String(32), nullable=False)  # borrow | giveback_reversal
    borrower_bot_id = Column(
        Integer, ForeignKey("trading.bots.id", ondelete="RESTRICT"),
        nullable=False, index=True,
    )
    # Points credited to the borrower: exactly its configured slice.
    borrower_points = Column(Numeric(12, 6), nullable=False)
    # The same value as an exact rational ("num/den", migration 122,
    # committee Q6): Numeric(12,6) cannot represent slices like 1/3, and
    # the rounded copy silently broke conservation and dust-funded
    # loans. The *_frac columns are the derivation's source; the
    # Numeric columns remain as rounded display copies, written from
    # the same Fraction by the single writer. NULL on pre-122 rows —
    # readers fall back to the Numeric value for those.
    borrower_points_frac = Column(String(64), nullable=True)
    # Event-level dust snapshot where a single figure is meaningful
    # (per-lender dust_after lives on the reversal plan / payload).
    dust_after = Column(Numeric(12, 6), nullable=True)
    payload = Column(JSON, nullable=True)
    reverses_event_id = Column(
        Integer,
        ForeignKey("trading.deal_exchange_events.id", ondelete="RESTRICT"),
        nullable=True, index=True,
    )
    created_at = Column(DateTime, default=utcnow, index=True)

    legs = relationship(
        "DealExchangeLeg", back_populates="event",
        cascade="all, delete-orphan",
    )
    reverses = relationship(
        "DealExchangeEvent", remote_side=[id], foreign_keys=[reverses_event_id],
    )


class DealExchangeLeg(Base):
    """One lender leg of a deal-exchange event.

    points is the gross slot points the leg surrendered
    (slots x lender slice at event time); dust_spent is dust the lender
    spent toward the cover before surrendering slots; dust_created is
    the over-cover residue credited to the lender as dust. On a
    giveback_reversal event the leg records what was restored
    (slots / points restored, net dust movement) — see
    app.services.rebalance.deal_exchange.plan_giveback.
    """

    __tablename__ = "deal_exchange_legs"
    __table_args__ = {"schema": "trading"}

    id = Column(Integer, primary_key=True, index=True)
    event_id = Column(
        Integer, ForeignKey("trading.deal_exchange_events.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    lender_bot_id = Column(
        Integer, ForeignKey("trading.bots.id", ondelete="RESTRICT"),
        nullable=False, index=True,
    )
    slots = Column(Integer, nullable=False)
    points = Column(Numeric(12, 6), nullable=False)
    dust_spent = Column(Numeric(12, 6), nullable=False, default=0)
    dust_created = Column(Numeric(12, 6), nullable=False, default=0)
    # Exact-rational copies of the three point values (migration 122,
    # committee Q6) — see DealExchangeEvent.borrower_points_frac.
    points_frac = Column(String(64), nullable=True)
    dust_spent_frac = Column(String(64), nullable=True)
    dust_created_frac = Column(String(64), nullable=True)
    created_at = Column(DateTime, default=utcnow)

    event = relationship("DealExchangeEvent", back_populates="legs")
