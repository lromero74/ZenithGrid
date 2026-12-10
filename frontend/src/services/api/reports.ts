import { api } from './client';
import type {
  RecipientEntry, ReportGoal, ReportSchedule, ReportSummary,
  ScheduleType, PeriodWindow, LookbackUnit, GoalTrendData,
  ExpenseItem,
} from '../../types';


export interface GoalCopyOptions {
  includeSchedules?: boolean
  scheduleIds?: number[]
  link?: boolean
  linkSchedules?: boolean
  linkScheduleIds?: number[]
  acknowledgeLiveRisk?: boolean
}

export type ReportSyncScope = 'all' | 'definition' | 'items'

export interface SyncFieldDiff {
  field: string
  source: unknown
  target: unknown
}

export interface GoalSyncPreviewEntry {
  in_sync: boolean
  field_diffs: SyncFieldDiff[]
  added_items: { name?: string; [key: string]: unknown }[]
  removed_items: { name?: string; [key: string]: unknown }[]
  changed_items: { name: string; changed_fields: string[] }[]
  sibling_account_id?: number | null
  sibling_account_name?: string
}

export interface ScheduleSyncPreviewEntry {
  in_sync: boolean
  field_diffs: SyncFieldDiff[]
  added_goal_links: string[]
  removed_goal_links: string[]
  sibling_account_id?: number | null
  sibling_account_name?: string
}

export type GoalSyncPreview = Record<string, GoalSyncPreviewEntry>
export type ScheduleSyncPreview = Record<string, ScheduleSyncPreviewEntry>

export interface GoalSyncOptions {
  targetGoalIds?: number[]
  acknowledgeLiveRisk?: boolean
  scope?: ReportSyncScope
}

export interface ScheduleSyncOptions {
  targetScheduleIds?: number[]
  acknowledgeLiveRisk?: boolean
  scope?: ReportSyncScope
}

export type GoalCopyResponse = ReportGoal & {
  copied_schedules?: ReportSchedule[]
  copied_goals?: ReportGoal[]
  linked_account_ids?: number[]
}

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
  ai_provider_fallback?: boolean | null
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
  deleteGoal: (id: number, deleteLinked?: boolean) =>
    api.delete(
      deleteLinked ? `/reports/goals/${id}?delete_linked=true` : `/reports/goals/${id}`,
    ).then(r => r.data),
  copyGoalToAccount: (goalId: number, targetAccountId: number, options?: GoalCopyOptions) => {
    const url = `/reports/goals/${goalId}/copy-to-account?target_account_id=${targetAccountId}`
    if (
      options?.scheduleIds !== undefined ||
      options?.includeSchedules !== undefined ||
      options?.link ||
      options?.linkSchedules ||
      options?.linkScheduleIds !== undefined ||
      options?.acknowledgeLiveRisk !== undefined
    ) {
      const body: Record<string, unknown> = {
        include_schedules: options.includeSchedules ?? false,
        schedule_ids: options.scheduleIds,
      }
      if (options.link) body.link = true
      if (options.linkSchedules) body.link_schedules = true
      if (options.linkScheduleIds !== undefined) {
        body.link_schedule_ids = options.linkScheduleIds
      }
      if (options.acknowledgeLiveRisk !== undefined) {
        body.acknowledge_live_risk = options.acknowledgeLiveRisk
      }
      return api.post<GoalCopyResponse>(url, body).then(r => r.data)
    }
    return api.post<GoalCopyResponse>(url).then(r => r.data)
  },
  linkGoalToAccount: (
    goalId: number,
    targetAccountId: number,
    options?: Omit<GoalCopyOptions, 'link'>,
  ) => {
    const url = `/reports/goals/${goalId}/link-to-account?target_account_id=${targetAccountId}`
    if (
      options?.scheduleIds !== undefined ||
      options?.includeSchedules !== undefined ||
      options?.linkSchedules ||
      options?.linkScheduleIds !== undefined ||
      options?.acknowledgeLiveRisk !== undefined
    ) {
      const body: Record<string, unknown> = {
        include_schedules: options.includeSchedules ?? false,
        schedule_ids: options.scheduleIds,
      }
      if (options.linkSchedules) body.link_schedules = true
      if (options.linkScheduleIds !== undefined) {
        body.link_schedule_ids = options.linkScheduleIds
      }
      if (options.acknowledgeLiveRisk !== undefined) {
        body.acknowledge_live_risk = options.acknowledgeLiveRisk
      }
      return api.post<GoalCopyResponse>(url, body).then(r => r.data)
    }
    return api.post<GoalCopyResponse>(url).then(r => r.data)
  },
  unlinkGoal: (id: number) =>
    api.post<ReportGoal>(`/reports/goals/${id}/unlink`).then(r => r.data),
  unlinkSchedule: (id: number) =>
    api.post<ReportSchedule>(`/reports/schedules/${id}/unlink`).then(r => r.data),
  syncGoalToLinked: (goalId: number, options?: GoalSyncOptions) =>
    api.post<ReportGoal>(`/reports/goals/${goalId}/sync-to-linked`, {
      target_goal_ids: options?.targetGoalIds ?? null,
      acknowledge_live_risk: options?.acknowledgeLiveRisk ?? false,
      ...(options?.scope !== undefined ? { scope: options.scope } : {}),
    }).then(r => r.data),
  syncScheduleToLinked: (scheduleId: number, options?: ScheduleSyncOptions) =>
    api.post<ReportSchedule>(`/reports/schedules/${scheduleId}/sync-to-linked`, {
      target_schedule_ids: options?.targetScheduleIds ?? null,
      acknowledge_live_risk: options?.acknowledgeLiveRisk ?? false,
      ...(options?.scope !== undefined ? { scope: options.scope } : {}),
    }).then(r => r.data),
  getGoalSyncPreview: (
    goalId: number,
    options?: { targetGoalId?: number; scope?: ReportSyncScope },
  ) =>
    api.get<GoalSyncPreview>(`/reports/goals/${goalId}/sync-preview`, {
      params: {
        ...(options?.targetGoalId != null ? { target_goal_id: options.targetGoalId } : {}),
        ...(options?.scope !== undefined ? { scope: options.scope } : {}),
      },
    }).then(r => r.data),
  getScheduleSyncPreview: (
    scheduleId: number,
    options?: { targetScheduleId?: number; scope?: ReportSyncScope },
  ) =>
    api.get<ScheduleSyncPreview>(`/reports/schedules/${scheduleId}/sync-preview`, {
      params: {
        ...(options?.targetScheduleId != null
          ? { target_schedule_id: options.targetScheduleId }
          : {}),
        ...(options?.scope !== undefined ? { scope: options.scope } : {}),
      },
    }).then(r => r.data),
  copyScheduleToAccount: (
    scheduleId: number,
    targetAccountIds: number[],
    link?: boolean,
    acknowledgeLiveRisk?: boolean,
  ) =>
    api.post<ReportSchedule>(`/reports/schedules/${scheduleId}/copy-to-account`, {
      target_account_ids: targetAccountIds,
      link: link ?? false,
      ...(acknowledgeLiveRisk !== undefined
        ? { acknowledge_live_risk: acknowledgeLiveRisk }
        : {}),
    }).then(r => r.data),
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
  deleteSchedule: (id: number, deleteLinked?: boolean) =>
    api.delete(
      deleteLinked
        ? `/reports/schedules/${id}?delete_linked=true`
        : `/reports/schedules/${id}`,
    ).then(r => r.data),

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
