import { api } from './client';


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
  // Daily drift-monitor snapshot (absent until the first check runs).
  drift_status?: 'ok' | 'degraded' | 'unconfigured' | 'unknown' | null;
  drift_reason?: string | null;
  drift_model_live?: boolean | null;
  drift_error_class?: string | null;
  drift_since?: string | null;
  drift_checked_at?: string | null;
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
  realized_pnl_usd: number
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
