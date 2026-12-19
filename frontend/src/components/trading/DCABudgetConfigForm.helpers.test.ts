import { describe, test, expect } from 'vitest'
import { calculateDCABudget } from './DCABudgetConfigForm.helpers'
import { getDCAMultiplier } from '../bots/botUtils'

// Parity pins with the backend authority:
// backend/app/strategies/safety_order_calculator.py::calculate_safety_order_size
//   SO_i = base * (safety_order_percentage / 100) * scale^(i-1)   [percentage_of_base]
//   SO_i = base * scale^(i-1)                                    [fixed + auto-calculate]
// and get_total_multiplier for the budget divisor.
describe('calculateDCABudget safety-order coefficient parity', () => {
  test('defaults (5 SOs, scale 1.0, 50% of base): base = perDeal / 3.5', () => {
    // totalBudget = 3500 * 100% = 3500; perDeal = 3500 / 1 = 3500
    // backend multiplier = 1 + 0.5 * 5 = 3.5 → base = 1000, each SO = 500
    const b = calculateDCABudget(3500, 100, 1, 5, 1.0, 1)!
    expect(b.baseOrderSize).toBeCloseTo(1000, 6)
    expect(b.safetyOrders).toHaveLength(5)
    expect(b.safetyOrders[0].size).toBeCloseTo(500, 6)
    expect(b.totalCapitalPerDeal).toBeCloseTo(3500, 6)
  })

  test('explicit percentage and type args match backend formula', () => {
    const b = calculateDCABudget(3500, 100, 1, 5, 1.0, 1, 50, 'percentage_of_base')!
    expect(b.baseOrderSize).toBeCloseTo(1000, 6)
    expect(b.safetyOrders[0].size).toBeCloseTo(500, 6)
  })

  test('scaled ladder: 100% of base, scale 2, 2 SOs → multiplier 4.0', () => {
    // 1 + 1.0 * (2^2 - 1) / (2 - 1) = 4 → base = 400/4 = 100; SO = 100, 200
    const b = calculateDCABudget(400, 100, 1, 2, 2.0, 1, 100, 'percentage_of_base')!
    expect(b.baseOrderSize).toBeCloseTo(100, 6)
    expect(b.safetyOrders[0].size).toBeCloseTo(100, 6)
    expect(b.safetyOrders[1].size).toBeCloseTo(200, 6)
  })

  test('fixed safety type sizes SOs at base (auto-calculate style)', () => {
    // multiplier = 1 + 5 = 6 → base = 600/6 = 100; each SO = 100
    const b = calculateDCABudget(600, 100, 1, 5, 1.0, 1, 50, 'fixed')!
    expect(b.baseOrderSize).toBeCloseTo(100, 6)
    expect(b.safetyOrders[0].size).toBeCloseTo(100, 6)
  })
})

describe('calculateDCABudget multiplier dedup (M5)', () => {
  // The breakdown's divisor must BE getDCAMultiplier — one
  // implementation of the ladder total, not a second copy.
  test.each([
    ['percentage_of_base', 1.0, 5, 50],
    ['percentage_of_base', 2.0, 3, 100],
    ['percentage_of_base', 1.5, 8, 25],
    ['fixed', 1.0, 5, 50],
    ['fixed', 1.8, 4, 50],
    ['fixed_btc', 2.0, 2, 50],
    ['unknown_type', 1.3, 6, 50],
  ])('base = perDeal / getDCAMultiplier (%s, scale %s, %i SOs)', (type, scale, n, pct) => {
    const b = calculateDCABudget(10000, 50, 2, n, scale, 1, pct, type)!
    const multiplier = getDCAMultiplier({
      max_safety_orders: n,
      safety_order_volume_scale: scale,
      safety_order_type: type,
      safety_order_percentage: pct,
    })
    expect(b.baseOrderSize).toBeCloseTo(2500 / multiplier, 6)
  })
})

describe('calculateDCABudget zero budget (L2)', () => {
  // Like calculateSoftCeiling's null contract: no budget means the
  // breakdown is not computable — never a minimum-enforced fiction.
  test('zero budget percentage returns null', () => {
    expect(calculateDCABudget(3500, 0, 1, 5, 1.0, 10)).toBeNull()
  })

  test('zero aggregate value returns null', () => {
    expect(calculateDCABudget(0, 50, 1, 5, 1.0, 10)).toBeNull()
  })
})
