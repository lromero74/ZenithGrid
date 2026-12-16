import { describe, test, expect } from 'vitest'
import { calculateDCABudget } from './DCABudgetConfigForm.helpers'

// Parity pins with the backend authority:
// backend/app/strategies/safety_order_calculator.py::calculate_safety_order_size
//   SO_i = base * (safety_order_percentage / 100) * scale^(i-1)   [percentage_of_base]
//   SO_i = base * scale^(i-1)                                    [fixed + auto-calculate]
// and get_total_multiplier for the budget divisor.
describe('calculateDCABudget safety-order coefficient parity', () => {
  test('defaults (5 SOs, scale 1.0, 50% of base): base = perDeal / 3.5', () => {
    // totalBudget = 3500 * 100% = 3500; perDeal = 3500 / 1 = 3500
    // backend multiplier = 1 + 0.5 * 5 = 3.5 → base = 1000, each SO = 500
    const b = calculateDCABudget(3500, 100, 1, 5, 1.0, 1)
    expect(b.baseOrderSize).toBeCloseTo(1000, 6)
    expect(b.safetyOrders).toHaveLength(5)
    expect(b.safetyOrders[0].size).toBeCloseTo(500, 6)
    expect(b.totalCapitalPerDeal).toBeCloseTo(3500, 6)
  })

  test('explicit percentage and type args match backend formula', () => {
    const b = calculateDCABudget(3500, 100, 1, 5, 1.0, 1, 50, 'percentage_of_base')
    expect(b.baseOrderSize).toBeCloseTo(1000, 6)
    expect(b.safetyOrders[0].size).toBeCloseTo(500, 6)
  })

  test('scaled ladder: 100% of base, scale 2, 2 SOs → multiplier 4.0', () => {
    // 1 + 1.0 * (2^2 - 1) / (2 - 1) = 4 → base = 400/4 = 100; SO = 100, 200
    const b = calculateDCABudget(400, 100, 1, 2, 2.0, 1, 100, 'percentage_of_base')
    expect(b.baseOrderSize).toBeCloseTo(100, 6)
    expect(b.safetyOrders[0].size).toBeCloseTo(100, 6)
    expect(b.safetyOrders[1].size).toBeCloseTo(200, 6)
  })

  test('fixed safety type sizes SOs at base (auto-calculate style)', () => {
    // multiplier = 1 + 5 = 6 → base = 600/6 = 100; each SO = 100
    const b = calculateDCABudget(600, 100, 1, 5, 1.0, 1, 50, 'fixed')
    expect(b.baseOrderSize).toBeCloseTo(100, 6)
    expect(b.safetyOrders[0].size).toBeCloseTo(100, 6)
  })
})
