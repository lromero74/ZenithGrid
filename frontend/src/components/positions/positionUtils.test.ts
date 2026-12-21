/**
 * Tests for positionUtils.ts
 *
 * Tests pure helper functions for position price formatting and fee calculations.
 */

import { describe, test, expect } from 'vitest'
import {
  SELL_FEE_RATE,
  EXCHANGE_FEE_RATES,
  getSellFeeRate,
  getFeeAdjustedProfitMultiplier,
  getTakeProfitPercent,
  getQuoteCurrency,
  getBaseCurrency,
  formatPrice,
  getQuotePrecision,
  formatPriceForQuote,
  formatBaseAmount,
  formatQuoteAmount,
  isExitPending,
  isDustQuoteValue,
  toUsdNotional,
  formatDustLabel,
  getRemainingBaseAmount,
  calculateSOLevels,
  calculateDCAPrices,
  formatSafetyOrderLabel,
  estimateNetClosePreview,
} from './positionUtils'
import type { Position } from '../../types'

describe('SELL_FEE_RATE', () => {
  test('default is Coinbase rate', () => {
    expect(SELL_FEE_RATE).toBe(0.006)
  })
})

describe('EXCHANGE_FEE_RATES', () => {
  test('contains expected exchanges', () => {
    expect(EXCHANGE_FEE_RATES.coinbase).toBe(0.006)
    expect(EXCHANGE_FEE_RATES.bybit).toBe(0.001)
    expect(EXCHANGE_FEE_RATES.mt5_bridge).toBe(0.0005)
  })
})

describe('getSellFeeRate', () => {
  test('returns coinbase rate by default', () => {
    expect(getSellFeeRate()).toBe(0.006)
    expect(getSellFeeRate(undefined)).toBe(0.006)
  })

  test('returns exchange-specific rate', () => {
    expect(getSellFeeRate('bybit')).toBe(0.001)
  })

  test('returns default for unknown exchange', () => {
    expect(getSellFeeRate('unknown')).toBe(SELL_FEE_RATE)
  })
})

describe('getFeeAdjustedProfitMultiplier', () => {
  test('calculates for 2% profit on coinbase', () => {
    const multiplier = getFeeAdjustedProfitMultiplier(2)
    // (1.02) / (1 - 0.006) = 1.02 / 0.994 ~ 1.02615
    expect(multiplier).toBeCloseTo(1.02615, 4)
  })

  test('calculates for 0% profit', () => {
    const multiplier = getFeeAdjustedProfitMultiplier(0)
    // 1.0 / (1 - 0.006) = 1.006036...
    expect(multiplier).toBeCloseTo(1 / 0.994, 5)
  })

  test('uses exchange-specific fee', () => {
    const multiplier = getFeeAdjustedProfitMultiplier(2, 'bybit')
    // (1.02) / (1 - 0.001) = 1.02 / 0.999 ~ 1.02102
    expect(multiplier).toBeCloseTo(1.02102, 4)
  })
})

describe('getTakeProfitPercent', () => {
  test('reads from position snapshot', () => {
    const position = {
      strategy_config_snapshot: { take_profit_percentage: 3.5 },
    } as unknown as Position
    expect(getTakeProfitPercent(position, null)).toBe(3.5)
  })

  test('falls back to min_profit_percentage', () => {
    const position = {
      strategy_config_snapshot: { min_profit_percentage: 1.5 },
    } as unknown as Position
    expect(getTakeProfitPercent(position, null)).toBe(1.5)
  })

  test('falls back to bot config', () => {
    const position = { strategy_config_snapshot: undefined } as unknown as Position
    const bot = { strategy_config: { take_profit_percentage: 4.0 } }
    expect(getTakeProfitPercent(position, bot)).toBe(4.0)
  })

  test('returns 2.0 default when nothing configured', () => {
    const position = {} as unknown as Position
    expect(getTakeProfitPercent(position, null)).toBe(2.0)
  })
})

describe('getQuoteCurrency', () => {
  test('returns BTC for BTC pair', () => {
    const result = getQuoteCurrency('ETH-BTC')
    expect(result.symbol).toBe('BTC')
    expect(result.decimals).toBe(8)
  })

  test('returns USD for USD pair', () => {
    const result = getQuoteCurrency('BTC-USD')
    expect(result.symbol).toBe('USD')
    expect(result.decimals).toBe(2)
  })

  test('returns 2 decimals for USDT and USDC pairs', () => {
    expect(getQuoteCurrency('BTC-USDT').decimals).toBe(2)
    expect(getQuoteCurrency('BTC-USDC').decimals).toBe(2)
  })

  test('defaults to BTC when no separator', () => {
    const result = getQuoteCurrency('')
    expect(result.symbol).toBe('BTC')
  })
})

describe('getBaseCurrency', () => {
  test('returns base currency', () => {
    const result = getBaseCurrency('ETH-BTC')
    expect(result.symbol).toBe('ETH')
    expect(result.decimals).toBe(6)
  })

  test('caps stablecoin holdings at 2 decimals', () => {
    expect(getBaseCurrency('USDC-USD').decimals).toBe(2)
    expect(getBaseCurrency('USDT-USD').decimals).toBe(2)
  })
})

describe('formatPrice', () => {
  test('formats USD price', () => {
    expect(formatPrice(50000, 'BTC-USD')).toBe('$50000.00')
  })

  test('formats BTC price', () => {
    expect(formatPrice(0.05, 'ETH-BTC')).toBe('0.05000000 BTC')
  })

  test('caps stablecoin prices above 10 at 2 decimals', () => {
    expect(formatPrice(1234.5678, 'ETH-USDC')).toBe('1234.57 USDC')
    expect(formatPrice(12.3456, 'ETH-USDC')).toBe('12.35 USDC')
    expect(formatPrice(50000.567, 'BTC-USDT')).toBe('50000.57 USDT')
  })

  test('shows stablecoin prices from 1 to 10 out to the tick, trimmed past 4 decimals', () => {
    expect(formatPrice(1.2345, 'ETH-USDC')).toBe('1.2345 USDC')
    expect(formatPrice(1.23456, 'ETH-USDC')).toBe('1.2346 USDC')
    expect(formatPrice(3.74665433, 'ICP-USDC')).toBe('3.7467 USDC')
    expect(formatPrice(10, 'ETH-USDC')).toBe('10 USDC')
  })

  test('shows sub-dollar stablecoin prices with 4 significant digits', () => {
    expect(formatPrice(0.12345, 'ETH-USDC')).toBe('0.1235 USDC')
    expect(formatPrice(0.0123456, 'ETH-USDC')).toBe('0.01235 USDC')
    expect(formatPrice(0.00123456, 'ETH-USDC')).toBe('0.001235 USDC')
    expect(formatPrice(0.0000123456, 'ETH-USDC')).toBe('0.00001235 USDC')
  })

  test('formats zero stablecoin price with 2 decimals', () => {
    expect(formatPrice(0, 'ETH-USDC')).toBe('0.00 USDC')
  })
})

describe('getQuotePrecision', () => {
  test('stablecoin quotes use 2 decimals', () => {
    expect(getQuotePrecision('USD')).toBe(2)
    expect(getQuotePrecision('USDT')).toBe(2)
    expect(getQuotePrecision('USDC')).toBe(2)
  })

  test('crypto quotes use 8 decimals', () => {
    expect(getQuotePrecision('BTC')).toBe(8)
  })

  test('unknown quote defaults to 8 decimals', () => {
    expect(getQuotePrecision('XYZ')).toBe(8)
  })
})

describe('formatPriceForQuote', () => {
  test('formats stablecoin price at 2 decimals, no symbol', () => {
    expect(formatPriceForQuote(50000, 'USDT')).toBe('50000.00')
  })

  test('shows sub-dollar stablecoin price with 4 significant digits, no symbol', () => {
    expect(formatPriceForQuote(0.0123456, 'USDC')).toBe('0.01235')
  })

  test('formats BTC price at 8 decimals, no symbol', () => {
    expect(formatPriceForQuote(0.05, 'BTC')).toBe('0.05000000')
  })
})

describe('formatBaseAmount', () => {
  test('formats with base currency symbol', () => {
    expect(formatBaseAmount(1.5, 'ETH-BTC')).toBe('1.500000 ETH')
  })

  test('caps stablecoin holdings at 2 decimals', () => {
    expect(formatBaseAmount(1234.5678, 'USDC-USD')).toBe('1234.57 USDC')
    expect(formatBaseAmount(99.999, 'USDT-USD')).toBe('100.00 USDT')
  })
})

describe('formatQuoteAmount', () => {
  test('formats BTC amounts', () => {
    expect(formatQuoteAmount(0.001, 'ETH-BTC')).toBe('0.00100000 BTC')
  })

  test('formats USD amounts', () => {
    expect(formatQuoteAmount(100.5, 'BTC-USD')).toBe('100.50 USD')
  })

  test('caps stablecoin quote amounts at 2 decimals', () => {
    expect(formatQuoteAmount(100.5678, 'BTC-USDC')).toBe('100.57 USDC')
    expect(formatQuoteAmount(100.5678, 'BTC-USDT')).toBe('100.57 USDT')
    expect(formatQuoteAmount(3.74665433, 'ICP-USDC')).toBe('3.75 USDC')
  })
})

// ─── calculateSOLevels ────────────────────────────────────────────────────────

const basePosition = {
  id: 1,
  status: 'open',
  product_id: 'ETH-BTC',
  direction: 'long',
  average_buy_price: 100,
  first_buy_price: 100,
  last_buy_price: 100,
  trade_count: 1,  // just the base order — no SOs filled yet
  opened_at: '2024-01-01T00:00:00Z',
  closed_at: null,
  initial_quote_balance: 0.1,
  max_quote_allowed: 0.5,
  total_quote_spent: 0.1,
  total_base_acquired: 1.0,
  sell_price: null,
  total_quote_received: null,
  profit_quote: null,
  profit_percentage: null,
  strategy_config_snapshot: {
    price_deviation: 2.0,
    safety_order_step_scale: 1.0,
    max_safety_orders: 3,
    dca_target_reference: 'average_price',
  },
} as unknown as Position

describe('calculateSOLevels', () => {
  test('returns empty array when no strategy_config_snapshot', () => {
    const pos = { ...basePosition, strategy_config_snapshot: undefined }
    expect(calculateSOLevels(pos)).toEqual([])
  })

  test('uses locked ATR plan targets instead of live price_deviation', () => {
    const pos = {
      ...basePosition,
      safety_order_plan: {
        locked: true,
        targets: [
          { order_number: 1, deviation_pct: 5, price: 95 },
          { order_number: 2, deviation_pct: 10, price: 90 },
          { order_number: 3, deviation_pct: 15, price: 85 },
        ],
      },
    }
    const levels = calculateSOLevels(pos)
    expect(levels).toEqual([
      { soNumber: 1, triggerPrice: 95 },
      { soNumber: 2, triggerPrice: 90 },
      { soNumber: 3, triggerPrice: 85 },
    ])
  })

  test('locked ATR plan skips already-filled safety orders', () => {
    const pos = {
      ...basePosition,
      trade_count: 2,
      safety_order_plan: {
        locked: true,
        targets: [
          { order_number: 1, deviation_pct: 5, price: 95 },
          { order_number: 2, deviation_pct: 10, price: 90 },
        ],
      },
    }
    const levels = calculateSOLevels(pos)
    expect(levels).toEqual([{ soNumber: 2, triggerPrice: 90 }])
  })

  test('returns empty array when no price_deviation configured', () => {
    const pos = { ...basePosition, strategy_config_snapshot: { max_safety_orders: 3 } }
    expect(calculateSOLevels(pos)).toEqual([])
  })

  test('returns empty array when no max_safety_orders configured', () => {
    const pos = { ...basePosition, strategy_config_snapshot: { price_deviation: 2.0 } }
    expect(calculateSOLevels(pos)).toEqual([])
  })

  test('linear spacing — average_price reference — no fills', () => {
    const levels = calculateSOLevels(basePosition)
    expect(levels).toHaveLength(3)
    // SO1: 100 * (1 - 2%) = 98
    expect(levels[0]).toEqual({ soNumber: 1, triggerPrice: 98 })
    // SO2: 100 * (1 - 4%) = 96
    expect(levels[1]).toEqual({ soNumber: 2, triggerPrice: 96 })
    // SO3: 100 * (1 - 6%) = 94
    expect(levels[2]).toEqual({ soNumber: 3, triggerPrice: 94 })
  })

  test('skips already-filled SOs (trade_count 2 = 1 base + 1 SO fill)', () => {
    const pos = {
      ...basePosition,
      trade_count: 2,
      average_buy_price: 99,
      last_buy_price: 98,
    }
    const levels = calculateSOLevels(pos)
    expect(levels).toHaveLength(2)
    expect(levels[0].soNumber).toBe(2)
    expect(levels[1].soNumber).toBe(3)
    // Both calculated from new average_buy_price=99 at absolute SO numbers 2,3
    expect(levels[0].triggerPrice).toBeCloseTo(99 * 0.96)  // 1 - 4%
    expect(levels[1].triggerPrice).toBeCloseTo(99 * 0.94)  // 1 - 6%
  })

  test('all SOs filled returns empty array', () => {
    const pos = { ...basePosition, trade_count: 4 }  // base + 3 SOs
    expect(calculateSOLevels(pos)).toEqual([])
  })

  test('uses safety_orders_deployed over trade_count for cascades', () => {
    // A cascade: base + ONE dca trade that filled SO #1 AND #2.
    // trade_count = 2 (would imply only 1 SO filled), but the backend reports
    // safety_orders_deployed = 2 — so the next pending SO must be #3, not #2.
    const pos = {
      ...basePosition,
      trade_count: 2,
      safety_orders_deployed: 2,
    }
    const levels = calculateSOLevels(pos)
    expect(levels).toHaveLength(1)
    expect(levels[0].soNumber).toBe(3)
  })

  test('base_order reference uses first_buy_price', () => {
    const pos = {
      ...basePosition,
      trade_count: 2,
      average_buy_price: 99,
      first_buy_price: 100,
      last_buy_price: 98,
      strategy_config_snapshot: {
        ...basePosition.strategy_config_snapshot,
        dca_target_reference: 'base_order',
      },
    }
    const levels = calculateSOLevels(pos)
    expect(levels[0].soNumber).toBe(2)
    // SO2 from first_buy_price=100: total_deviation = 2*2 = 4%, trigger = 100*0.96 = 96
    expect(levels[0].triggerPrice).toBeCloseTo(96)
  })

  test('last_buy reference uses last_buy_price', () => {
    const pos = {
      ...basePosition,
      trade_count: 2,
      average_buy_price: 99,
      first_buy_price: 100,
      last_buy_price: 98,
      strategy_config_snapshot: {
        ...basePosition.strategy_config_snapshot,
        dca_target_reference: 'last_buy',
      },
    }
    const levels = calculateSOLevels(pos)
    expect(levels[0].soNumber).toBe(2)
    // SO2 from last_buy=98: total_deviation = 2*2 = 4%, trigger = 98*0.96 = 94.08
    expect(levels[0].triggerPrice).toBeCloseTo(94.08)
  })

  test('geometric step_scale — SO levels widen as orders increase', () => {
    const pos = {
      ...basePosition,
      strategy_config_snapshot: {
        price_deviation: 2.0,
        safety_order_step_scale: 1.5,
        max_safety_orders: 3,
        dca_target_reference: 'average_price',
      },
    }
    const levels = calculateSOLevels(pos)
    // SO1: dev = 2*(1.5^1-1)/(1.5-1) = 2*0.5/0.5 = 2% → 98
    expect(levels[0].triggerPrice).toBeCloseTo(98)
    // SO2: dev = 2*(1.5^2-1)/(1.5-1) = 2*1.25/0.5 = 5% → 95
    expect(levels[1].triggerPrice).toBeCloseTo(95)
    // SO3: dev = 2*(1.5^3-1)/(1.5-1) = 2*2.375/0.5 = 9.5% → 90.5
    expect(levels[2].triggerPrice).toBeCloseTo(90.5)
  })

  test('geometric step_scale levels are further apart than linear', () => {
    const linearLevels = calculateSOLevels(basePosition)
    const geomPos = {
      ...basePosition,
      strategy_config_snapshot: {
        ...basePosition.strategy_config_snapshot,
        safety_order_step_scale: 1.5,
      },
    }
    const geomLevels = calculateSOLevels(geomPos)
    // With scale > 1, SO3 trigger should be lower (further from entry) than linear
    expect(geomLevels[2].triggerPrice).toBeLessThan(linearLevels[2].triggerPrice)
  })

  test('short direction — SO levels go UP from reference', () => {
    const pos = { ...basePosition, direction: 'short' }
    const levels = calculateSOLevels(pos)
    // SO1: 100 * (1 + 2%) = 102
    expect(levels[0]).toEqual({ soNumber: 1, triggerPrice: 102 })
    // SO2: 100 * (1 + 4%) = 104
    expect(levels[1]).toEqual({ soNumber: 2, triggerPrice: 104 })
    expect(levels[2]).toEqual({ soNumber: 3, triggerPrice: 106 })
  })

  test('defaults direction to long when not set', () => {
    const pos = { ...basePosition, direction: undefined }
    const levels = calculateSOLevels(pos)
    expect(levels[0].triggerPrice).toBeLessThan(100)  // goes down for long
  })

  test('falls back to average_buy_price when first_buy_price missing for base_order ref', () => {
    const pos = {
      ...basePosition,
      first_buy_price: null,
      strategy_config_snapshot: {
        ...basePosition.strategy_config_snapshot,
        dca_target_reference: 'base_order',
      },
    }
    const levels = calculateSOLevels(pos)
    // Falls back to average_buy_price=100
    expect(levels[0].triggerPrice).toBeCloseTo(98)
  })
})

// ─── calculateDCAPrices ───────────────────────────────────────────────────────

describe('calculateDCAPrices', () => {
  // Reference values derived from the O(d²) nested loop in PriceBar.tsx
  // so we can verify the closed-form formula matches exactly.

  test('linear step_scale=1 — matches O(d²) loop output', () => {
    // priceDeviation=2, stepScale=1, referencePrice=100, completedDCAs=0, max=3
    // Level 1: totalDev = 2*1 = 2    → price = 100*(1-0.02) = 98
    // Level 2: totalDev = 2*2 = 4    → price = 100*(1-0.04) = 96
    // Level 3: totalDev = 2*3 = 6    → price = 100*(1-0.06) = 94
    const result = calculateDCAPrices(0, 3, 2.0, 1.0, 100)
    expect(result).toHaveLength(3)
    expect(result[0]).toEqual({ level: 1, price: 98 })
    expect(result[1]).toEqual({ level: 2, price: 96 })
    expect(result[2]).toEqual({ level: 3, price: 94 })
  })

  test('geometric step_scale=1.5 — matches O(d²) loop output', () => {
    // priceDeviation=2, stepScale=1.5, referencePrice=100, completedDCAs=0, max=3
    // Level 1: sum(1.5^i for i=0..0) = 1             → totalDev = 2*1     = 2   → price = 98
    // Level 2: sum(1.5^i for i=0..1) = 1+1.5 = 2.5   → totalDev = 2*2.5  = 5   → price = 95
    // Level 3: sum(1.5^i for i=0..2) = 1+1.5+2.25=4.75→ totalDev = 2*4.75 = 9.5 → price = 90.5
    const result = calculateDCAPrices(0, 3, 2.0, 1.5, 100)
    expect(result).toHaveLength(3)
    expect(result[0].price).toBeCloseTo(98)
    expect(result[1].price).toBeCloseTo(95)
    expect(result[2].price).toBeCloseTo(90.5)
  })

  test('skips already-completed DCA levels', () => {
    // completedDCAs=2 means DCA 1 and 2 are done — only return DCA 3
    const result = calculateDCAPrices(2, 3, 2.0, 1.0, 100)
    expect(result).toHaveLength(1)
    expect(result[0]).toEqual({ level: 3, price: 94 })
  })

  test('returns empty array when all DCA levels completed', () => {
    const result = calculateDCAPrices(3, 3, 2.0, 1.0, 100)
    expect(result).toHaveLength(0)
  })

  test('returns empty array when maxDCAOrders=0', () => {
    const result = calculateDCAPrices(0, 0, 2.0, 1.0, 100)
    expect(result).toHaveLength(0)
  })

  test('level field matches the DCA number, not array index', () => {
    const result = calculateDCAPrices(1, 3, 2.0, 1.0, 100)
    expect(result[0].level).toBe(2)
    expect(result[1].level).toBe(3)
  })

  test('short direction — SO markers sit ABOVE entry', () => {
    // priceDeviation=2, stepScale=1, referencePrice=100, direction=short
    // Level 1: totalDev = 2 → price = 100*(1+0.02) = 102
    // Level 2: totalDev = 4 → price = 100*(1+0.04) = 104
    // Level 3: totalDev = 6 → price = 100*(1+0.06) = 106
    const result = calculateDCAPrices(0, 3, 2.0, 1.0, 100, 'short')
    expect(result).toHaveLength(3)
    expect(result[0]).toEqual({ level: 1, price: 102 })
    expect(result[1]).toEqual({ level: 2, price: 104 })
    expect(result[2]).toEqual({ level: 3, price: 106 })
  })

  test('short direction with geometric step scale', () => {
    const result = calculateDCAPrices(0, 2, 2.0, 1.5, 100, 'short')
    expect(result).toHaveLength(2)
    expect(result[0].price).toBeCloseTo(102)
    expect(result[1].price).toBeCloseTo(105)
  })

  test('defaults to long when direction omitted', () => {
    const result = calculateDCAPrices(0, 1, 2.0, 1.0, 100)
    expect(result[0]).toEqual({ level: 1, price: 98 })
  })
})

describe('formatSafetyOrderLabel', () => {
  test('single level', () => {
    expect(formatSafetyOrderLabel(1, 1)).toBe('Safety Order #1')
    expect(formatSafetyOrderLabel(3, 1)).toBe('Safety Order #3')
  })

  test('two combined levels (cascade)', () => {
    expect(formatSafetyOrderLabel(1, 2)).toBe('Safety Order #1 & #2')
    expect(formatSafetyOrderLabel(2, 2)).toBe('Safety Order #2 & #3')
  })

  test('three or more combined levels use a serial comma', () => {
    expect(formatSafetyOrderLabel(1, 3)).toBe('Safety Order #1, #2, & #3')
    expect(formatSafetyOrderLabel(2, 4)).toBe('Safety Order #2, #3, #4, & #5')
  })

  test('levels < 1 falls back to a single label', () => {
    expect(formatSafetyOrderLabel(1, 0)).toBe('Safety Order #1')
  })
})

describe('estimateNetClosePreview', () => {
  test('nets entry fees and estimated exit fee (calibrated entry)', () => {
    const r = estimateNetClosePreview({
      limitPrice: 2500,
      baseAmount: 1.5,
      quoteSpent: 3000,
      entryFeesQuote: 18,
    })
    expect(r.feeRate).toBeCloseTo(0.006, 12)
    expect(r.grossProceeds).toBeCloseTo(3750, 10)
    expect(r.netProfit).toBeCloseTo(709.5, 8)
    expect(r.netProfitPct).toBeCloseTo(23.5089463221, 8)
  })

  test('falls back to taker rate without recorded entry fees', () => {
    const r = estimateNetClosePreview({
      limitPrice: 2600,
      baseAmount: 2,
      quoteSpent: 5000,
      entryFeesQuote: 0,
    })
    expect(r.feeRate).toBe(SELL_FEE_RATE)
    expect(r.netProfit).toBeCloseTo(168.8, 8)
    expect(r.netProfitPct).toBeCloseTo(3.376, 8)
  })

  test('loss case nets correctly', () => {
    const r = estimateNetClosePreview({
      limitPrice: 1800,
      baseAmount: 0.5,
      quoteSpent: 1000,
      entryFeesQuote: 6,
    })
    expect(r.netProfit).toBeCloseTo(-111.4, 8)
    expect(r.netProfitPct).toBeCloseTo(-11.0735586481, 8)
  })

  test('zero cost basis guards divide-by-zero', () => {
    const r = estimateNetClosePreview({
      limitPrice: 2500,
      baseAmount: 0,
      quoteSpent: 0,
      entryFeesQuote: 0,
    })
    expect(r.netProfit).toBe(0)
    expect(r.netProfitPct).toBe(0)
  })

  test('matches backend calculate_profit fixtures (TSxPY parity)', () => {
    // Expected values generated by backend/app/services/pnl_service.py
    // calculate_profit on identical inputs — the backend is authoritative.
    const cases = [
      { args: { limitPrice: 2500, baseAmount: 1.5, quoteSpent: 3000, entryFeesQuote: 18 },
        profit: 709.5, pct: 23.5089463221 },
      { args: { limitPrice: 2600, baseAmount: 2, quoteSpent: 5000, entryFeesQuote: 0 },
        profit: 168.8, pct: 3.376 },
      { args: { limitPrice: 1800, baseAmount: 0.5, quoteSpent: 1000, entryFeesQuote: 6 },
        profit: -111.4, pct: -11.0735586481 },
    ]
    for (const c of cases) {
      const r = estimateNetClosePreview(c.args)
      expect(r.netProfit).toBeCloseTo(c.profit, 8)
      expect(r.netProfitPct).toBeCloseTo(c.pct, 8)
    }
  })
})

describe('isTakeProfitPrimed', () => {
  test('long glows within the band below the execution price', async () => {
    const { isTakeProfitPrimed } = await import('./positionUtils')
    expect(
      isTakeProfitPrimed({ direction: 'long', entryPrice: 100, currentPrice: 101.8, executionPrice: 102 })
    ).toBe(true)
  })

  test('long stays dark farther away or below entry', async () => {
    const { isTakeProfitPrimed } = await import('./positionUtils')
    const base = { direction: 'long' as const, entryPrice: 100, executionPrice: 102 }
    expect(isTakeProfitPrimed({ ...base, currentPrice: 100.5 })).toBe(false)
    expect(isTakeProfitPrimed({ ...base, currentPrice: 99 })).toBe(false)
    expect(isTakeProfitPrimed({ ...base, currentPrice: 102.5 })).toBe(false)
  })

  test('short mirrors long', async () => {
    const { isTakeProfitPrimed } = await import('./positionUtils')
    const base = { direction: 'short' as const, entryPrice: 100, executionPrice: 98 }
    expect(isTakeProfitPrimed({ ...base, currentPrice: 98.2 })).toBe(true)
    expect(isTakeProfitPrimed({ ...base, currentPrice: 99.5 })).toBe(false)
    expect(isTakeProfitPrimed({ ...base, currentPrice: 101 })).toBe(false)
  })

  test('stays dark when the exit criteria are not met, however close the price', async () => {
    const { isTakeProfitPrimed } = await import('./positionUtils')
    const long = { direction: 'long' as const, entryPrice: 100, currentPrice: 101.8, executionPrice: 102 }
    expect(isTakeProfitPrimed({ ...long, criteriaMet: false })).toBe(false)
    expect(isTakeProfitPrimed({ ...long, criteriaMet: true })).toBe(true)
    const short = { direction: 'short' as const, entryPrice: 100, currentPrice: 98.2, executionPrice: 98 }
    expect(isTakeProfitPrimed({ ...short, criteriaMet: false })).toBe(false)
  })

  test('guards and custom band', async () => {
    const { isTakeProfitPrimed } = await import('./positionUtils')
    const base = { direction: 'long' as const, entryPrice: 100, executionPrice: 102 }
    expect(isTakeProfitPrimed({ ...base, currentPrice: NaN })).toBe(false)
    expect(isTakeProfitPrimed({ ...base, currentPrice: 101.8, executionPrice: 0 })).toBe(false)
    expect(isTakeProfitPrimed({ ...base, currentPrice: 101.8, band: 0.001 })).toBe(false)
    expect(isTakeProfitPrimed({ ...base, currentPrice: 101.8, band: 0.01 })).toBe(true)
  })
})

describe('formatQuoteAmount sub-cent stable amounts', () => {
  test('nonzero stable amounts below $0.01 never render as 0.00', () => {
    expect(formatQuoteAmount(0.0012, 'ETH-USDC')).toBe('0.0012 USDC')
    expect(formatQuoteAmount(0.009, 'BTC-USDT')).toBe('0.009 USDT')
    expect(formatQuoteAmount(0.000001, 'ETH-USDC')).toBe('0.000001 USDC')
  })

  test('zero still renders as 0.00 and normal amounts are unchanged', () => {
    expect(formatQuoteAmount(0, 'ETH-USDC')).toBe('0.00 USDC')
    expect(formatQuoteAmount(100.5678, 'BTC-USDC')).toBe('100.57 USDC')
    expect(formatQuoteAmount(0.001, 'ETH-BTC')).toBe('0.00100000 BTC')
  })

  test('negative sub-cent stable amounts keep the sign', () => {
    expect(formatQuoteAmount(-0.0012, 'ETH-USDC')).toBe('-0.0012 USDC')
  })
})

describe('isExitPending', () => {
  const exitOrder = {
    order_kind: 'Exit',
    side: 'SELL',
    resting_side: 'ask',
    status: 'pending',
    is_post_only: false,
    limit_price: 102,
    filled_base: 0,
    remaining_base: 1,
    fill_pct: 0,
  }

  test('plain open position is not exit-pending', () => {
    expect(isExitPending({} as Position)).toBe(false)
    expect(isExitPending({ closing_via_limit: false, live_orders: [] } as Position)).toBe(false)
  })

  test('closing_via_limit marks the exit as pending', () => {
    expect(isExitPending({ closing_via_limit: true } as Position)).toBe(true)
  })

  test('a live exit order marks the exit as pending', () => {
    expect(isExitPending({ live_orders: [exitOrder] } as unknown as Position)).toBe(true)
  })

  test('exit match is case-insensitive', () => {
    const lower = { ...exitOrder, order_kind: 'exit' }
    expect(isExitPending({ live_orders: [lower] } as unknown as Position)).toBe(true)
  })

  test('entry/safety live orders alone are not an exit', () => {
    const entry = { ...exitOrder, order_kind: 'Entry' }
    const safety = { ...exitOrder, order_kind: 'Safety #1' }
    expect(isExitPending({ live_orders: [entry, safety] } as unknown as Position)).toBe(false)
  })
})

describe('dust remainder', () => {
  test('positive sub-minimum USD value is dust', () => {
    expect(isDustQuoteValue(0.0012)).toBe(true)
    expect(isDustQuoteValue(0.99)).toBe(true)
  })

  test('zero, the minimum, and above-minimum are not dust', () => {
    expect(isDustQuoteValue(0)).toBe(false)
    expect(isDustQuoteValue(1)).toBe(false)
    expect(isDustQuoteValue(50)).toBe(false)
  })

  test('toUsdNotional converts stable 1:1 and BTC via btcUsdPrice', () => {
    expect(toUsdNotional(0.0012, 'USDC')).toBe(0.0012)
    expect(toUsdNotional(0.001, 'BTC', 50000)).toBe(50)
    expect(toUsdNotional(0.5, 'ETH')).toBeNull()
    expect(toUsdNotional(0.5, 'BTC')).toBeNull()
  })

  test('toUsdNotional converts ETH via ethUsdPrice, null when unpriced', () => {
    expect(toUsdNotional(0.5, 'ETH', undefined, 3000)).toBe(1500)
    expect(toUsdNotional(0.5, 'ETH', 50000, 3000)).toBe(1500)
    expect(toUsdNotional(0.5, 'ETH', 50000)).toBeNull()
    expect(toUsdNotional(0.5, 'ETH', undefined, 0)).toBeNull()
  })

  test('dust chip shows the real sub-cent value', () => {
    expect(formatDustLabel(0.0012, 'ETH-USDC')).toBe('Dust • $0.0012 — below minimum')
  })

  test('dust chip never promises an auto-close', () => {
    expect(formatDustLabel(0.0012, 'ETH-USDC')).not.toMatch(/auto-clos/i)
  })

  test('remaining base prefers the unfilled exit amount', () => {
    expect(getRemainingBaseAmount({ total_base_acquired: 2 } as Position)).toBe(2)
    expect(
      getRemainingBaseAmount({
        total_base_acquired: 2,
        limit_order_details: { remaining_amount: 0.5 },
      } as unknown as Position)
    ).toBe(0.5)
  })
})

describe('takeProfitNeedsCriteria (mirrors backend tp mode inference)', () => {
  test('explicit modes', async () => {
    const { takeProfitNeedsCriteria } = await import('./positionUtils')
    expect(takeProfitNeedsCriteria({ take_profit_mode: 'minimum' })).toBe(true)
    expect(takeProfitNeedsCriteria({ take_profit_mode: 'fixed' })).toBe(false)
    expect(takeProfitNeedsCriteria({ take_profit_mode: 'trailing' })).toBe(false)
  })

  test('legacy inference: trailing flag wins, then min_profit_for_conditions, else fixed', async () => {
    const { takeProfitNeedsCriteria } = await import('./positionUtils')
    expect(takeProfitNeedsCriteria({ trailing_take_profit: true, min_profit_for_conditions: 2 })).toBe(false)
    expect(takeProfitNeedsCriteria({ min_profit_for_conditions: 2 })).toBe(true)
    expect(takeProfitNeedsCriteria({})).toBe(false)
  })
})


describe('coverBreakevenPrice (short mirror of feeAdjustedBreakevenPrice)', () => {
  test('cover price where closing nets zero, mirroring backend calculate_profit short branch', async () => {
    const { coverBreakevenPrice } = await import('./positionUtils')
    // sold 1000, base 10, entry fees 6 (0.6% leg): (1000-6)/(10*1.006) ~= 98.8072.
    expect(
      coverBreakevenPrice({ baseSold: 10, soldQuote: 1000, entryFeesQuote: 6 }),
    ).toBeCloseTo(98.8072, 3)
  })

  test('null when uncomputable (no base, fees eat the proceeds, degenerate rate)', async () => {
    const { coverBreakevenPrice } = await import('./positionUtils')
    expect(coverBreakevenPrice({ baseSold: 0, soldQuote: 1000, entryFeesQuote: 6 })).toBeNull()
    expect(coverBreakevenPrice({ baseSold: 10, soldQuote: 5, entryFeesQuote: 6 })).toBeNull()
  })
})

describe('takeProfitFallbackPrice (single converged MP fallback, tp_min_profit_price semantics)', () => {
  test('round-trip fee load: entry*(1+f)(1+t)/(1-f), calibrated from the entry leg paid', async () => {
    const { takeProfitFallbackPrice } = await import('./positionUtils')
    // 100 * 1.006 * 1.02 / 0.994 ~= 103.2309.
    expect(
      takeProfitFallbackPrice({ entryPrice: 100, targetPct: 2, quoteSpent: 1000, entryFeesQuote: 6 }),
    ).toBeCloseTo(103.2309, 3)
  })

  test('flat taker fallback when the position recorded no entry fee', async () => {
    const { takeProfitFallbackPrice } = await import('./positionUtils')
    expect(
      takeProfitFallbackPrice({ entryPrice: 100, targetPct: 2, quoteSpent: 100 }),
    ).toBeCloseTo(103.2309, 3)
  })
})

describe('fxFillSpan (fx canvas starts the earned fill at breakeven)', () => {
  test('longs: profit spans breakeven->current, fee zone paints nothing, loss unchanged', async () => {
    const { fxFillSpan } = await import('./positionUtils')
    expect(fxFillSpan({ entryPosition: 10, currentPosition: 80, breakevenPosition: 40, direction: 'long' }))
      .toEqual({ start: 40, width: 40 })
    expect(fxFillSpan({ entryPosition: 10, currentPosition: 30, breakevenPosition: 40, direction: 'long' }))
      .toEqual({ start: 40, width: 0 })
    expect(fxFillSpan({ entryPosition: 50, currentPosition: 20, breakevenPosition: 70, direction: 'long' }))
      .toEqual({ start: 20, width: 30 })
  })

  test('shorts: mirrored; null breakeven keeps entry->current', async () => {
    const { fxFillSpan } = await import('./positionUtils')
    expect(fxFillSpan({ entryPosition: 80, currentPosition: 20, breakevenPosition: 60, direction: 'short' }))
      .toEqual({ start: 20, width: 40 })
    expect(fxFillSpan({ entryPosition: 80, currentPosition: 70, breakevenPosition: 60, direction: 'short' }))
      .toEqual({ start: 60, width: 0 })
    expect(fxFillSpan({ entryPosition: 10, currentPosition: 80, breakevenPosition: null, direction: 'long' }))
      .toEqual({ start: 10, width: 70 })
  })
})

describe('beLabelHidden (BE label yields to crowded below-bar neighbors)', () => {
  test('visible when clear of current/target labels', async () => {
    const { beLabelHidden } = await import('./positionUtils')
    expect(beLabelHidden(62, [50, 82])).toBe(false)
  })

  test('hidden within the label gap of any below-bar neighbor', async () => {
    const { beLabelHidden } = await import('./positionUtils')
    expect(beLabelHidden(62, [55])).toBe(true)
    expect(beLabelHidden(62, [50, 71])).toBe(false)
    expect(beLabelHidden(62, [])).toBe(false)
  })

  test('SO ticks use the tighter graze gap', async () => {
    const { beLabelHidden, BE_SO_GAP } = await import('./positionUtils')
    expect(BE_SO_GAP).toBe(4)
    expect(beLabelHidden(62, [58.5], BE_SO_GAP)).toBe(true)
    expect(beLabelHidden(62, [55], BE_SO_GAP)).toBe(false)
  })
})

describe('priceBarLabelShift (edge labels hang inward, never bleed off the card)', () => {
  test('left-edge markers shift the label right of the tick', async () => {
    const { priceBarLabelShift } = await import('./positionUtils')
    expect(priceBarLabelShift(0)).toBe('translateX(50%)')
    expect(priceBarLabelShift(10)).toBe('translateX(50%)')
    expect(priceBarLabelShift(20)).toBe('translateX(50%)')
  })

  test('right-edge markers shift the label left of the tick', async () => {
    const { priceBarLabelShift } = await import('./positionUtils')
    expect(priceBarLabelShift(80)).toBe('translateX(-50%)')
    expect(priceBarLabelShift(90)).toBe('translateX(-50%)')
    expect(priceBarLabelShift(100)).toBe('translateX(-50%)')
  })

  test('mid-track markers keep the label centered (no shift)', async () => {
    const { priceBarLabelShift } = await import('./positionUtils')
    expect(priceBarLabelShift(21)).toBeUndefined()
    expect(priceBarLabelShift(50)).toBeUndefined()
    expect(priceBarLabelShift(79)).toBeUndefined()
  })
})
