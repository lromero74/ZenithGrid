"""Trading identity models: accounts, bots, and their link/junction tables.

Position, trade, signal, order, and auxiliary records live in
app.models.trading_activity (split for the file-size cap).
"""

from app.utils.timeutil import utcnow
from typing import Optional

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    JSON,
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
            junction_pairs = [
                bp.product_id for bp in self.products
                if bp.product_id and not bp.deselected
            ]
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
    # Deal-exchange rebalancing (migration 121): slot-exchange engine
    # for this group. Defaults OFF — an old binary ignores the flag and
    # the ledger, so a mixed-version window degrades to today's
    # behavior, never to a half-exchange (synthesis §8).
    deal_exchange_enabled = Column(Boolean, default=False, nullable=False)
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
    # Deselection memory: the pair was removed from the bot's selected
    # set (user edit or sync heal). The row stays so the pair monitor
    # never resurrects it as a "new" listing; re-selecting flips it back.
    deselected = Column(Boolean, default=False, nullable=False)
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
