import { describe, expect, test } from 'vitest'
import {
  DEFAULT_RATE_BASIS, parseRateBasis, projectedRatePct, rateDenominator, rateUnavailableReason,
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

  test('reason text names the basis', () => {
    expect(rateUnavailableReason('net_deposits')).toContain('net deposits')
    expect(rateUnavailableReason('current_value')).toContain('current account value')
  })
})
