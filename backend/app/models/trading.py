"""Trading models: accounts, bots, positions, trades, orders."""

from app.utils.timeutil import utcnow
from typing import Optional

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
from sqlalchemy.sql import expression

from app.database import Base


class Account(Base):
    """
    Account model for managing CEX and DEX connections.

    Supports:
    - CEX accounts (Coinbase) with API credentials
    - DEX wallets (MetaMask, WalletConnect) with wallet addresses

    Each bot is linked to an account, enabling multi-account trading
    and account-based UI filtering.
    """
    __tablename__ = "accounts"
    __table_args__ = {'schema': 'trading'}

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("auth.users.id"), nullable=True, index=True)  # Owner (nullable for migration)
    name = Column(String, nullable=False)  # User-friendly account name
    type = Column(String, nullable=False)  # "cex" or "dex"
    is_default = Column(Boolean, default=False)  # Default account for UI
    is_active = Column(Boolean, default=True)  # Can be disabled without deletion

    # CEX-specific fields (e.g., Coinbase)
    exchange = Column(String, nullable=True)  # "coinbase"
    api_key_name = Column(String, nullable=True)  # API key name/ID
    api_private_key = Column(String, nullable=True)  # Encrypted API secret

    # DEX-specific fields
    chain_id = Column(Integer, nullable=True)  # 1=Ethereum, 56=BSC, 137=Polygon, 42161=Arbitrum
    wallet_address = Column(String, nullable=True)  # Public wallet address
    wallet_private_key = Column(String, nullable=True)  # Encrypted private key (optional)
    rpc_url = Column(String, nullable=True)  # RPC endpoint URL
    wallet_type = Column(String, nullable=True)  # "metamask", "walletconnect", "private_key"

    # Metadata
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)
    last_used_at = Column(DateTime, nullable=True)

    # Auto-buy BTC settings
    auto_buy_enabled = Column(Boolean, default=False)  # Master toggle
    auto_buy_check_interval_minutes = Column(Integer, default=5)  # Shared check interval
    auto_buy_order_type = Column(String, default="market")  # "market" or "limit"

    # Per-stablecoin auto-buy settings
    auto_buy_usd_enabled = Column(Boolean, default=False)
    auto_buy_usd_min = Column(Float, default=10.0)

    auto_buy_usdc_enabled = Column(Boolean, default=False)
    auto_buy_usdc_min = Column(Float, default=10.0)

    auto_buy_usdt_enabled = Column(Boolean, default=False)
    auto_buy_usdt_min = Column(Float, default=10.0)

    # Portfolio rebalancing (per-account allocation targets)
    rebalance_enabled = Column(Boolean, default=False)
    rebalance_target_usd_pct = Column(Float, default=34.0)
    rebalance_target_btc_pct = Column(Float, default=33.0)
    rebalance_target_eth_pct = Column(Float, default=33.0)
    rebalance_target_usdc_pct = Column(Float, default=0.0)
    rebalance_target_usdt_pct = Column(Float, default=0.0)
    # Minimum balance reserves (floor that rebalancing won't trade below)
    min_balance_usd = Column(Float, default=0.0)
    min_balance_btc = Column(Float, default=0.0)
    min_balance_eth = Column(Float, default=0.0)
    min_balance_usdc = Column(Float, default=0.0)
    min_balance_usdt = Column(Float, default=0.0)
    rebalance_drift_threshold_pct = Column(Float, default=5.0)
    rebalance_drift_over_pct = Column(Float, nullable=True)
    rebalance_drift_under_pct = Column(Float, nullable=True)
    rebalance_check_interval_minutes = Column(Integer, default=60)
    rebalance_min_trade_usd = Column(Float, default=50.0)  # deprecated, use pct
    rebalance_min_trade_pct = Column(Float, default=2.0)

    # Dust sweeping (sell non-target-currency dust into portfolio allocation)
    dust_sweep_enabled = Column(Boolean, default=False)
    # Optional HIGHER floor for the dust sweep; 0 = sweep everything sellable down
    # to the exchange minimum. Set above the minimum to deliberately keep some dust.
    dust_sweep_threshold_usd = Column(Float, default=0.0)
    dust_last_sweep_at = Column(DateTime, nullable=True)

    # Auto-liquidate open positions whose coin is (effectively) blacklisted.
    # Account-level (not exchange-level): the verdict covers any coin. Off by default.
    auto_liquidate_blacklisted = Column(Boolean, default=False, nullable=False, server_default=expression.false())

    # Speculative preset bucket — hard cap on total cost basis deployed across
    # all bots whose strategy_config.is_speculative == True. Zero (default)
    # means no bucket configured: speculative bots are soft-blocked from
    # opening new positions until the owner sets a non-zero allocation.
    speculative_allocation_pct = Column(Float, default=0.0, nullable=False)
    # Last time speculative_calibration_monitor emailed the owner a
    # weight-adjustment alert. NULL = never. Used to enforce the 30-day
    # cooldown between alerts.
    speculative_calibration_last_alerted_at = Column(DateTime, nullable=True)

    # Paper Trading
    is_paper_trading = Column(Boolean, default=False)  # True for simulated trading accounts
    paper_balances = Column(String, nullable=True)  # JSON: {"BTC": 1.0, "ETH": 10.0, "USD": 100000.0, ...}

    # Perpetual futures (INTX) configuration
    perps_portfolio_uuid = Column(String, nullable=True)  # INTX perpetuals portfolio UUID
    default_leverage = Column(Integer, default=1)  # Default leverage for new perps positions (1-10)
    margin_type = Column(String, default="CROSS")  # "CROSS" or "ISOLATED"

    # Prop firm fields (nullable — non-prop accounts leave these NULL)
    prop_firm = Column(String, nullable=True)  # "hyrotrader" | "ftmo" | None
    prop_firm_config = Column(JSON, nullable=True)  # Firm-specific JSON blob
    prop_daily_drawdown_pct = Column(Float, nullable=True)  # e.g. 4.5
    prop_total_drawdown_pct = Column(Float, nullable=True)  # e.g. 9.0
    prop_initial_deposit = Column(Float, nullable=True)  # e.g. 100000.0 USD

    # Relationships
    user = relationship("User", back_populates="accounts")
    bots = relationship("Bot", back_populates="account")
    memberships = relationship(
        "AccountMembership", back_populates="account", cascade="all, delete-orphan", lazy="select"
    )

    def get_display_name(self) -> str:
        """Get display name with type indicator"""
        type_label = "CEX" if self.type == "cex" else "DEX"
        return f"{self.name} ({type_label})"

    def get_short_address(self) -> str:
        """Get shortened wallet address for DEX accounts"""
        if self.wallet_address and len(self.wallet_address) > 10:
            return f"{self.wallet_address[:6]}...{self.wallet_address[-4:]}"
        return self.wallet_address or ""


class Bot(Base):
    __tablename__ = "bots"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("auth.users.id"), nullable=True, index=True)  # Owner (nullable for migration)
    name = Column(String, index=True)  # User-defined bot name (unique per user, not globally)
    description = Column(Text, nullable=True)  # Optional description

    # Account reference (links bot to CEX or DEX account)
    account_id = Column(Integer, ForeignKey("trading.accounts.id"), nullable=True, index=True)  # Nullable for compat

    # Exchange configuration (CEX or DEX)
    exchange_type = Column(String, default="cex", nullable=False)  # "cex" or "dex"
    chain_id = Column(Integer, nullable=True)  # Blockchain chain ID (1=Ethereum, 56=BSC, 137=Polygon, 42161=Arbitrum)
    dex_router = Column(String, nullable=True)  # DEX router address (Uniswap, PancakeSwap, SushiSwap)
    wallet_private_key = Column(String, nullable=True)  # Encrypted wallet private key for DEX trading (sensitive!)
    rpc_url = Column(String, nullable=True)  # RPC endpoint URL for blockchain connection
    wallet_address = Column(String, nullable=True)  # Derived wallet address (computed from private key)

    # Market type (spot or perpetual futures)
    market_type = Column(String, default="spot")  # "spot" or "perps"

    # Strategy configuration
    strategy_type = Column(String, index=True)  # e.g., "macd_dca", "rsi", "bollinger_bands"
    strategy_config = Column(JSON)  # JSON object with strategy-specific parameters

    # Trading pairs (support for multi-pair bots)
    product_id = Column(String, default="ETH-BTC", nullable=True)  # Legacy single pair (deprecated)
    product_ids = Column(JSON, default=list)  # List of trading pairs e.g., ["ETH-BTC", "SOL-USD", "BTC-USD"]
    split_budget_across_pairs = Column(Boolean, default=False)  # Whether to divide budget by number of pairs

    # Status
    is_active = Column(Boolean, default=False)  # Whether bot is currently running
    # True when seasonality auto-disabled this bot; mode flips may re-enable it.
    # Cleared on manual start/stop so user intent is not overridden.
    seasonality_paused = Column(Boolean, default=False, nullable=False)

    # Shared manual-sync group across accounts (bot link feature).
    # Config-only sync: strategy, parameters, and budget settings propagate
    # via explicit sync endpoints; positions/orders/runtime state never sync.
    link_group_id = Column(String(64), nullable=True, index=True)

    # Check interval (seconds between signal checks)
    # Default varies by AI provider: Gemini=10800s (3h), Claude=300s (5min)
    check_interval_seconds = Column(Integer, default=300, nullable=True)

    # Balance Reservations (prevents bots from borrowing from each other)
    # Each bot has its own allocated balance that it can use
    reserved_btc_balance = Column(Float, default=0.0)  # BTC reserved for this bot (legacy)
    reserved_usd_balance = Column(Float, default=0.0)  # USD reserved for this bot (legacy)
    budget_percentage = Column(Float, default=0.0)  # % of aggregate BTC value (preferred method)

    # Bot Budget Rebalancer
    bot_rebalancer_enabled = Column(Boolean, default=False)  # Participating in the rebalancer
    bot_rebalancer_target_pct = Column(Float, default=0.0)   # Slider value set by rebalancer

    # Soft Ceiling — last computed effective max deals (written by signal_processor on each cycle)
    soft_ceiling_effective_max = Column(Integer, nullable=True)

    # Dynamic soft ceiling — UNCLAMPED trailing-peak value for display decay
    # (NULL = disabled or not yet computed; clamp to 1..user_max applies at read).
    soft_ceiling_dynamic_max = Column(Integer, nullable=True)
    # Last time the dynamic cap was recomputed (24h downward cooldown, restart-proof).
    dynamic_ceiling_recomputed_at = Column(DateTime, nullable=True)

    # Bidirectional DCA Grid Bot - Budget Reservations
    # These track RESERVED amounts for bidirectional bots (even with 0 open positions)
    # DCA bots wait for signals, so capital must be reserved upfront
    reserved_usd_for_longs = Column(Float, default=0.0)  # USD reserved for long positions
    reserved_btc_for_shorts = Column(Float, default=0.0)  # BTC reserved for short positions

    # TradingView webhook integration
    webhook_token = Column(String, nullable=True, index=True)  # Per-bot secret for webhook auth

    # Timestamps
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)
    # Last time signal was checked (technical conditions + positions)
    last_signal_check = Column(DateTime, nullable=True)
    # Last time AI analysis was performed (expensive operation)
    last_ai_check = Column(DateTime, nullable=True)

    # Running-time tracking (for aggregate active-days calculation)
    # Accumulated seconds the bot has spent in the active (running) state.
    # Updated each time the bot is stopped: total_running_seconds += (now - last_started_at)
    total_running_seconds = Column(Float, default=0.0, nullable=True)
    # Set when the bot is started; cleared when stopped.
    last_started_at = Column(DateTime, nullable=True)

    # Relationships
    user = relationship("User", back_populates="bots")
    # Bot name must be unique per user, not globally
    __table_args__ = (UniqueConstraint("user_id", "name", name="uq_bot_user_name"), {'schema': 'trading'})

    account = relationship("Account", back_populates="bots")
    positions = relationship("Position", back_populates="bot", cascade="all, delete-orphan")
    pending_orders = relationship("PendingOrder", back_populates="bot", cascade="all, delete-orphan")
    products = relationship("BotProduct", back_populates="bot", cascade="all, delete-orphan", lazy="selectin")

    def get_trading_pairs(self):
        """Get configured trading pairs, supporting both current and legacy storage.

        Returns an empty list when nothing is configured — never invents a default
        pair (e.g. ETH-BTC) at read time; defaults belong only at bot create time.
        """
        if self.products:
            junction_pairs = [bp.product_id for bp in self.products if bp.product_id]
            configured_pairs = [pid for pid in (self.product_ids or []) if pid]
            if not configured_pairs and self.product_id:
                configured_pairs = [self.product_id]
            json_quotes = {
                pid.rsplit("-", 1)[1].upper()
                for pid in configured_pairs
                if "-" in pid
            }
            if len(json_quotes) == 1:
                configured_quote = next(iter(json_quotes))
                matching_pairs = [
                    pid
                    for pid in junction_pairs
                    if "-" in pid and pid.rsplit("-", 1)[1].upper() == configured_quote
                ]
                return matching_pairs or configured_pairs
            return junction_pairs
        if self.product_ids:
            return [pid for pid in self.product_ids if pid]
        if self.product_id:
            return [self.product_id]
        return []

    def get_quote_currency(self):
        """Get the quote currency for this bot's trading pairs (BTC or USD)"""
        pairs = self.get_trading_pairs()
        if pairs and len(pairs) > 0:
            # All pairs should have same quote currency (enforced in validation)
            first_pair = pairs[0]
            if "-" in first_pair:
                return first_pair.split("-")[1].upper()
        return "BTC"  # Default

    def get_reserved_balance(self, aggregate_value: Optional[float] = None):
        """
        Get the reserved balance for this bot's quote currency

        Args:
            aggregate_value: Total value of portfolio in bot's quote currency.
                            For BTC bots: total BTC value (BTC + all pairs as BTC)
                            For USD bots: total USD value (USD + all pairs as USD)
                            If provided and budget_percentage is set, calculates from percentage.

        Returns:
            Total reserved balance in quote currency (BTC or USD) for the entire bot, not per-deal
        """
        quote = self.get_quote_currency()

        # If budget_percentage is set and aggregate_value provided, calculate from percentage
        if self.budget_percentage > 0 and aggregate_value is not None:
            # Bot gets budget_percentage of aggregate value
            # This is the TOTAL budget for the bot, not divided by max_concurrent_deals
            bot_budget = aggregate_value * (self.budget_percentage / 100.0)
            return bot_budget

        # Fallback to legacy reserved balances
        if quote == "USD":
            return self.reserved_usd_balance
        else:
            return self.reserved_btc_balance

    def get_total_reserved_usd(self, current_btc_price: float = None) -> float:
        """
        Get total USD reserved by this bot (for bidirectional bots).

        Includes:
        - Initial USD reserved for longs
        - USD value of BTC acquired from long positions (needs to be sold later)
        - USD received from short positions (needs to buy back BTC)

        Args:
            current_btc_price: Current BTC/USD price for valuation

        Returns:
            Total USD that should be considered "locked" by this bot
        """
        total_usd = self.reserved_usd_for_longs or 0.0

        # Add USD from short positions (sold BTC, got USD, need to buy back)
        for position in self.positions:
            if position.status == "open" and position.direction == "short":
                # Short position: we received USD, it's locked until we buy back BTC
                total_usd += position.short_total_sold_quote or 0.0

        # Add USD value of BTC in long positions (bought BTC, need to sell it)
        if current_btc_price:
            for position in self.positions:
                if position.status == "open" and position.direction == "long":
                    # Long position: BTC we own, valued in USD
                    btc_amount = position.total_base_acquired or 0.0
                    total_usd += btc_amount * current_btc_price

        return total_usd

    def get_total_reserved_btc(self, current_btc_price: float = None) -> float:
        """
        Get total BTC reserved by this bot (for bidirectional bots).

        Includes:
        - Initial BTC reserved for shorts
        - BTC acquired from long positions (bought BTC, need to sell it)
        - BTC value of USD from short positions (got USD, need to buy back BTC)

        Args:
            current_btc_price: Current BTC/USD price for valuation

        Returns:
            Total BTC that should be considered "locked" by this bot
        """
        total_btc = self.reserved_btc_for_shorts or 0.0

        # Add BTC from long positions (bought BTC, need to sell it)
        for position in self.positions:
            if position.status == "open" and position.direction == "long":
                total_btc += position.total_base_acquired or 0.0

        # Add BTC value of USD from short positions
        if current_btc_price and current_btc_price > 0:
            for position in self.positions:
                if position.status == "open" and position.direction == "short":
                    # Short: we have USD, need to convert to BTC equivalent
                    usd_amount = position.short_total_sold_quote or 0.0
                    total_btc += usd_amount / current_btc_price

        return total_btc


class BotRebalancerGroup(Base):
    """Per-account, per-currency rebalancer group settings."""
    __tablename__ = "bot_rebalancer_groups"
    __table_args__ = (
        UniqueConstraint("account_id", "base_currency", name="uq_rebalancer_group"),
        {'schema': 'trading'},
    )

    id = Column(Integer, primary_key=True, index=True)
    # CASCADE: rebalancer-group settings are per-account config (not financial history),
    # so they go with the account. Matches migration 076 (fresh-install parity).
    account_id = Column(
        Integer, ForeignKey("trading.accounts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # NOTE: despite the name, this stores the QUOTE currency of the rebalancer
    # group (e.g. "USD", "USDC", "BTC") — callers pass bot.get_quote_currency().
    # Kept as-is to avoid a migration; the name is a historical misnomer only.
    base_currency = Column(String(20), nullable=False)
    max_total_pct = Column(Float, default=100.0)
    overweight_tolerance_pct = Column(Float, default=5.0)
    enabled = Column(Boolean, default=True)
    # Adaptive mode: lend idle bots' unused share to full bots as a temporary
    # soft-ceiling bump (reversible; totals still capped at max_total_pct).
    adaptive_enabled = Column(Boolean, default=False)
    # Adaptive intensity: light (lenders keep a two-deal reserve), medium
    # (one-deal ask, one-deal reserve — the original behavior), heavy
    # (borrowers ask two deals per pass). Unknown values fail closed to
    # medium in the engine; default medium preserves current behavior.
    adaptive_intensity = Column(String(10), default="medium")
    # Dynamic max allocation: group-wide SO-depth stress throttle. Ceiling is
    # max_total_pct; floor defaults to the ceiling (= no-op) until set.
    # getattr fallbacks keep pre-migration rows behaving as today (disabled,
    # floor = ceiling, suggest-only on).
    max_floor_pct = Column(Float, default=None)
    dynamic_max_enabled = Column(Boolean, default=False)
    dynamic_max_suggest_only = Column(Boolean, default=True)
    # Persisted dynamic-max pass status (migration 110): the last computed
    # effective max / stress / calm streak / state, plus when it was
    # computed. All NULL = the pass never ran; web GETs serve these stored
    # values when all five are non-NULL, else cold defaults.
    dm_effective_max_pct = Column(Float, nullable=True)
    dm_stress = Column(Float, nullable=True)
    dm_calm_streak = Column(Integer, nullable=True)
    dm_state = Column(String(10), nullable=True)
    dm_computed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utcnow)


class BotProduct(Base):
    """Junction table for bot trading pairs (normalized from bots.product_ids JSON)."""
    __tablename__ = "bot_products"

    id = Column(Integer, primary_key=True, index=True)
    bot_id = Column(Integer, ForeignKey("trading.bots.id", ondelete="CASCADE"), nullable=False, index=True)
    product_id = Column(String, nullable=False, index=True)
    created_at = Column(DateTime, default=utcnow)

    __table_args__ = (UniqueConstraint("bot_id", "product_id", name="uq_bot_product"), {'schema': 'trading'})

    # Relationships
    bot = relationship("Bot", back_populates="products")


class BotTemplate(Base):
    __tablename__ = "bot_templates"
    __table_args__ = {'schema': 'trading'}

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("auth.users.id"), nullable=True, index=True)  # Owner (null = system preset)
    name = Column(String, unique=True, index=True)  # Template name
    description = Column(Text, nullable=True)  # Optional description

    # Strategy configuration (copied from Bot)
    strategy_type = Column(String, index=True)
    strategy_config = Column(JSON)

    # Default trading pairs (optional)
    product_ids = Column(JSON, default=list)
    split_budget_across_pairs = Column(Boolean, default=False)

    # Template metadata
    is_default = Column(Boolean, default=False)  # System preset vs user-created
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    # Relationships
    user = relationship("User", back_populates="bot_templates")
    products = relationship(
        "BotTemplateProduct", back_populates="template",
        cascade="all, delete-orphan", lazy="selectin"
    )

    def get_trading_pairs(self):
        """Get list of trading pairs for this template from the junction table"""
        if self.products:
            return [bp.product_id for bp in self.products]
        return []


class BotTemplateProduct(Base):
    """Junction table for template trading pairs (normalized from bot_templates.product_ids JSON)."""
    __tablename__ = "bot_template_products"

    id = Column(Integer, primary_key=True, index=True)
    template_id = Column(
        Integer, ForeignKey("trading.bot_templates.id", ondelete="CASCADE"), nullable=False, index=True
    )
    product_id = Column(String, nullable=False, index=True)
    created_at = Column(DateTime, default=utcnow)

    __table_args__ = (UniqueConstraint("template_id", "product_id", name="uq_template_product"), {'schema': 'trading'})

    # Relationships
    template = relationship("BotTemplate", back_populates="products")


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
