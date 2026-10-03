import type { StrategyConfig } from '../../../types'

// ─── Dynamic soft ceiling ────────────────────────────────────────────────
// Frontend is display + inputs only: the `dynamic_soft_ceiling` /
// `dynamic_soft_ceiling_window_days` strategy_config keys and the computed
// cap are backend-authoritative. The cap is read through the existing
// `soft_ceiling_effective_max` path (`backendEffectiveCeiling`) — the same
// pattern as the static ceiling. Dynamic without `enable_soft_ceiling` is a
// backend no-op, hence the hint below.
export const DYNAMIC_SOFT_CEILING = {
  enabledKey: 'dynamic_soft_ceiling',
  windowKey: 'dynamic_soft_ceiling_window_days',
  defaultWindowDays: 30,
  minWindowDays: 7,
  maxWindowDays: 90,
} as const

export function resolveDynamicWindowDays(
  config: StrategyConfig
): number {
  const raw = Number(
    config[DYNAMIC_SOFT_CEILING.windowKey]
  )
  if (!Number.isFinite(raw))
    return DYNAMIC_SOFT_CEILING.defaultWindowDays
  const days = Math.floor(raw)
  return Math.min(
    DYNAMIC_SOFT_CEILING.maxWindowDays,
    Math.max(DYNAMIC_SOFT_CEILING.minWindowDays, days)
  )
}

export interface DynamicCeilingStatus {
  enabled: boolean
  windowDays: number
  showNoopHint: boolean
  showCap: boolean
  cap: number | null
}

export function getDynamicCeilingStatus(
  config: StrategyConfig,
  backendEffectiveCeiling?: number | null
): DynamicCeilingStatus {
  const enabled =
    config[DYNAMIC_SOFT_CEILING.enabledKey] === true
  const softCeilingEnabled =
    config.enable_soft_ceiling === true
  const showNoopHint = enabled && !softCeilingEnabled
  const showCap = enabled && softCeilingEnabled
  return {
    enabled,
    windowDays: resolveDynamicWindowDays(config),
    showNoopHint,
    showCap,
    cap: showCap ? (backendEffectiveCeiling ?? null) : null,
  }
}
