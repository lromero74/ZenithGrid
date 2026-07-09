import axios from 'axios';
import type {
  Position,
  Trade,
  Signal,
  MarketData,
  DashboardStats,
  Settings,
  Balances,
  AggregateValue,
  Bot,
  BotCreate,
  BotStats,
  StrategyConfig,
  StrategyDefinition,
  OrderHistory,
  AIBotLog,
  AIOpinionLog,
} from '../types';
import type { CompletedStats, RealizedPnL } from '../pages/positions/components/OverallStatsPanel';

export const api = axios.create({
  baseURL: '/api',
  timeout: 45000,
});

// Token refresh mutex — prevents multiple concurrent refresh attempts
let isRefreshing = false;
let refreshSubscribers: ((token: string | null) => void)[] = [];

function subscribeToRefresh(callback: (token: string | null) => void) {
  // Cap subscribers to prevent unbounded growth during concurrent 401s
  if (refreshSubscribers.length >= 50) {
    const oldest = refreshSubscribers.shift();
    oldest?.(null);
  }
  refreshSubscribers.push(callback);
}

function onRefreshComplete(token: string | null) {
  refreshSubscribers.forEach((cb) => cb(token));
  refreshSubscribers = [];
}

function forceLogout() {
  localStorage.removeItem('auth_access_token');
  localStorage.removeItem('auth_refresh_token');
  localStorage.removeItem('auth_token_expiry');
  localStorage.removeItem('auth_user');
  window.dispatchEvent(new Event('auth-logout'));
}

/**
 * Attempt to refresh the access token using the stored refresh token.
 * Returns the new access token on success, null on failure.
 * Exported for use by non-axios callers (e.g. WebSocket connection logic).
 */
export async function tryRefreshToken(): Promise<string | null> {
  const refreshToken = localStorage.getItem('auth_refresh_token');
  if (!refreshToken) return null;

  try {
    const response = await fetch('/api/auth/refresh', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ refresh_token: refreshToken }),
    });
    if (!response.ok) return null;

    const data = await response.json();
    const expiryTime = Date.now() + data.expires_in * 1000;
    localStorage.setItem('auth_access_token', data.access_token);
    localStorage.setItem('auth_refresh_token', data.refresh_token);
    localStorage.setItem('auth_token_expiry', expiryTime.toString());
    localStorage.setItem('auth_user', JSON.stringify(data.user));
    return data.access_token;
  } catch {
    return null;
  }
}

// Add request interceptor to attach auth token to all requests
api.interceptors.request.use(
  (config) => {
    const token = localStorage.getItem('auth_access_token');
    if (token) {
      config.headers.Authorization = `Bearer ${token}`;
    }
    return config;
  },
  (error) => Promise.reject(error)
);

// Add response interceptor: on 401, try token refresh before logging out
api.interceptors.response.use(
  (response) => response,
  async (error) => {
    const originalRequest = error.config;

    // Only handle 401, and don't retry if already retried or if this IS the refresh request
    if (error.response?.status === 401 && !originalRequest._retry && !originalRequest.url?.includes('/auth/refresh')) {
      originalRequest._retry = true;

      if (isRefreshing) {
        // Another request is already refreshing — wait for it
        return new Promise((resolve, reject) => {
          subscribeToRefresh((token) => {
            if (token) {
              originalRequest.headers.Authorization = `Bearer ${token}`;
              resolve(api(originalRequest));
            } else {
              reject(error);
            }
          });
        });
      }

      isRefreshing = true;
      const newToken = await tryRefreshToken();
      isRefreshing = false;
      onRefreshComplete(newToken);

      if (newToken) {
        originalRequest.headers.Authorization = `Bearer ${newToken}`;
        return api(originalRequest);
      }

      // Refresh failed — now logout
      forceLogout();
    }

    return Promise.reject(error);
  }
);

/**
 * Authenticated fetch wrapper - adds Authorization header from localStorage.
 * Use this instead of raw fetch() for any protected API endpoint.
 * On 401, attempts a token refresh before dispatching logout.
 */
export async function authFetch(url: string, options: RequestInit = {}): Promise<Response> {
  const token = localStorage.getItem('auth_access_token');
  const headers: Record<string, string> = {};
  if (token) headers['Authorization'] = `Bearer ${token}`;
  const response = await fetch(url, {
    ...options,
    headers: {
      ...headers,
      ...(options.headers as Record<string, string> || {}),
    },
  });

  if (response.status === 401 && !url.includes('/auth/refresh')) {
    // Use the same mutex as the axios interceptor
    if (isRefreshing) {
      return new Promise<Response>((resolve, reject) => {
        subscribeToRefresh((token) => {
          if (token) {
            resolve(fetch(url, {
              ...options,
              headers: {
                ...(options.headers as Record<string, string> || {}),
                'Authorization': `Bearer ${token}`,
              },
            }));
          } else {
            reject(new Error('Token refresh failed'));
          }
        });
      });
    }

    isRefreshing = true;
    const newToken = await tryRefreshToken();
    isRefreshing = false;
    onRefreshComplete(newToken);

    if (newToken) {
      return fetch(url, {
        ...options,
        headers: {
          ...(options.headers as Record<string, string> || {}),
          'Authorization': `Bearer ${newToken}`,
        },
      });
    }
    // Refresh failed — logout
    forceLogout();
  }

  return response;
}

export const dashboardApi = {
  getStats: () => api.get<DashboardStats>('/dashboard').then((res) => res.data),
};

export interface UpdatePositionSettingsRequest {
  take_profit_percentage?: number;
  max_safety_orders?: number;
  trailing_take_profit?: boolean;
  trailing_tp_deviation?: number;
  stop_loss_enabled?: boolean;
  stop_loss_percentage?: number;
}

export const positionsApi = {
  getAll: (status?: string, limit = 500, accountId?: number) =>
    api.get<Position[]>('/positions/', {
      params: { status, limit, ...(accountId != null ? { account_id: accountId } : {}) }
    }).then((res) => res.data),
  // Per-deal execution mode: "market" | "post_only_limit" | null (clears override)
  setExecutionMode: (id: number, mode: string | null) =>
    api.post(`/positions/${id}/execution-mode`, { mode }).then((res) => res.data),
  getById: (id: number) =>
    api.get<Position>(`/positions/${id}`).then((res) => res.data),
  getTrades: (id: number) =>
    api.get<Trade[]>(`/positions/${id}/trades`).then((res) => res.data),
  getAILogs: (id: number, includeBeforeOpen = true) =>
    api.get<AIBotLog[]>(`/positions/${id}/ai-logs`, { params: { include_before_open: includeBeforeOpen } }).then((res) => res.data),
  getAIOpinion: (id: number) =>
    api.get<AIOpinionLog | null>(`/positions/${id}/ai-opinion`).then((res) => res.data),
  getAIOpinions: (ids: number[]) => {
    const params = new URLSearchParams()
    ids.forEach((id) => params.append('position_ids', String(id)))
    return api.get<Record<number, AIOpinionLog | null>>('/positions/ai-opinions', { params })
      .then((res) => res.data)
  },
  close: (id: number, skipSlippageGuard = false) =>
    api.post<{
      message?: string; profit_quote?: number; profit_percentage?: number;
      slippage_warning?: string; requires_confirmation?: boolean;
    }>(`/positions/${id}/force-close`, null, {
      params: skipSlippageGuard ? { skip_slippage_guard: true } : undefined,
    }).then((res) => res.data),
  addFunds: (id: number, btcAmount: number) =>
    api.post<{ message: string; trade_id: number; price: number; eth_acquired: number }>(`/positions/${id}/add-funds`, { btc_amount: btcAmount })
      .then((res) => res.data),
  updateSettings: (id: number, settings: UpdatePositionSettingsRequest) =>
    api.patch<{ message: string; updated_fields: string[]; new_config: Record<string, unknown>; budget_resized?: boolean; old_budget?: number; new_budget?: number }>(`/positions/${id}/settings`, settings)
      .then((res) => res.data),
  getCompletedStats: (accountId?: number) =>
    api.get<{
      total_profit_btc: number;
      total_profit_usd: number;
      win_rate: number;
      total_trades: number;
      winning_trades: number;
      losing_trades: number;
      average_profit_usd: number;
    }>('/positions/completed/stats', { params: accountId ? { account_id: accountId } : {} }).then((res) => res.data),
  resizeBudget: (id: number) =>
    api.post<{ message: string; position_id: number; old_max: number; new_max: number; quote_currency: string }>(
      `/positions/${id}/resize-budget`
    ).then((res) => res.data),
  resizeAllBudgets: (accountId?: number) =>
    api.post<{ message: string; updated_count: number; total_count: number; results: { id: number; pair: string; old_max: number; new_max: number; skipped?: string }[] }>(
      '/positions/resize-all-budgets', null, { params: accountId ? { account_id: accountId } : {} }
    ).then((res) => res.data),
  getRealizedPnL: (accountId?: number) =>
    api.get<{
      daily_profit_btc: number;
      daily_profit_usd: number;
      daily_profit_by_quote: Record<string, number>;
      yesterday_profit_btc: number;
      yesterday_profit_usd: number;
      yesterday_profit_by_quote: Record<string, number>;
      last_week_profit_btc: number;
      last_week_profit_usd: number;
      last_week_profit_by_quote: Record<string, number>;
      last_month_profit_btc: number;
      last_month_profit_usd: number;
      last_month_profit_by_quote: Record<string, number>;
      last_quarter_profit_btc: number;
      last_quarter_profit_usd: number;
      last_quarter_profit_by_quote: Record<string, number>;
      last_year_profit_btc: number;
      last_year_profit_usd: number;
      last_year_profit_by_quote: Record<string, number>;
      wtd_profit_btc: number;
      wtd_profit_usd: number;
      wtd_profit_by_quote: Record<string, number>;
      mtd_profit_btc: number;
      mtd_profit_usd: number;
      mtd_profit_by_quote: Record<string, number>;
      qtd_profit_btc: number;
      qtd_profit_usd: number;
      qtd_profit_by_quote: Record<string, number>;
      ytd_profit_btc: number;
      ytd_profit_usd: number;
      ytd_profit_by_quote: Record<string, number>;
      alltime_profit_btc: number;
      alltime_profit_usd: number;
      alltime_profit_by_quote: Record<string, number>;
    }>('/positions/realized-pnl', { params: accountId ? { account_id: accountId } : {} }).then((res) => res.data),
  getPageSummary: (accountId: number) =>
    api.get<{
      completed_stats: CompletedStats;
      realized_pnl: RealizedPnL;
      balances: Balances;
    }>('/positions/page-summary', { params: { account_id: accountId } }).then((res) => res.data),

  panicSellSendMfa: () =>
    api.post<{ method: 'totp' | 'email' | 'none'; masked_email?: string }>(
      '/positions/panic-sell-send-mfa',
    ).then((res) => res.data),

  panicSell: (request: {
    account_id: number
    action: 'cancel' | 'sell'
    target_currency?: 'USD' | 'USDC' | 'USDT' | 'BTC' | 'ETH'
    stop_bots?: boolean
    stop_portfolio_rebalancer?: boolean
    stop_bot_rebalancer?: boolean
    stop_auto_buy?: boolean
    zero_min_balances?: boolean
    mfa_code?: string
    confirm: boolean
  }) =>
    api.post<{ task_id: string; message: string; status_url: string }>(
      '/positions/panic-sell',
      request,
    ).then((res) => res.data),

  panicSellStatus: (taskId: string) =>
    api.get<{
      task_id: string
      status: 'running' | 'completed' | 'failed'
      phase: string
      message: string
      bots_stopped: number
      positions_total: number
      positions_current: number
      positions_acted: number
      positions_failed: number
      portfolio_rebalancer_stopped: boolean
      bot_rebalancer_groups_stopped: number
      auto_buy_stopped: boolean
      min_balances_zeroed: boolean
      conversion_task_id: string | null
      conversion_status_url: string | null
      progress_pct: number
      errors: string[]
      started_at: string
      completed_at: string | null
    }>(`/positions/panic-sell-status/${taskId}`).then((res) => res.data),
};

export const tradesApi = {
  getAll: (limit = 100) =>
    api.get<Trade[]>('/trades', { params: { limit } }).then((res) => res.data),
};

export const signalsApi = {
  getAll: (limit = 100) =>
    api.get<Signal[]>('/signals', { params: { limit } }).then((res) => res.data),
};

export const marketDataApi = {
  getRecent: (hours = 24) =>
    api.get<MarketData[]>('/market-data', { params: { hours } }).then((res) => res.data),
  getCoins: () =>
    api.get<{ coins: { symbol: string; markets: string[]; product_ids: string[] }[]; count: number }>('/coins').then((res) => res.data),
  getPrice: (productId: string) =>
    authFetch(`/api/market/${productId.toLowerCase()}-price`)
      .then((response) => {
        if (!response.ok) {
          throw new Error(`Failed to fetch ${productId} price`)
        }
        return response.json()
      }),
};

export const settingsApi = {
  get: (key?: string) => {
    if (key) {
      // Get individual setting by key
      return api.get<{ key: string; value: string; value_type: string; description: string; updated_at: string }>(`/settings/${key}`).then((res) => res.data);
    }
    // Get all app settings (legacy)
    return api.get<Settings>('/settings').then((res) => res.data);
  },
  update: (keyOrSettings: string | Partial<Settings>, value?: string) => {
    if (typeof keyOrSettings === 'string' && value !== undefined) {
      // Update individual setting by key
      return api.put<{ message: string; key: string; value: string; updated_at: string }>(`/settings/${keyOrSettings}?value=${encodeURIComponent(value)}`).then((res) => res.data);
    }
    // Update app settings (legacy)
    return api.post<{ message: string }>('/settings', keyOrSettings).then((res) => res.data);
  },
};

export const monitorApi = {
  start: () => api.post<{ message: string }>('/monitor/start').then((res) => res.data),
  stop: () => api.post<{ message: string }>('/monitor/stop').then((res) => res.data),
};

export interface FeeSummary {
  available: boolean
  reason?: string
  volume_30d?: number
  fees_30d?: number
  tier?: string | null
  maker_rate?: number
  taker_rate?: number
}

export const accountApi = {
  getFeeSummary: (accountId: number) =>
    api.get<FeeSummary>(`/accounts/${accountId}/fee-summary`).then((res) => res.data),
  getBalances: (accountId?: number) => {
    const params = accountId ? { account_id: accountId } : {}
    return api.get<Balances>('/account/balances', { params }).then((res) => res.data)
  },
  getAggregateValue: (accountId?: number) => {
    // Scope to a specific account so multi-account users get that account's
    // budget buckets rather than the default first-CEX account's.
    const params = accountId ? { account_id: accountId } : {}
    return api.get<AggregateValue>('/account/aggregate-value', { params }).then((res) => res.data)
  },
  // Sell entire portfolio to BTC or USD (sells balances, not positions)
  sellPortfolioToBase: (targetCurrency: 'BTC' | 'USD', confirm = true, accountId?: number) =>
    api.post<{
      task_id: string;
      message: string;
      status_url: string;
    }>('/account/sell-portfolio-to-base', null, {
      params: { target_currency: targetCurrency, confirm, account_id: accountId }
    }).then((res) => res.data),

  getConversionStatus: (taskId: string) =>
    api.get<{
      task_id: string;
      status: 'running' | 'completed' | 'failed';
      total: number;
      current: number;
      progress_pct: number;
      sold_count: number;
      failed_count: number;
      errors: string[];
      message: string;
      started_at: string;
      completed_at?: string;
    }>(`/account/conversion-status/${taskId}`).then((res) => res.data),

  // Reset trade history — flushes all positions, trades, signals, order
  // history, AI opinion logs, and account value snapshots for one account.
  // Bots, blacklisted coins, and account settings are preserved.
  resetTradeHistory: (accountId: number, mfaCode?: string) =>
    api.post<{
      message: string;
      deleted: {
        positions: number;
        trades: number;
        signals: number;
        pending_orders: number;
        order_history: number;
        ai_opinion_log: number;
        account_value_snapshots: number;
      };
      bots_preserved: number;
    }>(`/accounts/${accountId}/reset-trade-history`, {
      mfa_code: mfaCode,
      confirm: true,
    }).then((res) => res.data),
};

export const statusApi = {
  get: () =>
    api.get<{ api_connected: boolean; monitor: unknown; timestamp: string }>('/status')
      .then((res) => res.data),
};

export interface BotLogEntry {
  id: number;
  timestamp: string;
  log_type?: string;
  product_id?: string | null;
  current_price: number | null;
  decision?: string | null;
  confidence?: number | null;
  phase?: string | null;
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
  conditions_met: boolean;
  conditions_detail: IndicatorConditionDetail[];
  indicators_snapshot: Record<string, unknown> | null;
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

export interface PaginatedResponse<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
}

export const orderHistoryApi = {
  getAll: (botId?: number, accountId?: number, status?: string, limit = 100, offset = 0) => {
    const params: Record<string, string | number> = { limit, offset };
    if (botId !== undefined) params.bot_id = botId;
    if (accountId !== undefined) params.account_id = accountId;
    if (status) params.status = status;
    return api.get<OrderHistory[]>('/order-history/', { params }).then((res) => res.data);
  },
  getFailed: (botId?: number, accountId?: number, limit = 50) => {
    const params: Record<string, number> = { limit };
    if (botId !== undefined) params.bot_id = botId;
    if (accountId !== undefined) params.account_id = accountId;
    return api.get<OrderHistory[]>('/order-history/failed', { params }).then((res) => res.data);
  },
  getFailedPaginated: (page = 1, pageSize = 25, botId?: number, accountId?: number) => {
    const params: Record<string, number> = { page, page_size: pageSize };
    if (botId !== undefined) params.bot_id = botId;
    if (accountId !== undefined) params.account_id = accountId;
    return api.get<PaginatedResponse<OrderHistory>>('/order-history/failed/paginated', { params }).then((res) => res.data);
  },
  getStats: (botId?: number, accountId?: number) => {
    const params: Record<string, number> = {};
    if (botId !== undefined) params.bot_id = botId;
    if (accountId !== undefined) params.account_id = accountId;
    return api.get<{
      total_orders: number;
      successful_orders: number;
      failed_orders: number;
      canceled_orders: number;
      success_rate: number;
      failure_rate: number;
    }>('/order-history/stats', {
      params: Object.keys(params).length > 0 ? params : undefined
    }).then((res) => res.data);
  },
};

export interface BlacklistEntry {
  id: number;
  symbol: string;
  reason: string | null;
  created_at: string;
  user_override_category?: string | null;
}

export interface UserOverrideResponse {
  symbol: string;
  category: string;
  reason: string | null;
}

export interface CategorySettings {
  allowed_categories: string[];
  all_categories: string[];
}

export const blacklistApi = {
  getAll: (accountId?: number) =>
    api.get<BlacklistEntry[]>('/blacklist/', { params: accountId ? { account_id: accountId } : undefined }).then((res) => res.data),
  add: (symbol: string, reason?: string) =>
    api.post<BlacklistEntry>('/blacklist/single', { symbol, reason }).then((res) => res.data),
  addBulk: (symbols: string[], reason?: string) =>
    api.post<BlacklistEntry[]>('/blacklist/', { symbols, reason }).then((res) => res.data),
  remove: (symbol: string) =>
    api.delete<{ message: string }>(`/blacklist/${symbol}`).then((res) => res.data),
  updateReason: (symbol: string, reason: string | null) =>
    api.put<BlacklistEntry>(`/blacklist/${symbol}`, { reason }).then((res) => res.data),
  check: (symbol: string) =>
    api.get<{ symbol: string; is_blacklisted: boolean; reason: string | null }>(`/blacklist/check/${symbol}`).then((res) => res.data),
  // Category trading settings
  getCategories: () =>
    api.get<CategorySettings>('/blacklist/categories').then((res) => res.data),
  updateCategories: (allowedCategories: string[]) =>
    api.put<CategorySettings>('/blacklist/categories', { allowed_categories: allowedCategories }).then((res) => res.data),
  // AI review (uses longer timeout as it processes 300+ coins in batches)
  triggerAIReview: () =>
    api.post<{ status: string; categories: Record<string, number> }>('/blacklist/ai-review', {}, { timeout: 180000 }).then((res) => res.data),
  // AI provider settings for coin review
  getAIProvider: () =>
    api.get<AIProviderSettings>('/blacklist/ai-provider').then((res) => res.data),
  updateAIProvider: (provider: string) =>
    api.put<AIProviderSettings>('/blacklist/ai-provider', { provider }).then((res) => res.data),
  // Per-user category overrides
  getOverrides: () =>
    api.get<UserOverrideResponse[]>('/blacklist/overrides/').then((res) => res.data),
  setOverride: (symbol: string, category: string, reason?: string) =>
    api.put<UserOverrideResponse>(`/blacklist/overrides/${symbol}`, { category, reason }).then((res) => res.data),
  removeOverride: (symbol: string) =>
    api.delete<{ message: string }>(`/blacklist/overrides/${symbol}`).then((res) => res.data),
};

export interface AIProviderSettings {
  provider: string;
  available_providers: string[];
}

// AI Provider Credentials
export interface AIProviderStatus {
  provider: string;
  name: string;
  billing_url: string | null;
  has_user_key: boolean;
  has_system_key: boolean;
  is_active: boolean;
  free_tier: string | null;
  key_preview?: string | null;
}

export interface AICredentialCreate {
  provider: string;
  api_key: string;
}

export const aiCredentialsApi = {
  getStatus: () =>
    api.get<AIProviderStatus[]>('/ai-credentials/status').then((res) => res.data),
  save: (provider: string, apiKey: string) =>
    api.post<{ message: string; provider: string }>('/ai-credentials', { provider, api_key: apiKey }).then((res) => res.data),
  delete: (provider: string) =>
    api.delete<{ message: string }>(`/ai-credentials/${provider}`).then((res) => res.data),
};

// AI Cost Summary (Phase F)
export interface AIModelCostRow {
  provider: string;
  model_used: string;
  calls: number;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
}

export interface AIProviderCostRow {
  provider: string;
  calls: number;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
}

export interface AICostSummary {
  days: number;
  total_calls: number;
  total_input_tokens: number;
  total_output_tokens: number;
  total_cost_usd: number;
  by_model: AIModelCostRow[];
  by_provider: AIProviderCostRow[];
}

export const aiCostApi = {
  getSummary: (days = 7) =>
    api.get<AICostSummary>(`/ai/cost-summary?days=${days}`).then((res) => res.data),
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

// Dust Sweep
export interface DustPosition {
  coin: string;
  amount: number;
  usd_value: number;
}

export interface DustSweepSettings {
  enabled: boolean;
  threshold_usd: number;
  last_sweep_at: string | null;
  dust_positions: DustPosition[];
}

export interface DustSweepResult {
  swept: number;
  failed: number;
  details: {
    coin: string;
    amount: number;
    usd_value: number;
    target_currency: string;
    order_id: string;
  }[];
  errors: {
    coin: string;
    amount: number;
    usd_value: number;
    error: string;
  }[];
}

export const dustApi = {
  getSettings: (accountId: number) =>
    api.get<DustSweepSettings>(`/accounts/${accountId}/dust-sweep-settings`).then((res) => res.data),
  updateSettings: (accountId: number, settings: { enabled?: boolean; threshold_usd?: number }) =>
    api.put(`/accounts/${accountId}/dust-sweep-settings`, settings).then((res) => res.data),
  sweep: (accountId: number) =>
    api.post<DustSweepResult>(`/accounts/${accountId}/dust-sweep`).then((res) => res.data),
};

interface AccountValueSnapshot {
  date: string
  timestamp: string
  total_value_btc: number
  total_value_usd: number
}

export interface ActivityItem {
  date: string
  line: 'btc' | 'usd'
  category: 'trade_win' | 'trade_loss' | 'deposit' | 'withdrawal'
  amount: number
  count: number
}

export const accountValueApi = {
  getHistory: (days: number, includePaperTrading: boolean, accountId?: number) =>
    api.get<AccountValueSnapshot[]>('/account-value/history', {
      params: {
        days,
        include_paper_trading: includePaperTrading,
        account_id: accountId
      }
    }).then((res) => res.data),
  getLatest: (includePaperTrading: boolean) =>
    api.get<AccountValueSnapshot>('/account-value/latest', {
      params: { include_paper_trading: includePaperTrading }
    }).then((res) => res.data),
  getActivity: (days: number, includePaperTrading: boolean, accountId?: number) =>
    api.get<ActivityItem[]>('/account-value/activity', {
      params: {
        days,
        include_paper_trading: includePaperTrading,
        account_id: accountId
      }
    }).then((res) => res.data),
};

export interface AccountValueSummary {
  account_id: number
  account_name?: string
  total_usd_value: number
  total_btc_value: number
  btc_usd_price: number
  as_of: string
  is_stale: boolean
  is_refreshing: boolean
}

export const accountValueSummaryApi = {
  get: (accountId: number, forceFresh = false) =>
    api.get<AccountValueSummary>(`/accounts/${accountId}/account-value-summary`, {
      params: forceFresh ? { force_fresh: true } : {},
    }).then((res) => res.data),
};

// Speculative bucket snapshot — see PRP high-risk-doubling-preset §Task D3.
// Scoped to account; cost-basis accounting (winners do not expand headroom).
export interface SpeculativeBucketWarning {
  code: string
  message: string
}

export interface SpeculativeBucketInfo {
  bucket_pct: number
  bucket_usd: number
  deployed_cost_basis_usd: number
  available_usd: number
  active_bot_count: number
  open_position_count: number
  max_concurrent_slots: number
  per_slot_budget_usd: number
  warnings: SpeculativeBucketWarning[]
}

export const speculativeBucketApi = {
  get: (accountId: number) =>
    api.get<SpeculativeBucketInfo>(`/accounts/${accountId}/speculative-bucket`)
      .then((res) => res.data),
  dismissCalibrationAlert: (accountId: number, dismissToken: string) =>
    api.post<{ dismissed: boolean }>(
      `/accounts/${accountId}/speculative-calibration/dismiss`,
      null,
      { params: { dismiss_token: dismissToken } },
    ).then((res) => res.data),
  applyWeightsProposal: (accountId: number, applyToken: string, proposalId: number) =>
    api.post<{ applied: boolean; weights: Record<string, number>; proposal_id: number }>(
      `/accounts/${accountId}/speculative-weights/apply-proposal`,
      null,
      { params: { apply_token: applyToken, proposal_id: proposalId } },
    ).then((res) => res.data),
  listWeightsProposals: (accountId: number) =>
    api.get<SpeculativeWeightsProposal[]>(
      `/accounts/${accountId}/speculative-weights/proposals`,
    ).then((res) => res.data),
};

export interface SpeculativeWeightsProposal {
  id: number
  status: 'pending' | 'applied' | 'rejected' | 'superseded' | 'reverted'
  algorithm: string
  sample_size: number
  overall_win_rate_pct: number
  divergence_pp: number | null
  baseline_weights: Record<string, number>
  proposed_weights: Record<string, number>
  created_at: string | null
  decided_at: string | null
  reason: string | null
}

// Reports & Goals
import type {
  RecipientEntry, ReportGoal, ReportSchedule, ReportSummary,
  ScheduleType, PeriodWindow, LookbackUnit, GoalTrendData,
  ExpenseItem,
} from '../types'

export interface ReportAIProviderOption {
  value: string
  label: string
  configured: boolean
}

export interface ScheduleCreatePayload {
  name: string
  schedule_type: ScheduleType
  schedule_days?: number[] | null
  quarter_start_month?: number | null
  period_window: PeriodWindow
  lookback_value?: number | null
  lookback_unit?: LookbackUnit | null
  force_standard_days?: number[] | null
  account_id?: number | null
  recipients: RecipientEntry[]
  ai_provider?: string | null
  goal_ids: number[]
  is_enabled?: boolean
}

export const reportsApi = {
  // Goals
  getGoals: (accountId?: number) =>
    api.get<ReportGoal[]>('/reports/goals', {
      params: accountId ? { account_id: accountId } : {}
    }).then(r => r.data),
  createGoal: (data: Omit<ReportGoal, 'id' | 'start_date' | 'target_date' | 'is_active' | 'achieved_at' | 'created_at'>) =>
    api.post<ReportGoal>('/reports/goals', data).then(r => r.data),
  updateGoal: (id: number, data: Partial<ReportGoal>) =>
    api.put<ReportGoal>(`/reports/goals/${id}`, data).then(r => r.data),
  deleteGoal: (id: number) => api.delete(`/reports/goals/${id}`).then(r => r.data),
  getGoalTrend: (goalId: number, fromDate?: string, toDate?: string) => {
    const params: Record<string, string> = {}
    if (fromDate) params.from_date = fromDate
    if (toDate) params.to_date = toDate
    return api.get<GoalTrendData>(`/reports/goals/${goalId}/trend`, { params }).then(r => r.data)
  },

  // Expense Items
  getExpenseItems: (goalId: number) =>
    api.get<{ items: ExpenseItem[]; coverage_summary: Record<string, unknown> }>(`/reports/goals/${goalId}/expenses`).then(r => r.data),
  createExpenseItem: (goalId: number, data: Omit<ExpenseItem, 'id' | 'goal_id' | 'is_active' | 'normalized_amount' | 'created_at'>) =>
    api.post<ExpenseItem>(`/reports/goals/${goalId}/expenses`, data).then(r => r.data),
  updateExpenseItem: (goalId: number, itemId: number, data: Partial<ExpenseItem>) =>
    api.put<ExpenseItem>(`/reports/goals/${goalId}/expenses/${itemId}`, data).then(r => r.data),
  deleteExpenseItem: (goalId: number, itemId: number) =>
    api.delete(`/reports/goals/${goalId}/expenses/${itemId}`).then(r => r.data),
  reorderExpenseItems: (goalId: number, itemIds: number[]) =>
    api.put(`/reports/goals/${goalId}/expenses/reorder`, { item_ids: itemIds }).then(r => r.data),
  getExpenseCategories: () =>
    api.get<string[]>('/reports/expense-categories').then(r => r.data),

  // Schedules
  getReportAIProviders: () =>
    api.get<{ providers: ReportAIProviderOption[] }>('/reports/ai-providers').then(r => r.data.providers),
  getSchedules: (accountId?: number) =>
    api.get<ReportSchedule[]>('/reports/schedules', {
      params: accountId ? { account_id: accountId } : {}
    }).then(r => r.data),
  createSchedule: (data: ScheduleCreatePayload) =>
    api.post<ReportSchedule>('/reports/schedules', data).then(r => r.data),
  updateSchedule: (id: number, data: Record<string, unknown>) =>
    api.put<ReportSchedule>(`/reports/schedules/${id}`, data).then(r => r.data),
  deleteSchedule: (id: number) => api.delete(`/reports/schedules/${id}`).then(r => r.data),

  // Reports
  getHistory: (limit: number = 20, offset: number = 0, scheduleId?: number, accountId?: number) =>
    api.get<{ total: number; reports: ReportSummary[] }>('/reports/history', {
      params: {
        limit, offset,
        ...(scheduleId ? { schedule_id: scheduleId } : {}),
        ...(accountId ? { account_id: accountId } : {}),
      }
    }).then(r => r.data),
  getReport: (id: number) => api.get<ReportSummary>(`/reports/${id}`).then(r => r.data),
  downloadPdf: (id: number) => api.get(`/reports/${id}/pdf`, { responseType: 'blob' }).then(r => r.data),
  // Generation is asynchronous: this returns immediately with a `pending` report
  // row and the heavy AI/PDF render happens in the background (poll history for
  // completion). The default request timeout is fine.
  generateReport: (scheduleId: number) =>
    api.post<ReportSummary>('/reports/generate', { schedule_id: scheduleId }).then(r => r.data),
  // Preview is still synchronous (renders inline for the user, who is waiting);
  // the AI+PDF work routinely exceeds the 45s default, so keep a 3-minute ceiling.
  previewReport: (scheduleId: number) =>
    api.post<ReportSummary>('/reports/preview', { schedule_id: scheduleId }, { timeout: 180000 }).then(r => r.data),
  deleteReport: (id: number) =>
    api.delete<{ detail: string }>(`/reports/${id}`).then(r => r.data),
  bulkDeleteReports: (ids: number[]) =>
    api.post<{ deleted: number }>('/reports/bulk-delete', { report_ids: ids }).then(r => r.data),
};

// Transfers (deposit/withdrawal tracking)
export interface TransferItem {
  occurred_at: string
  type: string
  amount_usd: number | null
  currency: string
  amount: number
}

export interface TransferRecentSummary {
  last_30d_net_deposits_usd: number
  last_30d_deposit_count: number
  last_30d_withdrawal_count: number
  transfers: TransferItem[]
}

export interface TransferCreatePayload {
  account_id: number
  transfer_type: string
  amount: number
  currency: string
  amount_usd?: number
  occurred_at: string
}

export interface TransferCreateResponse extends TransferItem {
  id: number
}

export const transfersApi = {
  sync: () => api.post<{ status: string; new_transfers: number }>('/transfers/sync').then(r => r.data),
  list: (params?: { start?: string; end?: string; account_id?: number; limit?: number; offset?: number }) =>
    api.get<{ total: number; transfers: TransferItem[] }>('/transfers', { params }).then(r => r.data),
  create: (data: TransferCreatePayload) =>
    api.post<TransferCreateResponse>('/transfers', data).then(r => r.data),
  delete: (id: number) => api.delete<{ detail: string }>(`/transfers/${id}`).then(r => r.data),
  getSummary: (params?: { start?: string; end?: string; account_id?: number }) =>
    api.get<{ net_deposits_usd: number; total_deposits_usd: number; total_withdrawals_usd: number; deposit_count: number; withdrawal_count: number }>('/transfers/summary', { params }).then(r => r.data),
  getRecentSummary: () =>
    api.get<TransferRecentSummary>('/transfers/recent-summary').then(r => r.data),
};

// Admin RBAC Management
export interface SessionPolicyConfig {
  session_timeout_minutes?: number | null
  auto_logout?: boolean | null
  max_simultaneous_sessions?: number | null
  max_sessions_per_ip?: number | null
  relogin_cooldown_minutes?: number | null
}

export interface AdminUser {
  id: number
  email: string
  display_name: string | null
  is_active: boolean
  is_superuser: boolean
  mfa_enabled: boolean
  mfa_email_enabled: boolean
  groups: { id: number; name: string }[]
  last_login_at: string | null
  created_at: string | null
  session_policy_override?: SessionPolicyConfig | null
  is_online?: boolean
  admin_display_name?: string | null
  login_locations?: { ip: string; city?: string; region?: string; country?: string; org?: string }[] | null
}

export interface AdminGroup {
  id: number
  name: string
  description: string | null
  is_system: boolean
  member_count: number
  roles: { id: number; name: string }[]
  session_policy?: SessionPolicyConfig | null
}

export interface AdminRole {
  id: number
  name: string
  description: string | null
  is_system: boolean
  requires_mfa: boolean
  permissions: { id: number; name: string }[]
}

export interface AdminPermission {
  id: number
  name: string
  description: string | null
}

export const adminApi = {
  // Users
  getUsers: () =>
    api.get<AdminUser[]>('/admin/users').then(r => r.data),
  updateUserStatus: (userId: number, isActive: boolean) =>
    api.put<{ id: number; email: string; is_active: boolean }>(`/admin/users/${userId}/status`, { is_active: isActive }).then(r => r.data),
  updateUserGroups: (userId: number, groupIds: number[]) =>
    api.put<{ id: number; email: string; groups: { id: number; name: string }[] }>(`/admin/users/${userId}/groups`, { group_ids: groupIds }).then(r => r.data),

  // Groups
  getGroups: () =>
    api.get<AdminGroup[]>('/admin/groups').then(r => r.data),
  createGroup: (data: { name: string; description?: string; role_ids?: number[] }) =>
    api.post<AdminGroup>('/admin/groups', data).then(r => r.data),
  updateGroup: (groupId: number, data: { name?: string; description?: string; role_ids?: number[] }) =>
    api.put<AdminGroup>(`/admin/groups/${groupId}`, data).then(r => r.data),
  deleteGroup: (groupId: number) =>
    api.delete<{ message: string }>(`/admin/groups/${groupId}`).then(r => r.data),

  // Roles
  getRoles: () =>
    api.get<AdminRole[]>('/admin/roles').then(r => r.data),
  createRole: (data: { name: string; description?: string; requires_mfa?: boolean; permission_ids?: number[] }) =>
    api.post<AdminRole>('/admin/roles', data).then(r => r.data),
  updateRole: (roleId: number, data: { name?: string; description?: string; requires_mfa?: boolean; permission_ids?: number[] }) =>
    api.put<AdminRole>(`/admin/roles/${roleId}`, data).then(r => r.data),
  deleteRole: (roleId: number) =>
    api.delete<{ message: string }>(`/admin/roles/${roleId}`).then(r => r.data),

  // Permissions
  getPermissions: () =>
    api.get<AdminPermission[]>('/admin/permissions').then(r => r.data),

  // Session Policy
  updateGroupSessionPolicy: (
    groupId: number,
    policy: SessionPolicyConfig
  ) =>
    api.put(`/admin/groups/${groupId}/session-policy`, policy)
      .then(r => r.data),
  updateUserSessionPolicy: (
    userId: number,
    policy: SessionPolicyConfig
  ) =>
    api.put(`/admin/users/${userId}/session-policy`, policy)
      .then(r => r.data),
  getEffectiveSessionPolicy: (userId: number) =>
    api.get(`/admin/users/${userId}/effective-session-policy`)
      .then(r => r.data),
  getUserSessions: (userId: number) =>
    api.get(`/admin/users/${userId}/sessions`)
      .then(r => r.data),
  forceEndSession: (
    userId: number,
    sessionId: string
  ) =>
    api.delete(`/admin/users/${userId}/sessions/${sessionId}`)
      .then(r => r.data),
  getBans: () =>
    api.get<BanSnapshot>('/admin/bans').then(r => r.data),
  refreshBans: () =>
    api.post<BanSnapshot>('/admin/bans/refresh').then(r => r.data),
  unbanIp: (ip: string) =>
    api.post('/admin/bans/unban', { ip }).then(r => r.data),
  getBanDetails: (ip: string) =>
    api.get<{ ip: string; total_hits: number; categories: Record<string, number>; sample_requests: string[] }>(
      `/admin/bans/${encodeURIComponent(ip)}/details`
    ).then(r => r.data),
};

// ── Donations ──────────────────────────────────────────────────────

export interface DonationGoal {
  target: number
  current: number
  percentage: number
  quarter: string
  donation_count: number
}

export interface DonationRecord {
  id: number
  user_id: number | null
  user_name: string | null
  amount: number
  currency: string
  payment_method: string
  tx_reference: string | null
  donor_name: string | null
  notes: string | null
  status: 'pending' | 'confirmed' | 'rejected'
  confirmed_by: number | null
  donation_date: string | null
  created_at: string | null
}

export interface BanInfo {
  ip: string
  jail: string
  city: string | null
  region: string | null
  country: string | null
  country_name: string | null
  org: string | null
  hostname: string | null
}

export interface BanSnapshot {
  currently_banned: number
  total_banned: number
  total_failed: number
  last_updated: string | null
  banned_ips: BanInfo[]
}

export const donationsApi = {
  getGoal: () =>
    api.get<DonationGoal>('/donations/goal').then(r => r.data),
  reportDonation: (data: {
    amount: number; currency: string;
    payment_method: string; tx_reference?: string; donor_name?: string
  }) => api.post('/donations/report', data).then(r => r.data),
  // Admin
  list: (params?: { status?: string; month?: string }) =>
    api.get<DonationRecord[]>('/donations', { params }).then(r => r.data),
  add: (data: {
    amount: number; currency: string; payment_method: string;
    tx_reference?: string; donor_name?: string; notes?: string;
    donation_date?: string
  }) => api.post('/donations', data).then(r => r.data),
  confirm: (id: number) =>
    api.put(`/donations/${id}/confirm`).then(r => r.data),
  reject: (id: number) =>
    api.put(`/donations/${id}/reject`).then(r => r.data),
  updateGoal: (target: number) =>
    api.put('/donations/goal', { target }).then(r => r.data),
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
};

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

// Risk-alert rules
export type AlertRuleType =
  | 'bot_inactivity_hours'
  | 'account_drawdown_pct'
  | 'position_safety_orders_remaining';

export interface AlertRule {
  id: number;
  rule_type: AlertRuleType;
  threshold: number;
  account_id: number | null;
  enabled: boolean;
  cooldown_minutes: number;
  notify_email: boolean;
  last_triggered_at: string | null;
}

export interface AlertRuleCreate {
  rule_type: AlertRuleType;
  threshold: number;
  account_id?: number | null;
  enabled?: boolean;
  cooldown_minutes?: number;
  notify_email?: boolean;
}

export interface AlertRuleUpdate {
  threshold?: number;
  enabled?: boolean;
  cooldown_minutes?: number;
  notify_email?: boolean;
}

export const alertRulesApi = {
  getAll: () => api.get<AlertRule[]>('/alert-rules').then((res) => res.data),
  create: (body: AlertRuleCreate) =>
    api.post<AlertRule>('/alert-rules', body).then((res) => res.data),
  update: (id: number, body: AlertRuleUpdate) =>
    api.patch<AlertRule>(`/alert-rules/${id}`, body).then((res) => res.data),
  remove: (id: number) =>
    api.delete<void>(`/alert-rules/${id}`).then((res) => res.data),
};
