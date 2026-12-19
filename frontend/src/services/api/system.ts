import { api } from './client';
import type {
  Settings,
} from '../../types';

export interface AIProviderSettings {
  provider: string;
  available_providers: string[];
  last_run_at: string | null;
  last_run_provider: string | null;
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


export const statusApi = {
  get: () =>
    api.get<{ api_connected: boolean; monitor: unknown; timestamp: string }>('/status')
      .then((res) => res.data),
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

export interface CollapseRiskEntry {
  score: number;
  signals: string[];
  reasons: string[];
  blocking: boolean;
}

export interface CollapseRiskResponse {
  block_score: number;
  coins: Record<string, CollapseRiskEntry>;
}

export const blacklistApi = {
  getCollapseRisk: () =>
    api.get<CollapseRiskResponse>('/blacklist/collapse-risk').then((res) => res.data),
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

/** Quote warmup progress published by the trader (GET /market-stream/warmup). */
export interface StreamWarmup {
  series_total: number
  series_ready: number
  series_warming: number
  series_gap: number
  candles_needed: number
  candles_have: number
  progress_pct: number
  complete: boolean
  started_at: string
  completed_at: string | null
  rate_candles_per_minute: number | null
  eta_seconds: number | null
  estimated_complete_at: string | null
}

export const adminApi = {
  // Market stream
  getStreamWarmup: () =>
    api.get<StreamWarmup>('/market-stream/warmup').then(r => r.data),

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

export interface MaintenanceWindowStatus {
  active: boolean;
  // ISO timestamp identifying the current episode; null while inactive.
  started_at: string | null;
}

export const systemApi = {
  getMaintenanceWindow: () =>
    api.get<MaintenanceWindowStatus>('/system/maintenance-window').then((res) => res.data),
};
