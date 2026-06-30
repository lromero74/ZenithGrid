import type { BullFlagPerpsBacktestRequest } from '../services/api'

export interface PerpsBacktestForm {
  productId: string
  startDate: string   // yyyy-mm-dd
  endDate: string     // yyyy-mm-dd
  granularity: string
  leverage: number
  initialCapital: number
  feePct: number
  maintenanceMarginPct: number
  rewardRiskRatio: number
  minPullbackCandles: number
  maxPullbackCandles: number
}

export const DEFAULT_PERPS_BACKTEST_FORM: PerpsBacktestForm = {
  productId: 'BTC-USD',
  startDate: '',
  endDate: '',
  granularity: 'FIVE_MINUTE',
  leverage: 5,
  initialCapital: 1000,
  feePct: 0,
  maintenanceMarginPct: 0.5,
  rewardRiskRatio: 2.0,
  minPullbackCandles: 2,
  maxPullbackCandles: 8,
}

/**
 * Convert the form into the API request payload. Throws on an invalid or
 * inverted date range so the page can surface a clear error before calling the
 * backend.
 */
export function buildBullFlagPerpsRequest(form: PerpsBacktestForm): BullFlagPerpsBacktestRequest {
  const startMs = Date.parse(form.startDate)
  const endMs = Date.parse(`${form.endDate}T23:59:59Z`)
  if (Number.isNaN(startMs) || Number.isNaN(endMs)) {
    throw new Error('Please provide a valid start and end date.')
  }
  const start_ts = Math.floor(startMs / 1000)
  const end_ts = Math.floor(endMs / 1000)
  if (end_ts <= start_ts) {
    throw new Error('End date must be after the start date.')
  }
  if (form.leverage < 1 || form.leverage > 10) {
    throw new Error('Leverage must be between 1 and 10.')
  }
  return {
    product_id: form.productId.trim().toUpperCase(),
    start_ts,
    end_ts,
    granularity: form.granularity,
    initial_capital: form.initialCapital,
    leverage: form.leverage,
    fee_pct: form.feePct,
    maintenance_margin_pct: form.maintenanceMarginPct,
    strategy_config: {
      reward_risk_ratio: form.rewardRiskRatio,
      min_pullback_candles: form.minPullbackCandles,
      max_pullback_candles: form.maxPullbackCandles,
    },
  }
}
