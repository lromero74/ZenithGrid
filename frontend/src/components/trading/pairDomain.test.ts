import { describe, expect, test } from 'vitest'
import { pairDomain, pairTicks } from './pairDomain'

/**
 * Characterisation tests for the helpers 991d50acd added inline to
 * PnLChart.tsx: one symmetric range per currency so zero sits at the same
 * vertical position on both axes. Written BEFORE the extraction so the
 * behaviour below is pinned by an oracle, not re-derived from the new file.
 */
describe('pairDomain', () => {
  test('happy: returns a symmetric range around zero sized by the largest magnitude', () => {
    expect(pairDomain([1, 2, 3])).toEqual([-3, 3])
    expect(pairDomain([-5, 2])).toEqual([-5, 5])
    expect(pairDomain([0.25])).toEqual([-0.25, 0.25])
  })

  test('happy: the range always contains zero and is exactly symmetric', () => {
    for (const values of [[7], [-7], [1, -4, 2.5], []]) {
      const [min, max] = pairDomain(values)
      expect(min).toBe(-max)
      expect(min).toBeLessThanOrEqual(0)
      expect(max).toBeGreaterThanOrEqual(0)
    }
  })

  test('edge: an all-zero or empty series still yields a usable non-degenerate range', () => {
    expect(pairDomain([])).toEqual([-1, 1])
    expect(pairDomain([0, 0, 0])).toEqual([-1, 1])
  })

  test('edge: a non-zero but tiny extent is kept rather than snapped to the fallback', () => {
    expect(pairDomain([1e-9])).toEqual([-1e-9, 1e-9])
    expect(pairDomain([-0.004])).toEqual([-0.004, 0.004])
  })

  test('failure: non-finite points are ignored instead of poisoning the range with NaN', () => {
    expect(pairDomain([NaN, Infinity, -Infinity, 2])).toEqual([-2, 2])
    expect(pairDomain([NaN, Infinity])).toEqual([-1, 1])
  })

  test('failure: never throws and always returns finite bounds', () => {
    for (const values of [[], [NaN], [Infinity], [-Infinity], [NaN, 3, Infinity]]) {
      const [min, max] = pairDomain(values)
      expect(Number.isFinite(min)).toBe(true)
      expect(Number.isFinite(max)).toBe(true)
    }
  })
})

describe('pairTicks', () => {
  test('happy: five ticks with the midpoint pinned at zero', () => {
    expect(pairTicks([-3, 3])).toEqual([-3, -1.5, 0, 1.5, 3])
  })

  test('edge: a degenerate domain still produces five ticks', () => {
    expect(pairTicks([0, 0])).toEqual([0, 0, 0, 0, 0])
  })

  test('edge: an asymmetric domain is passed through arithmetically, not clamped', () => {
    expect(pairTicks([-4, 2])).toEqual([-4, -2, 0, 1, 2])
  })
})
