import { describe, test, expect } from 'vitest'
import {
  buildBullFlagPerpsRequest,
  DEFAULT_PERPS_BACKTEST_FORM,
  type PerpsBacktestForm,
} from './perpsBacktest.helpers'

const base: PerpsBacktestForm = {
  ...DEFAULT_PERPS_BACKTEST_FORM,
  startDate: '2026-01-01',
  endDate: '2026-01-31',
}

describe('buildBullFlagPerpsRequest', () => {
  test('converts dates to unix seconds and carries params', () => {
    const req = buildBullFlagPerpsRequest({ ...base, leverage: 5, productId: 'btc-usd' })
    expect(req.start_ts).toBe(Math.floor(Date.parse('2026-01-01') / 1000))
    expect(req.end_ts).toBe(Math.floor(Date.parse('2026-01-31T23:59:59Z') / 1000))
    expect(req.product_id).toBe('BTC-USD') // trimmed + uppercased
    expect(req.leverage).toBe(5)
    expect(req.strategy_config?.reward_risk_ratio).toBe(2.0)
  })

  test('rejects an inverted date range', () => {
    expect(() =>
      buildBullFlagPerpsRequest({ ...base, startDate: '2026-02-01', endDate: '2026-01-01' })
    ).toThrow(/after the start date/)
  })

  test('rejects an invalid date', () => {
    expect(() =>
      buildBullFlagPerpsRequest({ ...base, startDate: 'not-a-date' })
    ).toThrow(/valid start and end date/)
  })

  test('rejects out-of-range leverage', () => {
    expect(() => buildBullFlagPerpsRequest({ ...base, leverage: 25 })).toThrow(/between 1 and 10/)
    expect(() => buildBullFlagPerpsRequest({ ...base, leverage: 0 })).toThrow(/between 1 and 10/)
  })
})
