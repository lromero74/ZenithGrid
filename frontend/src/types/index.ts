// Minimal structural type for a React Query mutation passed to a child as a
// prop. Components that only fire the mutation need just `.mutate`; the real
// `UseMutationResult` object (with isPending, etc.) is assignable to this.
export interface MutationLike<TVars = void> {
  mutate: (variables: TVars) => void;
  isPending?: boolean;
}

// Bot strategy configuration. Stored backend-side as an open JSON dict, so the
// known fields are typed strictly while the index signature carries any extra
// keys forms may set (as `unknown`, never `any`). The same shape is used for a
// bot's live config and for the snapshot frozen onto a position at open.
export interface StrategyConfig {
  streaming_enabled?: boolean;
  // sizing
  base_order_percentage?: number;
  base_order_value?: number;
  base_order_size?: number;
  base_order_btc?: number;
  base_order_type?: string;
  auto_calculate_order_sizes?: boolean;
  dca_order_value?: number;
  safety_order_percentage?: number;
  safety_order_step_scale?: number;
  safety_order_volume_scale?: number;
  safety_order_size?: number;
  safety_order_btc?: number;
  safety_order_type?: string;
  price_deviation?: number;
  volatility_multiplier?: number;
  dca_target_reference?: string;
  initial_budget_percentage?: number;
  use_manual_sizing?: boolean;
  max_safety_orders?: number;
  grace_safety_orders?: number;
  min_daily_volume?: number;
  // profit / risk
  take_profit_percentage?: number;
  take_profit_mode?: string;
  take_profit_order_type?: string;
  min_profit_percentage?: number;
  default_tp_pct?: number;
  default_sl_pct?: number;
  trailing_take_profit?: boolean;
  trailing_tp_deviation?: number;
  trailing_deviation?: number;
  stop_loss_enabled?: boolean;
  stop_loss_percentage?: number;
  slippage_guard?: boolean;
  max_buy_slippage_pct?: number;
  max_sell_slippage_pct?: number;
  thin_book_exit_mode?: 'market_chunks' | 'limit_ladder';
  thin_book_ladder_steps?: number;
  thin_book_ladder_step_pct?: number;
  risk_tolerance?: string;
  // execution
  base_execution_type?: string;
  dca_execution_type?: string;
  // entry/exit conditions (open shapes: flat arrays or grouped expressions)
  base_order_conditions?: unknown;
  safety_order_conditions?: unknown;
  take_profit_conditions?: unknown;
  buy_conditions?: unknown;
  sell_conditions?: unknown;
  base_order_logic?: 'and' | 'or';
  safety_order_logic?: 'and' | 'or';
  take_profit_logic?: 'and' | 'or';
  // concurrency / cadence
  max_concurrent_deals?: number;
  max_concurrent_positions?: number;
  max_simultaneous_same_pair?: number;
  check_interval_seconds?: number;
  enable_soft_ceiling?: boolean;
  // multi-pair management
  auto_add_new_pairs?: boolean;
  skip_stable_pairs?: boolean;
  // categories / AI
  ai_provider?: string;
  ai_risk_preset?: string;
  allowed_categories?: string[];
  is_speculative?: boolean | string;  // stored as JSON string "true" by the speculative preset; boolean tolerated
  speculative_mode?: boolean;
  target_multiple?: number;
  max_synthetic_pct?: number;
  // direction / perps
  direction?: string;
  leverage?: number;
  margin_type?: string;
  // grid strategy state (shape owned by GridVisualizer; opaque here)
  grid_state?: unknown;
  // open-ended tail — forms may set additional config keys
  [key: string]: unknown;
}

// Perps portfolio summary block (open dict; known reads typed).
export interface PerpsSummary {
  total_usd_value?: number;
  is_refreshing?: boolean;
  [key: string]: unknown;
}

export interface SafetyOrderTarget {
  order_number: number
  deviation_pct: number
  price: number
}

export interface SafetyOrderPlan {
  locked?: boolean
  atr?: number
  atr_pct?: number
  close_price?: number
  entry_price?: number
  volatility_multiplier?: number
  base_deviation_pct?: number
  step_scale?: number
  direction?: string
  max_safety_orders?: number
  targets?: SafetyOrderTarget[]
  locked_at?: string
}

export interface Position {
  id: number;
  user_id?: number | null;  // Owner (for user-specific deal numbers)
  user_deal_number?: number | null;  // User-specific sequential deal number
  bot_id?: number | null;
  product_id?: string;
  status: string;
  account_id?: number | null;  // For multi-account support
  bot_config?: StrategyConfig;  // Snapshot of bot config at position open
  opened_at: string;
  closed_at: string | null;
  exit_reason?: string | null;
  exit_source?: string | null;
  exit_trigger_reason?: string | null;
  exit_process_role?: string | null;
  exit_hostname?: string | null;
  exit_order_id?: string | null;

  // Bidirectional DCA Grid Bot - Direction
  direction?: string;  // "long" or "short" (default: "long")

  initial_quote_balance: number;  // BTC or USD
  max_quote_allowed: number;      // BTC or USD
  total_quote_spent: number;      // BTC or USD
  total_base_acquired: number;    // ETH, ADA, etc.
  average_buy_price: number;
  entry_fees_quote?: number;      // Entry fees paid in quote (for net P/L preview)

  // Bidirectional DCA Grid Bot - Short Position Tracking
  entry_price?: number | null;  // Initial entry price (for both long and short)
  short_entry_price?: number | null;  // Price at first short
  short_average_sell_price?: number | null;  // Average price of all short sells
  short_total_sold_quote?: number | null;  // Total USD received from selling
  short_total_sold_base?: number | null;  // Total BTC sold

  sell_price: number | null;
  total_quote_received: number | null;  // BTC or USD
  profit_quote: number | null;    // BTC or USD
  profit_percentage: number | null;
  trade_count: number;
  safety_orders_deployed?: number;  // SO levels filled (sums cascade levels, not trade rows)
  first_buy_price?: number | null;  // Price of first (base order) buy trade
  last_buy_price?: number | null;   // Price of most recent buy trade
  btc_usd_price_at_open?: number;
  btc_usd_price_at_close?: number;
  profit_usd?: number;
  strategy_config_snapshot?: StrategyConfig;  // Snapshot of bot config when position opened
  pending_orders_count?: number;  // Count of unfilled limit orders (for Active orders display)
  last_error_message?: string | null;  // Last error message (for UI display)
  last_error_timestamp?: string | null;  // When the error occurred
  notes?: string | null;  // User notes for position
  closing_via_limit?: boolean;  // Whether position is closing via limit order
  tp_min_profit_price?: number | null;  // Price where the TP gate's net-of-fees floor is cleared (long only; null = unknown)
  atr_14?: number | null;  // ATR(14) on the deal's own timeframe, quote units (null = unknown)
  tp_condition_armed?: boolean | null;  // Minimum-mode exit conditions currently met, waiting on the profit floor
  limit_close_order_id?: string | null;  // Coinbase order ID for limit close
  limit_order_details?: LimitOrderDetails | null;  // Details of the limit close order
  execution_override?: string | null;  // Per-deal execution mode ("market" | "post_only_limit" | null=bot default)
  safety_order_plan?: SafetyOrderPlan | null;  // ATR SO targets locked at base-order fill
  live_orders?: PendingOrderSummary[];  // Live limit orders (entry/safety/exit) with partial-fill info
  is_blacklisted?: boolean;  // Whether the coin is on the blacklist
  blacklist_reason?: string | null;  // Reason the coin is blacklisted
  coin_category?: string | null;  // Coin category (APPROVED/BORDERLINE/QUESTIONABLE/MEME/BLACKLISTED/null)
  computed_max_budget?: number | null;  // Pre-computed resize budget

  // Perpetual futures fields
  product_type?: 'spot' | 'future';
  leverage?: number | null;
  perps_margin_type?: 'CROSS' | 'ISOLATED' | null;
  liquidation_price?: number | null;
  funding_fees_total?: number;
  tp_price?: number | null;
  sl_price?: number | null;
  unrealized_pnl?: number | null;
}

export interface LimitOrderDetails {
  limit_price: number;
  remaining_amount: number;
  filled_amount: number;
  fill_percentage: number;
  fills: LimitOrderFill[];
  status: string;  // "pending", "partially_filled", "filled", "canceled"
}

export interface PendingOrderSummary {
  order_kind: string;      // "Entry" | "Safety #N" | "Exit"
  side: string;            // "BUY" | "SELL"
  resting_side: string;    // "bid" | "ask"
  status: string;          // "pending" | "partially_filled"
  is_post_only: boolean;
  limit_price: number;
  filled_base: number;
  remaining_base: number;
  fill_pct: number;        // 0..100
}

export interface LimitOrderFill {
  price: number;
  base_amount: number;
  quote_amount: number;
  timestamp: string;
}

export interface Trade {
  id: number;
  position_id: number;
  timestamp: string;
  side: string;
  quote_amount: number;  // BTC or USD
  base_amount: number;   // ETH, ADA, etc.
  price: number;
  trade_type: string;
  order_id: string | null;
  dca_levels?: number;   // how many SO levels this trade covers (>1 for a cascade)
  trigger_reason?: string | null;  // why this order fired (null for pre-v3.15.1 trades)
}

export interface Signal {
  id: number;
  timestamp: string;
  signal_type: string;
  macd_value: number;
  macd_signal: number;
  macd_histogram: number;
  price: number;
  action_taken: string | null;
  reason: string | null;
}

export interface AIBotLog {
  id: number;
  bot_id: number;
  position_id: number | null;
  timestamp: string;
  thinking: string;
  decision: string;
  confidence: number | null;
  current_price: number | null;
  position_status: string | null;
  product_id: string | null;
  context: unknown;
}

export interface AIToolCall {
  name: string;
  input: Record<string, unknown>;
  output_summary?: string | null;
  output?: unknown;
  turn?: number;
}

// Speculative-mode component score row — each weighted quantitative signal
// is logged so users (and a later calibration pass) can see which components
// fired for each AI call. Shape mirrors the backend
// speculative_signals.score_speculative_setup() "components" entries.
export interface SpeculativeSignalComponent {
  // whether the component fired on this call
  fired: boolean;
  // weight points the component contributes to the 0-100 score when fired
  weight: number;
  // contribution actually added to the score (weight when fired, 0 otherwise)
  contribution: number;
}

export interface AIOpinionLog {
  id: number;
  position_id: number | null;
  bot_id: number | null;
  product_id: string;
  is_sell_check: boolean;
  signal: string;
  confidence: number;
  reasoning: string | null;
  ai_model: string | null;
  tool_calls: AIToolCall[] | null;
  created_at: string;
  outcome: string | null;
  realized_pnl_pct: number | null;
  closed_at: string | null;

  // Speculative-preset extras — optional until the backend persists them,
  // renders nothing when absent. See PRPs/high-risk-doubling-preset.md §D4.
  doubling_probability_score?: number | null;
  speculative_score?: number | null;
  speculative_components?: Record<string, SpeculativeSignalComponent> | null;
}

export interface MarketData {
  id: number;
  timestamp: string;
  price: number;
  macd_value: number | null;
  macd_signal: number | null;
  macd_histogram: number | null;
}

export interface DashboardStats {
  current_position: Position | null;
  total_positions: number;
  total_profit_quote: number;  // Total profit in quote currency
  win_rate: number;
  current_price: number;
  btc_balance: number;
  eth_balance: number;
  monitor_running: boolean;
}

export interface Settings {
  coinbase_api_key?: string;
  coinbase_api_secret?: string;
  initial_btc_percentage: number;
  dca_percentage: number;
  max_btc_usage_percentage: number;
  min_profit_percentage: number;
  macd_fast_period: number;
  macd_slow_period: number;
  macd_signal_period: number;
  candle_interval: string;
}

export interface Candle {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

export interface ReservedBalances {
  BTC: number;
  ETH: number;
  USD: number;
  USDC: number;
  USDT: number;
}

export interface Balances {
  btc: number;
  eth: number;
  eth_value_in_btc: number;
  total_btc_value: number;
  current_eth_btc_price: number;
  btc_usd_price: number;
  total_usd_value: number;

  // Multi-currency support
  usd: number;
  usdc: number;
  usdt: number;

  // Capital reservation tracking (matches backend structure)
  reserved_in_positions: ReservedBalances;
  reserved_in_pending_orders: ReservedBalances;

  // Available balances for new bots
  available_btc: number;
  available_usd: number;
  available_eth: number;
  available_usdc: number;
  available_usdt: number;

  // USD value of wallet coins not backed by an open position (and not a BTC/ETH/
  // stablecoin row). Surfaced so the Balances panel reconciles with Account Value.
  // Cache-only on the backend — 0 with available=false means "not loaded yet".
  untracked_usd?: number;
  untracked_usd_available?: boolean;
}

export interface AggregateValue {
  aggregate_btc_value: number;
  aggregate_usd_value: number;
  aggregate_eth_value?: number;
  market_btc_value?: number;
  market_usd_value?: number;
  market_usdc_value?: number;
  market_eth_value?: number;
  market_values?: Record<string, number>;
  btc_usd_price: number;
  eth_usd_price?: number;
  // True when any sub-call failed; the failed fields (values kept at the 0.0
  // fallback) are named in errors so "zero" is distinguishable from "unknown".
  partial?: boolean;
  errors?: Record<string, string>;
}

export interface StrategyParameter {
  name: string;
  display_name?: string;
  description: string;
  default: number | string | boolean | null;
  min_value?: number;
  max_value?: number;
  type: 'float' | 'int' | 'string' | 'bool' | 'text';
  options?: string[];
  required?: boolean;
  group?: string;
  visible_when?: Record<string, unknown>;
  paper_trading_only?: boolean;
}

export interface StrategyDefinition {
  id: string;
  name: string;
  description: string;
  parameters: StrategyParameter[];
}

export interface Bot {
  id: number;
  name: string;
  description: string | null;
  market_type?: 'spot' | 'perps';  // "spot" or "perps"
  strategy_type: string;
  strategy_config: StrategyConfig;
  product_id: string;
  product_ids?: string[];  // Multi-pair support
  split_budget_across_pairs?: boolean;
  reserved_btc_balance: number;
  reserved_usd_balance: number;
  budget_percentage: number;
  check_interval_seconds?: number;  // Bot poll interval (model column; defaults to 300)
  is_active: boolean;
  created_at: string;
  updated_at: string;
  last_signal_check: string | null;
  insufficient_funds?: boolean;
  budget_utilization_percentage?: number;
  soft_ceiling_effective_max?: number | null;  // Backend-computed effective concurrent-deal cap
  deal_exchange_net_slots?: number | null;  // Deal exchange: + borrowed / − lent slots (null = not a participant)
  effective_max_deals?: number | null;  // Deal-exchange counting allowance (configured + net slots)
  link_group_id?: string | null;  // Shared manual-sync group across accounts
  linked_account_ids?: number[];  // Distinct account IDs sharing this bot's link group
  in_sync?: boolean | null;  // Null = unknown/ungrouped; else matches every linked sibling
  account_id?: number | null;  // For multi-account support
  account_name?: string;  // Human-readable account label (joined by backend)
  exchange_type?: 'cex' | 'dex';  // Exchange type
  quote_currency?: string;  // Quote currency for bot's pairs (BTC or USD)
  open_positions_count?: number;  // Number of open positions for this bot
  // Stats fields returned by list endpoint
  closed_positions_count?: number;
  closed_today_count?: number;
  trades_per_day?: number;
  total_pnl_usd?: number;
  total_pnl_btc?: number;
  total_pnl_percentage?: number;
  avg_daily_pnl_usd?: number;
  avg_daily_pnl_btc?: number;
  avg_daily_pnl_usd_active?: number;  // PnL per active running day
  avg_daily_pnl_btc_active?: number;
  aggregate_running_days?: number;  // Total days bot has been in running state
  calendar_days?: number;  // Calendar days since bot creation
  win_rate?: number;
  rebalancer_gated?: boolean;  // True when last cycle was restricted due to overweight quote currency
}

export interface BotCreate {
  name: string;
  description?: string;
  market_type?: 'spot' | 'perps';
  strategy_type: string;
  strategy_config: StrategyConfig;
  product_id: string;
  product_ids?: string[];
  split_budget_across_pairs?: boolean;
  account_id?: number | null;
  check_interval_seconds?: number;
  exchange_type?: 'cex' | 'dex';
  chain_id?: number;
  dex_router?: string;
  wallet_private_key?: string;
  rpc_url?: string;
  reserved_btc_balance?: number;
  reserved_usd_balance?: number;
  budget_percentage?: number;
}

export interface PerpsProduct {
  product_id: string;
  display_name: string;
  base_currency: string;
  quote_currency: string;
  status: string;
  price: string;
  volume_24h: string;
}

export interface PerpsPosition {
  id: number;
  product_id: string;
  direction: string;
  status: string;
  leverage: number;
  margin_type: string;
  entry_price: number;
  current_size: number;
  notional_usdc: number;
  unrealized_pnl: number | null;
  liquidation_price: number | null;
  tp_price: number | null;
  sl_price: number | null;
  funding_fees_total: number;
  opened_at: string;
  trade_count: number;
}

export interface PerpsPortfolio {
  portfolio_uuid: string;
  summary: PerpsSummary;
  balances: Record<string, unknown>;
}

export interface BotStats {
  bot: Bot;
  total_positions: number;
  open_positions: number;
  closed_positions: number;
  max_concurrent_deals: number;  // Max deals allowed simultaneously
  total_profit_quote: number;  // Total profit in quote currency
  quote_currency: string;  // Quote currency (BTC or USD)
  total_profit_usd: number;
  win_rate: number;
  avg_profit_per_position: number;
  insufficient_funds: boolean | null;  // null = budget unknown (calculation failed)
  budget_utilization_percentage?: number | null;  // % of allocated budget in open positions; null = unknown
  budget_data_available?: boolean;  // false when the backend budget calculation failed
}

export interface OrderHistory {
  id: number;
  timestamp: string;
  bot_id: number;
  bot_name: string;
  position_id: number | null;
  product_id: string;
  side: string;
  order_type: string;
  trade_type: string;
  quote_amount: number;
  base_amount: number | null;
  price: number | null;
  status: string;
  order_id: string | null;
  error_message: string | null;
}

// Market Sentiment Types
export interface FearGreedData {
  value: number
  value_classification: string
  timestamp: string
  time_until_update: string | null
}

export interface FearGreedResponse {
  data: FearGreedData
  cached_at: string
  cache_expires_at: string
}

export interface BlockHeightResponse {
  height: number
  timestamp: string
}

export interface USDebtResponse {
  total_debt: number
  debt_per_second: number
  gdp: number
  debt_to_gdp_ratio: number
  record_date: string
  cached_at: string
  cache_expires_at: string
  // Debt ceiling info
  debt_ceiling: number | null
  debt_ceiling_suspended: boolean
  debt_ceiling_note: string | null
  headroom: number | null
}

export interface HalvingCountdown {
  blocksRemaining: number
  estimatedDate: Date
  daysRemaining: number
  hoursRemaining: number
  minutesRemaining: number
  percentComplete: number
}

// Market Metrics Types
export interface BTCDominanceResponse {
  btc_dominance: number
  eth_dominance: number
  others_dominance: number
  total_market_cap: number
  cached_at: string
}

export interface AltseasonIndexResponse {
  altseason_index: number
  season: 'Altcoin Season' | 'Bitcoin Season' | 'Neutral'
  outperformers: number
  total_altcoins: number
  btc_30d_change: number
  cached_at: string
}

export interface StablecoinMcapResponse {
  total_stablecoin_mcap: number
  usdt_mcap: number
  usdc_mcap: number
  dai_mcap: number
  others_mcap: number
  cached_at: string
}

export interface TotalMarketCapResponse {
  total_market_cap: number
  cached_at: string
}

export interface BTCSupplyResponse {
  circulating: number
  max_supply: number
  remaining: number
  percent_mined: number
  current_block: number
  cached_at: string
}

export interface MempoolResponse {
  tx_count: number
  vsize: number
  total_fee: number
  fee_fastest: number
  fee_half_hour: number
  fee_hour: number
  fee_economy: number
  congestion: 'High' | 'Medium' | 'Low'
  cached_at: string
}

export interface HashRateResponse {
  hash_rate_eh: number
  difficulty: number
  difficulty_t: number
  cached_at: string
}

export interface LightningResponse {
  channel_count: number
  node_count: number
  total_capacity_btc: number
  avg_capacity_sats: number
  avg_fee_rate: number
  cached_at: string
}

export interface ATHResponse {
  current_price: number
  ath: number
  ath_date: string
  days_since_ath: number
  drawdown_pct: number
  recovery_pct: number
  cached_at: string
}

export interface BTCRSIResponse {
  rsi: number
  zone: string
  cached_at: string
  cache_expires_at: string
}

export interface DebtCeilingEvent {
  date: string
  amount_trillion: number | null
  suspended: boolean
  suspension_end: string | null
  note: string
  legislation: string | null
  political_context: string | null
  source_url: string | null
}

export interface DebtCeilingHistoryResponse {
  events: DebtCeilingEvent[]
  total_events: number
  last_updated: string
}

export interface MetricHistoryPoint {
  value: number
  recorded_at: string
}

export interface MetricHistoryResponse {
  metric_name: string
  data: MetricHistoryPoint[]
}

// Reports & Goals
export interface TieredAISummary {
  simple: string | null
  detailed: string | null
}

export interface ReportGoal {
  id: number
  account_id?: number | null
  name: string
  target_type: 'balance' | 'profit' | 'both' | 'income' | 'expenses'
  target_currency: 'USD' | 'BTC'
  target_value: number
  target_balance_value?: number | null
  target_profit_value?: number | null
  income_period?: 'daily' | 'weekly' | 'monthly' | 'yearly' | null
  expense_period?: 'weekly' | 'monthly' | 'quarterly' | 'yearly' | null
  tax_withholding_pct?: number
  expense_sort_mode?: 'amount_asc' | 'amount_desc' | 'custom'
  expense_item_count?: number
  savings_target_count?: number
  time_horizon_months: number
  start_date: string | null
  target_date: string | null
  is_active: boolean
  achieved_at: string | null
  created_at: string | null
  chart_horizon?: string
  show_minimap?: boolean
  minimap_threshold_days?: number
  link_group_id?: string | null
  linked_account_ids?: number[]
  in_sync?: boolean | null
}

export interface ExpenseItem {
  id: number
  goal_id: number
  category: string
  name: string
  amount: number
  frequency: string
  frequency_n?: number | null
  frequency_anchor?: string | null
  due_day?: number | null
  due_month?: number | null
  login_url?: string | null
  amount_mode?: 'fixed' | 'percent_of_income'
  percent_of_income?: number | null
  percent_basis?: 'pre_tax' | 'post_tax' | null
  is_active: boolean
  sort_order?: number
  normalized_amount?: number
  created_at: string | null
  // Savings target fields
  item_type?: 'expense' | 'savings_target'
  savings_target_amount?: number | null
  savings_target_date?: string | null       // ISO date YYYY-MM-DD
  savings_is_recurring?: boolean
  savings_recurrence_months?: number | null
  assumed_growth_rate_pct?: number | null
  effective_growth_rate_pct?: number | null
  growth_rate_source?: 'override' | 'account'
  savings_current_balance?: number
  // Computed fields (returned by list endpoint with unified waterfall)
  gross_target?: number       // Total to accumulate by deadline (includes tax gross-up + principal for recurring)
  capital_required?: number   // PV: what must be reserved today for compound growth to reach target
  capital_gap?: number        // max(0, capital_required - dynamic_reserved)
  monthly_contribution?: number  // PMT: monthly income needed if capital_gap > 0
  dynamic_reserved?: number   // Amount actually reserved from account balance at this sort position
  income_earmarked?: number   // Monthly income earmarked for this savings reservation
  dynamic_on_track?: boolean  // True when dynamic_reserved >= capital_required
  waterfall_status?: string   // covered | partial | uncovered | funded | blocked | past_due
  waterfall_coverage_pct?: number
}

export type ScheduleType = 'daily' | 'weekly' | 'monthly' | 'quarterly' | 'yearly'
export type PeriodWindow = 'full_prior' | 'wtd' | 'mtd' | 'qtd' | 'ytd' | 'trailing'
export type LookbackUnit = 'days' | 'weeks' | 'months' | 'years'

export interface RecipientEntry {
  email: string
  color_scheme: 'dark' | 'clean'
}

export interface ReportSchedule {
  id: number
  name: string
  periodicity: string
  schedule_type: ScheduleType | null
  schedule_days: number[] | null
  quarter_start_month: number | null
  period_window: PeriodWindow
  lookback_value: number | null
  lookback_unit: LookbackUnit | null
  force_standard_days: number[] | null
  show_expense_lookahead: boolean
  account_id?: number | null
  is_enabled: boolean
  recipients: RecipientEntry[]
  ai_provider?: string | null
  ai_provider_fallback?: boolean | null
  generate_ai_summary: boolean
  chart_horizon?: string
  chart_lookahead_multiplier?: number
  show_minimap?: boolean
  retention_count?: number | null
  retention_days?: number | null
  goal_ids: number[]
  last_run_at: string | null
  next_run_at: string | null
  created_at: string | null
  link_group_id?: string | null
  linked_account_ids?: number[]
  in_sync?: boolean | null
}

export interface ReportSummary {
  id: number
  account_id?: number | null
  schedule_id?: number | null
  schedule_name?: string | null
  period_start: string | null
  period_end: string | null
  periodicity: string
  report_data?: Record<string, unknown> | null
  ai_summary?: string | TieredAISummary | null
  ai_provider_used?: string | null
  delivery_status: string
  delivered_at: string | null
  delivery_recipients?: string[] | null
  generation_status?: 'pending' | 'complete' | 'failed'
  generation_error?: string | null
  has_pdf: boolean
  html_content?: string | null
  created_at: string | null
}

// Goal Trend Chart
export interface GoalTrendPoint {
  date: string
  current_value: number
  ideal_value: number
  progress_pct: number
  on_track: boolean
}

export interface GoalTrendData {
  goal: {
    id: number
    name: string
    target_type: string
    target_currency: string
    target_value: number
    start_date: string
    target_date: string
  }
  ideal_start_value: number
  ideal_end_value: number
  data_points: GoalTrendPoint[]
  chart_settings?: {
    chart_horizon: string
  }
}
