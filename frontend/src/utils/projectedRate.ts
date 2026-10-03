/** Projected PnL rate (%) basis. Single source of truth for the Dashboard rate math. */
export type RateBasis = 'net_deposits' | 'current_value'

export const RATE_BASIS_STORAGE_KEY = 'zenith-projected-rate-basis'
export const DEFAULT_RATE_BASIS: RateBasis = 'net_deposits'

export function parseRateBasis(raw: string | null | undefined): RateBasis {
  return raw === 'current_value' || raw === 'net_deposits' ? raw : DEFAULT_RATE_BASIS
}

const isPositiveFinite = (n: number | null | undefined): n is number =>
  typeof n === 'number' && Number.isFinite(n) && n > 0

/** Denominator for the rate, or null when not computable (never falls back to the other basis). */
export function rateDenominator(
  basis: RateBasis,
  netDepositsUsd: number | null | undefined,
  currentValueUsd: number | null | undefined,
): number | null {
  const v = basis === 'net_deposits' ? netDepositsUsd : currentValueUsd
  return isPositiveFinite(v) ? v : null
}

/** PnL as a percentage of the denominator; null when the denominator is not computable. */
export function projectedRatePct(pnlUsd: number, denominator: number | null): number | null {
  if (denominator === null || !isPositiveFinite(denominator) || !Number.isFinite(pnlUsd)) return null
  return (pnlUsd / denominator) * 100
}

export function rateUnavailableReason(basis: RateBasis): string {
  return basis === 'net_deposits'
    ? 'Rate unavailable: net deposits for this account are zero, negative, or not loaded. Switch to "Current value" or record deposits.'
    : 'Rate unavailable: current account value is not loaded.'
}
