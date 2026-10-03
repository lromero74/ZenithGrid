import { beforeEach, describe, expect, test } from 'vitest'
import { loadLogScalePref, saveLogScalePref, symlog, symlogInverse } from './symlog'

describe('symlog', () => {
  test('zero maps to zero', () => {
    expect(symlog(0)).toBe(0)
    expect(symlogInverse(0)).toBe(0)
  })
  test('is odd-symmetric for negatives', () => {
    expect(symlog(-99)).toBeCloseTo(-symlog(99))
    expect(symlog(99)).toBeCloseTo(2)
  })
  test('round-trips positives, negatives, tiny values with scale', () => {
    for (const [x, c] of [[12.34, 1], [-250, 1], [0.000004, 1e-6], [-0.0002, 1e-6]] as const) {
      expect(symlogInverse(symlog(x, c), c)).toBeCloseTo(x, 9)
    }
  })
  test('non-finite input is 0', () => {
    expect(symlog(NaN)).toBe(0)
  })
})

describe('log scale preference', () => {
  beforeEach(() => localStorage.clear())
  test('defaults to linear (false)', () => {
    expect(loadLogScalePref()).toBe(false)
  })
  test('persists toggle', () => {
    saveLogScalePref(true)
    expect(loadLogScalePref()).toBe(true)
    saveLogScalePref(false)
    expect(loadLogScalePref()).toBe(false)
  })
})
