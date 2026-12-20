/** Projected PnL rate (%) basis. Single source of truth for the Dashboard rate math. */
import { formatUsd as defaultFormatUsd } from './numberFormat'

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

/**
 * "Net deposits" basis over the chart period: account value at the start of the period
 * plus net transfers (deposits - withdrawals) within it. Null when either input is missing.
 */
export function periodCapitalBasis(
  startValueUsd: number | null | undefined,
  netTransfersUsd: number | null | undefined,
): number | null {
  if (typeof startValueUsd !== 'number' || !Number.isFinite(startValueUsd)) return null
  if (typeof netTransfersUsd !== 'number' || !Number.isFinite(netTransfersUsd)) return null
  return startValueUsd + netTransfersUsd
}

/** Compounded return in USD over `days` on the given capital base; null when not computable. */
export function compoundedReturnUsd(
  dailyPnlUsd: number,
  currentValueUsd: number | null | undefined,
  days: number,
): number | null {
  if (!isPositiveFinite(currentValueUsd) || !Number.isFinite(dailyPnlUsd)) return null
  return currentValueUsd * (Math.pow(1 + dailyPnlUsd / currentValueUsd, days) - 1)
}

/** Earliest snapshot with a positive USD value (a zero/blank snapshot is not a usable period start). */
export function periodStartSnapshot<T extends { timestamp: string; total_value_usd: number }>(
  history: readonly T[] | null | undefined,
): T | null {
  let first: T | null = null
  for (const s of history ?? []) {
    if (!isPositiveFinite(s.total_value_usd)) continue
    if (first === null || s.timestamp < first.timestamp) first = s
  }
  return first
}

export interface CapitalBasisParts {
  basisUsd: number | null | undefined
  startValueUsd: number | null | undefined
  netTransfersUsd: number | null | undefined
}

/** Neutral tooltip explaining why a rate shows an em dash; names the basis that was actually tested. */
export function rateUnavailableReason(
  basis: RateBasis,
  parts?: CapitalBasisParts,
  formatUsd: (n: number) => string = defaultFormatUsd,
): string {
  if (basis === 'current_value') return 'Not computable: current account value is not loaded yet'
  if (!parts || typeof parts.basisUsd !== 'number' || !Number.isFinite(parts.basisUsd)) {
    return 'Net deposits not loaded yet'
  }
  return `Not computable: capital basis ${formatUsd(parts.basisUsd)} (start value ${formatUsd(parts.startValueUsd ?? 0)} + net transfers ${formatUsd(parts.netTransfersUsd ?? 0)}) is \u2264 0; check Transfers`
}
