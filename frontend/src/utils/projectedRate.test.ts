import { describe, expect, test } from 'vitest'
import {
  DEFAULT_RATE_BASIS, parseRateBasis, projectedRatePct, rateDenominator, rateUnavailableReason, compoundedReturnUsd, periodCapitalBasis,
} from './projectedRate'

describe('projectedRate', () => {
  test('happy path: net deposits basis', () => {
    const d = rateDenominator('net_deposits', 1000, 1500)
    expect(d).toBe(1000)
    expect(projectedRatePct(10, d)).toBeCloseTo(1)
  })

  test.each([0, -50])('net deposits %s is not computable, no fallback to current value', (nd) => {
    expect(rateDenominator('net_deposits', nd, 1500)).toBeNull()
    expect(projectedRatePct(10, rateDenominator('net_deposits', nd, 1500))).toBeNull()
  })

  test('missing data is not computable', () => {
    expect(rateDenominator('net_deposits', undefined, 1500)).toBeNull()
    expect(rateDenominator('current_value', 1000, null)).toBeNull()
    expect(rateDenominator('net_deposits', NaN, 1500)).toBeNull()
    expect(projectedRatePct(NaN, 100)).toBeNull()
    expect(projectedRatePct(5, 0)).toBeNull()
  })

  test('switching basis changes the rate', () => {
    const nd = projectedRatePct(10, rateDenominator('net_deposits', 1000, 2000))
    const cv = projectedRatePct(10, rateDenominator('current_value', 1000, 2000))
    expect(nd).toBeCloseTo(1)
    expect(cv).toBeCloseTo(0.5)
  })

  test('parseRateBasis defaults to net deposits', () => {
    expect(DEFAULT_RATE_BASIS).toBe('net_deposits')
    expect(parseRateBasis(null)).toBe('net_deposits')
    expect(parseRateBasis('junk')).toBe('net_deposits')
    expect(parseRateBasis('current_value')).toBe('current_value')
  })

  test('compounds on current value regardless of net deposits', () => {
    expect(compoundedReturnUsd(10, 1000, 7)).toBeCloseTo(1000 * (Math.pow(1.01, 7) - 1))
    expect(compoundedReturnUsd(10, 0, 7)).toBeNull()
    expect(compoundedReturnUsd(10, undefined, 7)).toBeNull()
    expect(compoundedReturnUsd(NaN, 1000, 7)).toBeNull()
  })

  test('period capital basis = window-start value + in-window net transfers', () => {
    expect(periodCapitalBasis(5000, 1200)).toBe(6200)
    // withdrawals exceed deposits in the window but the start value keeps the basis positive
    expect(periodCapitalBasis(5000, -1809.73)).toBeCloseTo(3190.27)
    expect(periodCapitalBasis(undefined, 100)).toBeNull()
    expect(periodCapitalBasis(100, null)).toBeNull()
  })

  test('neutral reason text for non-positive, missing and current-value cases', () => {
    expect(rateUnavailableReason('net_deposits', -50, (n) => `$${n}`)).toBe(
      'Not computable: recorded net deposits are $-50 (\u2264 0); check Transfers')
    expect(rateUnavailableReason('net_deposits', undefined)).toBe('Net deposits not loaded yet')
    expect(rateUnavailableReason('current_value')).toContain('current account value')
  })
})
