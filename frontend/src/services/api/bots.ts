import { api } from './client';
import type {
  Bot,
  BotCreate,
  BotStats,
  StrategyConfig,
  StrategyDefinition,
} from '../../types';


export interface BotLogEntry {
  id: number;
  timestamp: string;
  log_type?: string;
  product_id?: string | null;
  current_price: number | null;
  decision?: string | null;
  confidence?: number | null;
  phase?: string | null;
  evaluation_engine?: 'rest' | 'stream' | string | null;
  candle_start?: string | null;
  candle_close?: string | null;
  evaluation_latency_ms?: number | null;
  conditions_met?: boolean | null;
  position_status?: string | null;
  thinking?: string | null;
  conditions_detail?: IndicatorConditionDetail[] | null;
  indicators_snapshot?: Record<string, unknown> | null;
  [key: string]: unknown;
}

export interface IndicatorConditionDetail {
  type: string;
  timeframe?: string;
  operator?: string;
  threshold?: number;
  value?: number | string | null;
  actual_value: number | null;
  actual?: number | string | null;
  result: boolean;
  met?: boolean;
  negated?: boolean;
  error?: string;
  reason?: string;
  previous_value?: number;
  indicator?: string;
  ai_reasoning?: string;
}

export interface ScannerPatternData {
  entry_price?: number;
  stop_loss?: number;
  take_profit_target?: number;
  risk_reward_ratio?: number;
  pole_gain_pct?: number;
  retracement_pct?: number;
  volume_ratio?: number;
  pullback_candles?: number;
}

export interface ScannerLogEntry extends BotLogEntry {
  scan_type: string;
  decision: string;
  reason?: string | null;
  volume_ratio?: number | null;
  pattern_data?: ScannerPatternData | null;
}

export interface IndicatorLogEntry extends BotLogEntry {
  bot_id: number;
  product_id: string;
  phase: string;
  evaluation_engine: 'rest' | 'stream' | string | null;
  candle_start: string | null;
  candle_close: string | null;
  evaluation_latency_ms: number | null;
  conditions_met: boolean;
  conditions_detail: IndicatorConditionDetail[];
  indicators_snapshot: Record<string, unknown> | null;
}

export interface BotScanTelemetry {
  bot_id: number;
  configured_pairs: number;
  eligible_pairs: number;
  selected_pairs: number;
  completed_pairs: number;
  timed_out_pairs: number;
  error_pairs: number;
  not_completed_pairs: number;
  deferred_pairs: number;
  started_at: string;
  finished_at: string | null;
  entry_engine: 'rest' | 'stream';
  observation_engine: 'stream_shadow' | null;
  position_engine: 'rest';
  stream?: BotStreamTelemetry | null;
}

export interface BotStreamPassTelemetry {
  candle_close: string;
  eligible_pairs: number;
  captured_pairs: number;
  evaluated_pairs: number;
  suppressed_pairs: number;
  failed_pairs: number;
  pending_pairs: number;
  coverage_pct: number | null;
  evaluation_latency_ms_p95: number | null;
  evaluation_latency_ms_max: number | null;
  degraded_reasons: Record<string, number>;
}

export interface BotStreamRollingTelemetry {
  passes: number;
  eligible_pair_events: number;
  completed_pair_events: number;
  evaluated_pair_events: number;
  suppressed_pair_events: number;
  failed_pair_events: number;
  coverage_pct: number | null;
  evaluation_latency_ms_p95: number | null;
  evaluation_latency_ms_max: number | null;
  degraded_reasons: Record<string, number>;
}

export interface BotStreamTelemetry {
  latest: BotStreamPassTelemetry;
  rolling: BotStreamRollingTelemetry;
}

export interface BotTemplate {
  id?: number;
  name?: string;
  description?: string;
  is_default?: boolean;
  strategy_type?: string;
  market_type?: 'spot' | 'perps';
  product_id?: string;
  product_ids?: string[];
  split_budget_across_pairs?: boolean;
  reserved_btc_balance?: number;
  reserved_usd_balance?: number;
  budget_percentage?: number;
  check_interval_seconds?: number;
  strategy_config?: StrategyConfig;
  exchange_type?: 'cex' | 'dex';
  config?: Record<string, unknown>;
  [key: string]: unknown;
}

export type BotSyncScope = 'all' | 'definition'

export interface BotSyncPreviewEntry {
  in_sync: boolean
  field_diffs: { field: string; source: unknown; target: unknown }[]
  added_pairs: string[]
  removed_pairs: string[]
  sibling_account_id?: number | null
  sibling_account_name?: string
}

export type BotSyncPreview = Record<string, BotSyncPreviewEntry>

export const botsApi = {
  getStrategies: () =>
    api.get<StrategyDefinition[]>('/strategies/').then((res) => res.data),
  getStrategy: (strategyId: string) =>
    api.get<StrategyDefinition>(`/strategies/${strategyId}`).then((res) => res.data),
  getAll: (projectionTimeframe?: string, accountId?: number) => {
    const searchParams = new URLSearchParams()
    if (projectionTimeframe) searchParams.set('projection_timeframe', projectionTimeframe)
    if (accountId != null) searchParams.set('account_id', String(accountId))
    const queryString = searchParams.toString()
    return api.get<Bot[]>(`/bots/${queryString ? `?${queryString}` : ''}`).then((res) => res.data)
  },
  getById: (id: number) =>
    api.get<Bot>(`/bots/${id}`).then((res) => res.data),
  create: (bot: BotCreate) =>
    api.post<Bot>('/bots/', bot).then((res) => res.data),
  update: (id: number, bot: Partial<BotCreate>) =>
    api.put<Bot>(`/bots/${id}`, bot).then((res) => res.data),
  delete: (id: number) =>
    api.delete<{ message: string }>(`/bots/${id}`).then((res) => res.data),
  start: (id: number) =>
    api.post<{ message: string }>(`/bots/${id}/start`).then((res) => res.data),
  stop: (id: number) =>
    api.post<{ message: string }>(`/bots/${id}/stop`).then((res) => res.data),
  forceRun: (id: number) =>
    api.post<{ message: string; note: string }>(`/bots/${id}/force-run`).then((res) => res.data),
  clone: (id: number) =>
    api.post<Bot>(`/bots/${id}/clone`).then((res) => res.data),
  copyToAccount: (id: number, targetAccountId: number) =>
    api.post<Bot>(`/bots/${id}/copy-to-account?target_account_id=${targetAccountId}`).then((res) => res.data),
  linkBotToAccount: (id: number, targetAccountId: number, acknowledgeLiveRisk = false) =>
    api.post<Bot>(`/bots/${id}/link-to-account`, {
      target_account_id: targetAccountId,
      acknowledge_live_risk: acknowledgeLiveRisk,
    }).then((res) => res.data),
  syncBotToLinked: (
    id: number,
    opts: {
      targetBotId?: number
      targetAccountId?: number
      acknowledgeLiveRisk?: boolean
      scope?: BotSyncScope
    } = {},
  ) =>
    api.post<Bot & { synced_bot_ids?: number[] }>(`/bots/${id}/sync-to-linked`, {
      target_bot_id: opts.targetBotId ?? null,
      target_account_id: opts.targetAccountId ?? null,
      acknowledge_live_risk: opts.acknowledgeLiveRisk ?? false,
      ...(opts.scope !== undefined ? { scope: opts.scope } : {}),
    }).then((res) => res.data),
  getBotSyncPreview: (
    id: number,
    opts: { targetBotId?: number; scope?: BotSyncScope } = {},
  ) =>
    api.get<BotSyncPreview>(`/bots/${id}/sync-preview`, {
      params: {
        ...(opts.targetBotId != null ? { target_bot_id: opts.targetBotId } : {}),
        ...(opts.scope !== undefined ? { scope: opts.scope } : {}),
      },
    }).then((res) => res.data),
  unlinkBot: (id: number) =>
    api.post<Bot>(`/bots/${id}/unlink`).then((res) => res.data),
  getStats: (id: number) =>
    api.get<BotStats>(`/bots/${id}/stats`).then((res) => res.data),
  getLogs: (id: number, limit = 50, offset = 0, productId?: string, since?: string) => {
    const params = new URLSearchParams({
      limit: limit.toString(),
      offset: offset.toString(),
    });
    if (productId) params.append('product_id', productId);
    if (since) params.append('since', since);
    return api.get<BotLogEntry[]>(`/bots/${id}/logs?${params}`).then((res) => res.data);
  },
  getDecisionLogs: (id: number, limit = 50, offset = 0, productId?: string, since?: string) => {
    const params = new URLSearchParams({
      limit: limit.toString(),
      offset: offset.toString(),
    });
    if (productId) params.append('product_id', productId);
    if (since) params.append('since', since);
    return api.get<BotLogEntry[]>(`/bots/${id}/decision-logs?${params}`).then((res) => res.data);
  },
  getScannerLogs: (id: number, limit = 100, offset = 0, productId?: string, scanType?: string, decision?: string, since?: string) => {
    const params = new URLSearchParams({
      limit: limit.toString(),
      offset: offset.toString(),
    });
    if (productId) params.append('product_id', productId);
    if (scanType) params.append('scan_type', scanType);
    if (decision) params.append('decision', decision);
    if (since) params.append('since', since);
    return api.get<ScannerLogEntry[]>(`/bots/${id}/scanner-logs?${params}`).then((res) => res.data);
  },
  getIndicatorLogs: (id: number, limit = 50, offset = 0, productId?: string, phase?: string, conditionsMet?: boolean, since?: string) => {
    const params = new URLSearchParams({
      limit: limit.toString(),
      offset: offset.toString(),
    });
    if (productId) params.append('product_id', productId);
    if (phase) params.append('phase', phase);
    if (conditionsMet !== undefined) params.append('conditions_met', conditionsMet.toString());
    if (since) params.append('since', since);
    return api.get<IndicatorLogEntry[]>(`/bots/${id}/indicator-logs?${params}`).then((res) => res.data);
  },
  getScanTelemetry: (id: number) =>
    api.get<BotScanTelemetry | null>(`/bots/${id}/indicator-logs/scan-telemetry`).then((res) => res.data),
  // Cancel all positions for a bot
  cancelAllPositions: (id: number, confirm = true) =>
    api.post<{ cancelled_count: number; failed_count: number; errors: string[] }>(
      `/bots/${id}/cancel-all-positions`,
      null,
      { params: { confirm } }
    ).then((res) => res.data),
  // Sell all positions for a bot at market price
  sellAllPositions: (id: number, confirm = true) =>
    api.post<{ sold_count: number; failed_count: number; total_profit_quote: number; errors: string[] }>(
      `/bots/${id}/sell-all-positions`,
      null,
      { params: { confirm } }
    ).then((res) => res.data),
};


export const templatesApi = {
  getAll: () =>
    api.get<BotTemplate[]>('/templates').then((res) => res.data),
  getById: (id: number) =>
    api.get<BotTemplate>(`/templates/${id}`).then((res) => res.data),
  create: (template: BotTemplate) =>
    api.post<BotTemplate>('/templates', template).then((res) => res.data),
  update: (id: number, template: Partial<BotTemplate>) =>
    api.put<BotTemplate>(`/templates/${id}`, template).then((res) => res.data),
  delete: (id: number) =>
    api.delete<{ message: string }>(`/templates/${id}`).then((res) => res.data),
  seedDefaults: () =>
    api.post<{ message: string; templates: string[] }>('/templates/seed-defaults').then((res) => res.data),
};


// Auto-Buy BTC Settings
export interface AutoBuySettings {
  enabled: boolean;
  check_interval_minutes: number;
  order_type: string;  // "market" or "limit"
  usd_enabled: boolean;
  usd_min: number;
  usdc_enabled: boolean;
  usdc_min: number;
  usdt_enabled: boolean;
  usdt_min: number;
}

export interface AutoBuySettingsUpdate {
  enabled?: boolean;
  check_interval_minutes?: number;
  order_type?: string;
  usd_enabled?: boolean;
  usd_min?: number;
  usdc_enabled?: boolean;
  usdc_min?: number;
  usdt_enabled?: boolean;
  usdt_min?: number;
}

export const autoBuyApi = {
  getSettings: (accountId: number) =>
    api.get<AutoBuySettings>(`/accounts/${accountId}/auto-buy-settings`).then((res) => res.data),
  updateSettings: (accountId: number, settings: AutoBuySettingsUpdate) =>
    api.put<AutoBuySettings>(`/accounts/${accountId}/auto-buy-settings`, settings).then((res) => res.data),
};


// Portfolio Rebalancing
export interface RebalanceSettings {
  enabled: boolean;
  target_usd_pct: number;
  target_btc_pct: number;
  target_eth_pct: number;
  target_usdc_pct: number;
  target_usdt_pct: number;
  drift_threshold_pct: number;
  // Asymmetric limits (null = use drift_threshold_pct). *_effective are what the monitor applies.
  drift_over_pct?: number | null;
  drift_under_pct?: number | null;
  drift_over_effective?: number;
  drift_under_effective?: number;
  // Request-only: clear an override back to NULL (use drift_threshold_pct). Not returned by the API.
  clear_drift_over_pct?: boolean;
  clear_drift_under_pct?: boolean;
  check_interval_minutes: number;
  min_trade_pct: number;
  min_balance_usd: number;
  min_balance_btc: number;
  min_balance_eth: number;
  min_balance_usdc: number;
  min_balance_usdt: number;
}

export interface RebalanceStatus {
  account_id: number;
  current_usd_pct: number;
  current_btc_pct: number;
  current_eth_pct: number;
  current_usdc_pct: number;
  current_usdt_pct: number;
  total_value_usd: number;
  target_usd_pct: number;
  target_btc_pct: number;
  target_eth_pct: number;
  target_usdc_pct: number;
  target_usdt_pct: number;
  rebalance_enabled: boolean;
  min_balance_usd: number;
  min_balance_btc: number;
  min_balance_eth: number;
  min_balance_usdc: number;
  min_balance_usdt: number;
  reserve_value_usd: number;    // Sum of all reserves converted to USD
  deployable_value_usd: number; // total_value_usd minus reserve_value_usd
  reserve_usd_pct: number;      // USD reserve as % of total portfolio
  reserve_btc_pct: number;      // BTC reserve as % of total portfolio
  reserve_eth_pct: number;      // ETH reserve as % of total portfolio
  reserve_usdc_pct: number;     // USDC reserve as % of total portfolio
  reserve_usdt_pct: number;     // USDT reserve as % of total portfolio
}

export const rebalanceApi = {
  getSettings: (accountId: number) =>
    api.get<RebalanceSettings>(`/accounts/${accountId}/rebalance-settings`).then((res) => res.data),
  updateSettings: (accountId: number, settings: Partial<RebalanceSettings>) =>
    api.put<RebalanceSettings>(`/accounts/${accountId}/rebalance-settings`, settings).then((res) => res.data),
  getStatus: (accountId: number) =>
    api.get<RebalanceStatus>(`/accounts/${accountId}/rebalance-status`).then((res) => res.data),
};


export const botValidationApi = {
  /**
   * Returns the largest minimum order size (in quote currency) among the
   * selected product IDs. Used to power the soft ceiling preview in the
   * DCA budget form.
   */
  getWorstCaseMinimum: (productIds: string[]) =>
    api.post<{ max_min_quote: number }>('/bots/get-worst-case-minimum', {
      product_ids: productIds,
      strategy_config: {},
    }).then((res) => res.data),

  /**
   * Backend-resolved per-safety-order condition preview (inherited sets
   * included). The frontend never duplicates inheritance/eval logic — it
   * only renders this response. The backend lane owns the endpoint; until
   * it exists callers must treat failure as "no preview" (hide, don't err).
   */
  getSoConditionPreview: (
    strategy_config: Record<string, unknown>,
    product_ids: string[] = [],
  ) =>
    api.post<SoConditionPreviewResponse>('/bots/so-condition-preview', {
      strategy_config,
      product_ids,
    }).then((res) => res.data),
};

// ---------------------------------------------------------------------------
// Per-safety-order condition preview (backend-resolved; render-only)
// ---------------------------------------------------------------------------

export interface SoPreviewFill {
  label: string;
  [key: string]: unknown;
}

export interface SoPreviewOrder {
  order_number: number;
  source: 'global' | 'custom' | 'escalated' | 'grace' | string;
  summary: string;
  inherited: boolean;
  fills: SoPreviewFill[];
}

export interface SoConditionPreviewResponse {
  orders: SoPreviewOrder[];
}

/** A validate-config warning mapped to one per-order row by order number. */
export interface SoServerWarning {
  code: string;
  order_number?: number;
  message: string;
  [key: string]: unknown;
}


// ---------------------------------------------------------------------------
// Backtesting — replay a strategy config over historical candles (Strategy Preview)
// ---------------------------------------------------------------------------

export interface BacktestResult {
  total_return_pct: number;
  total_profit_quote: number;
  num_trades: number;
  num_wins: number;
  num_losses: number;
  win_rate: number;
  max_drawdown_pct: number;
  avg_trade_profit: number;
  avg_trade_duration_bars: number;
  profit_factor: number;
  final_capital?: number;
  initial_capital?: number;
  trades?: { trade_type: string }[];
  positions?: {
    profit_pct: number;
    entry_price?: number;
    exit_price?: number;
    profit_quote?: number;
    opened_at?: number;
    closed_at?: number;
  }[];
}

export interface BacktestRequest {
  strategy_type: string;
  strategy_config: Record<string, unknown>;
  product_id: string;
  start_ts: number;  // unix seconds
  end_ts: number;    // unix seconds
  granularity?: string;
  initial_capital?: number;
  fee_pct?: number;
  account_id?: number;
}

export interface BullFlagPerpsBacktestRequest {
  product_id: string;
  start_ts: number;  // unix seconds
  end_ts: number;    // unix seconds
  granularity?: string;
  initial_capital?: number;
  leverage?: number;       // 1–10
  fee_pct?: number;
  maintenance_margin_pct?: number;
  strategy_config?: Record<string, unknown>;
  account_id?: number;
}

export const backtestingApi = {
  run: (req: BacktestRequest) =>
    api.post<{ status: string; result?: BacktestResult; error?: string }>(
      '/backtesting/run', req,
    ).then((res) => res.data),
  runBullFlagPerps: (req: BullFlagPerpsBacktestRequest) =>
    api.post<{ status: string; result?: BacktestResult; error?: string }>(
      '/backtesting/run-bull-flag-perps', req,
    ).then((res) => res.data),
};
