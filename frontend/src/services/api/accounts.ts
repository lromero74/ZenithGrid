import { api } from './client';
import type {
  Balances,
  AggregateValue,
} from '../../types';

interface AccountValueSnapshot {
  date: string
  timestamp: string
  total_value_btc: number
  total_value_usd: number
}


export interface FeeSummary {
  available: boolean
  reason?: string
  volume_30d?: number
  fees_30d?: number
  tier?: string | null
  maker_rate?: number
  taker_rate?: number
}

export interface AccountBotSummary {
  id: number
  name: string
  strategy_type: string
  is_active: boolean
  product_ids: string[]
}

export interface AccountBotsResponse {
  account_id: number
  account_name: string
  bot_count: number
  bots_available?: boolean
  bots: AccountBotSummary[]
}

export const accountApi = {
  getBots: (accountId: number) =>
    api.get<AccountBotsResponse>(`/accounts/${accountId}/bots`).then((res) => res.data),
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

// Blacklist liquidation — per-account auto-sell of positions in blacklisted coins.
export interface BlacklistLiquidationSettings {
  auto_liquidate_blacklisted: boolean;
}

export const blacklistLiquidationApi = {
  getSettings: (accountId: number) =>
    api.get<BlacklistLiquidationSettings>(`/accounts/${accountId}/blacklist-liquidation-settings`).then((res) => res.data),
  updateSettings: (accountId: number, settings: { auto_liquidate_blacklisted: boolean }) =>
    api.put<BlacklistLiquidationSettings>(`/accounts/${accountId}/blacklist-liquidation-settings`, settings).then((res) => res.data),
};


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
  getRecentSummary: (accountId?: number) =>
    (accountId === undefined
      ? api.get<TransferRecentSummary>('/transfers/recent-summary')
      : api.get<TransferRecentSummary>('/transfers/recent-summary', { params: { account_id: accountId } })
    ).then(r => r.data),
};
