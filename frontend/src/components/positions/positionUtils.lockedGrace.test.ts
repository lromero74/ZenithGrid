/**
 * lockedPlanGraceLevels — frontend mirror of the engine's
 * target_price_from_plan (backend/app/strategies/safety_order_spacing.py).
 *
 * Stored targets win; levels added after the lock (e.g. grace orders) derive
 * from the locked plan's frozen base_deviation_pct / step_scale.
 */
import { describe, test, expect } from 'vitest'
import { lockedPlanGraceLevels } from './positionUtils'
import type { SafetyOrderPlan } from '../../types'

// Entry 100, base_dev 2.0, scale 1.0, long: level n -> 100 - 2n.
const plan = (overrides = {}) =>
  ({
    locked: true,
    entry_price: 100,
    base_deviation_pct: 2.0,
    step_scale: 1.0,
    direction: 'long',
    max_safety_orders: 5,
    targets: [1, 2, 3, 4, 5].map((n) => ({
      order_number: n,
      deviation_pct: 2 * n,
      price: 100 - 2 * n,
    })),
    ...overrides,
  }) as SafetyOrderPlan

describe('lockedPlanGraceLevels', () => {
  test('derives levels beyond the locked ladder up to the effective max', () => {
    const levels = lockedPlanGraceLevels(plan(), 0, 12, 100, 'long')
    expect(levels.map((l) => l.level)).toEqual([6, 7, 8, 9, 10, 11, 12])
    // Geometric series with scale 1.0: total_dev = base_dev * n.
    expect(levels[0].price).toBeCloseTo(88, 10)
    expect(levels[levels.length - 1].price).toBeCloseTo(76, 10)
  })

  test('skips stored and already-triggered levels, keeps stored prices intact', () => {
    const levels = lockedPlanGraceLevels(plan(), 3, 8, 100, 'long')
    // 4 and 5 are stored (win as-is, so not derived); 6..8 derive.
    expect(levels.map((l) => l.level)).toEqual([6, 7, 8])
    expect(levels.map((l) => l.price)).toEqual([88, 86, 84])
  })

  test('returns [] when the locked ladder already covers the effective max', () => {
    expect(lockedPlanGraceLevels(plan(), 0, 5, 100, 'long')).toEqual([])
    expect(lockedPlanGraceLevels(plan(), 0, 3, 100, 'long')).toEqual([])
  })

  test('applies step_scale as the cumulative geometric series', () => {
    const scaled = plan({ step_scale: 1.5 })
    const levels = lockedPlanGraceLevels(scaled, 5, 6, 100, 'long')
    expect(levels).toHaveLength(1)
    // total_dev = 2 * (1.5^6 - 1) / (1.5 - 1) = 4 * (11.390625 - 1).
    const totalDev = 4 * (Math.pow(1.5, 6) - 1)
    expect(levels[0].price).toBeCloseTo(100 * (1 - totalDev / 100), 10)
  })

  test('short direction mirrors above entry', () => {
    const short = plan({ direction: 'short' })
    const levels = lockedPlanGraceLevels(short, 5, 6, 100, 'short')
    expect(levels).toHaveLength(1)
    expect(levels[0].price).toBeCloseTo(112, 10)
  })

  test('falls back to the plan entry price when no reference is passed', () => {
    const levels = lockedPlanGraceLevels(plan(), 5, 6, NaN, 'long')
    expect(levels).toHaveLength(1)
    expect(levels[0].price).toBeCloseTo(88, 10)
  })

  test('missing base_deviation_pct falls back to stored-targets-only', () => {
    const noBase = plan({ base_deviation_pct: undefined })
    expect(lockedPlanGraceLevels(noBase, 0, 12, 100, 'long')).toEqual([])
  })

  test('garbage params never crash and yield no derived levels', () => {
    const badScale = plan({ step_scale: Number.NaN })
    expect(lockedPlanGraceLevels(badScale, 0, 12, 100, 'long')).toEqual([])
    const badEntry = plan({ entry_price: undefined })
    expect(lockedPlanGraceLevels(badEntry, 0, 12, -5, 'long')).toEqual([])
    expect(lockedPlanGraceLevels(plan(), 0, 12, 100, 'long')).not.toEqual([])
  })

  test('no plan yields no derived levels', () => {
    expect(lockedPlanGraceLevels(null, 0, 12, 100, 'long')).toEqual([])
    expect(lockedPlanGraceLevels(undefined, 0, 12, 100, 'long')).toEqual([])
  })
})
