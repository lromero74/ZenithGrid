import { authFetch } from './api'

export interface RebalancerBot {
  id: number
  name: string
  is_active: boolean
  budget_percentage: number
  bot_rebalancer_enabled: boolean
  bot_rebalancer_target_pct: number
  rebalancer_bot_overweight: boolean
  quote_currency: string
  open_positions_count: number
  // Soft-block v1.1: server-computed effective weight (zero-weight
  // redistribution). Absent (undefined) on older backends — UI then shows
  // nothing extra and never re-derives the value itself.
  soft_blocked?: boolean
  effective_pct?: number | null
}

export type AdaptiveIntensity = 'light' | 'medium' | 'heavy'

export const ADAPTIVE_INTENSITIES: AdaptiveIntensity[] = ['light', 'medium', 'heavy']

export function normalizeAdaptiveIntensity(value: unknown): AdaptiveIntensity {
  const text = typeof value === 'string' ? value.trim().toLowerCase() : ''
  return (ADAPTIVE_INTENSITIES as string[]).includes(text)
    ? (text as AdaptiveIntensity)
    : 'medium'
}

export interface RebalancerCurrencyGroup {
  base_currency: string
  max_total_pct: number
  overweight_tolerance_pct: number
  enabled: boolean
  adaptive_enabled: boolean
  adaptive_intensity?: string
  max_floor_pct?: number
  dynamic_max_enabled?: boolean
  dynamic_max_suggest_only?: boolean
  effective_max_pct?: number
  stress?: number
  calm_streak?: number
  dynamic_max_state?: string
  bots: RebalancerBot[]
}

export interface RebalancerSavePayload {
  account_id: number
  base_currency: string
  max_total_pct: number
  overweight_tolerance_pct: number
  adaptive_enabled: boolean
  adaptive_intensity: AdaptiveIntensity
  max_floor_pct: number
  dynamic_max_enabled: boolean
  dynamic_max_suggest_only: boolean
  bots: Array<{ bot_id: number; enabled: boolean; target_pct: number }>
}

export const getRebalancerState = async (accountId: number): Promise<RebalancerCurrencyGroup[]> => {
  const r = await authFetch(`/api/bots/rebalancer?account_id=${accountId}`)
  if (!r.ok) throw new Error(`Failed to load rebalancer state (${r.status})`)
  return r.json()
}

export const saveRebalancerGroup = async (payload: RebalancerSavePayload): Promise<RebalancerCurrencyGroup[]> => {
  const r = await authFetch('/api/bots/rebalancer', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
  if (!r.ok) throw new Error(`Failed to save rebalancer group (${r.status})`)
  return r.json()
}
