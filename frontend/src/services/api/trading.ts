import { api, authFetch } from './client';
import type {
  Position,
  Trade,
  Signal,
  MarketData,
  DashboardStats,
  Balances,
  OrderHistory,
  AIBotLog,
  AIOpinionLog,
} from '../../types';
import type { CompletedStats, RealizedPnL } from '../../pages/positions/components/OverallStatsPanel';

export const dashboardApi = {
  getStats: () => api.get<DashboardStats>('/dashboard').then((res) => res.data),
};


export interface LadderStep {
  price: number;
  base_size: number;
  filled_base: number;
  status: 'placed' | 'filled' | 'cancelled';
}

export interface ExitProgress {
  sold_base: number;
  chunks: number;
  avg_price: number;
  remaining_base: number;
  started_at: string;
  last_chunk_at: string;
  ladder_steps?: LadderStep[];
}

export type UntradableKind = 'dead' | 'paused';

export interface UntradablePosition {
  position_id: number;
  product_id: string;
  reason: string;
  // 'dead': Coinbase proved the product retired. 'paused': the product is
  // still listed but its market is offline/restricted (e.g. maintenance).
  kind: UntradableKind;
}

export interface UpdatePositionSettingsRequest {
  take_profit_percentage?: number;
  max_safety_orders?: number;
  add_grace_orders?: number;
  grace_safety_orders?: number;
  trailing_take_profit?: boolean;
  trailing_tp_deviation?: number;
  stop_loss_enabled?: boolean;
  stop_loss_percentage?: number;
}

export interface PositionSettingsUpdateResult {
  message: string;
  updated_fields: string[];
  new_config: Record<string, unknown>;
  budget_recommendation?: {
    old_budget: number;
    recommended_budget: number;
  };
}

export const positionsApi = {
  getUntradablePositions: () =>
    api.get<UntradablePosition[]>('/untradable-positions').then((res) =>
      // Servers predating the kind field flagged everything the old way;
      // default a missing kind to 'dead' so their badges keep today's
      // meaning until the serving backend is updated.
      res.data.map((item) => ({ ...item, kind: item.kind ?? 'dead' })),
    ),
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
    api.patch<PositionSettingsUpdateResult>(
      `/positions/${id}/settings`, settings
    ).then((res) => res.data),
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
  getExitProgress: (accountId: number) =>
    api.get<Record<number, ExitProgress>>('/positions/exit-progress/by-account', {
      params: { account_id: accountId },
    }).then((res) => res.data),
  getBlacklistedByAccount: (accountId: number) =>
    api.get<{ position_ids: number[] }>('/positions/blacklisted/by-account', {
      params: { account_id: accountId },
    }).then((res) => res.data),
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
