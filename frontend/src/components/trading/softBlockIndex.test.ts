import { describe, expect, test } from 'vitest'
import {
  houseBreadth,
  houseComposite,
  houseIndexSeries,
  probationSpread,
  type SoftBlockPair,
} from './softBlockIndex'

const pairs: SoftBlockPair[] = [
  { product_id: 'BEST-USD', pnl_usd: 10, rank: 4, blocked: false },
  { product_id: 'MID-USD', pnl_usd: -5, rank: 3, blocked: false },
  { product_id: 'WORSE-USD', pnl_usd: -50, rank: 2, blocked: true },
  { product_id: 'WORST-USD', pnl_usd: -120.5, rank: 1, blocked: true },
]

describe('houseComposite', () => {
  test('empty input yields null (no invented baseline)', () => {
    expect(houseComposite([])).toBeNull()
  })
  test('single pair equals its own pnl', () => {
    expect(houseComposite([{ product_id: 'A-USD', pnl_usd: 42, rank: 1, blocked: false }])).toBe(42)
  })
  test('equal-weighted mean of per-pair pnl', () => {
    expect(houseComposite(pairs)).toBeCloseTo((10 - 5 - 50 - 120.5) / 4, 10)
  })
})

describe('houseBreadth', () => {
  test('empty input is 0 of 0', () => {
    expect(houseBreadth([])).toEqual({ green: 0, total: 0 })
  })
  test('counts strictly positive pnl as green', () => {
    expect(houseBreadth(pairs)).toEqual({ green: 1, total: 4 })
  })
  test('negative-only yields none green', () => {
    expect(
      houseBreadth([
        { product_id: 'A-USD', pnl_usd: -1, rank: 2, blocked: false },
        { product_id: 'B-USD', pnl_usd: -2, rank: 1, blocked: true },
      ]),
    ).toEqual({ green: 0, total: 2 })
  })
  test('zero pnl is not green', () => {
    expect(
      houseBreadth([{ product_id: 'A-USD', pnl_usd: 0, rank: 1, blocked: false }]),
    ).toEqual({ green: 0, total: 1 })
  })
})

describe('probationSpread', () => {
  test('empty input yields nulls', () => {
    expect(probationSpread([])).toEqual({ blockedAvg: null, unblockedAvg: null, spread: null })
  })
  test('blocked avg minus unblocked avg (cohorts from the blocked flag, not rank)', () => {
    // blocked: (-50 + -120.5)/2 = -85.25; unblocked: (10 + -5)/2 = 2.5
    expect(probationSpread(pairs)).toEqual({
      blockedAvg: -85.25,
      unblockedAvg: 2.5,
      spread: -87.75,
    })
  })
  test('all-blocked leaves unblocked null and spread null', () => {
    expect(
      probationSpread([
        { product_id: 'A-USD', pnl_usd: -1, rank: 2, blocked: true },
        { product_id: 'B-USD', pnl_usd: -1, rank: 1, blocked: true },
      ]),
    ).toEqual({ blockedAvg: -1, unblockedAvg: null, spread: null })
  })
  test('none blocked leaves blocked null and spread null', () => {
    expect(
      probationSpread([{ product_id: 'A-USD', pnl_usd: 5, rank: 1, blocked: false }]),
    ).toEqual({ blockedAvg: null, unblockedAvg: 5, spread: null })
  })
  test('ties in pnl do not disturb the cohort means', () => {
    expect(
      probationSpread([
        { product_id: 'A-USD', pnl_usd: -10, rank: 2, blocked: false },
        { product_id: 'B-USD', pnl_usd: -10, rank: 1, blocked: true },
      ]),
    ).toEqual({ blockedAvg: -10, unblockedAvg: -10, spread: 0 })
  })
})

describe('houseIndexSeries', () => {
  test('empty input yields no points', () => {
    expect(houseIndexSeries([])).toEqual([])
  })
  test('single pair yields its own pnl', () => {
    expect(
      houseIndexSeries([{ product_id: 'A-USD', pnl_usd: 42, rank: 1, blocked: false }]),
    ).toEqual([42])
  })
  test('cumulative best-first so the sparkline answers "is my market up"', () => {
    // best-first order: 10, -5, -50, -120.5 -> cumulative 10, 5, -45, -165.5
    expect(houseIndexSeries(pairs)).toEqual([10, 5, -45, -165.5])
  })
  test('non-finite pnl never poisons the composite, series, or spread', () => {
    const dirty: SoftBlockPair[] = [
      { product_id: 'OK-USD', pnl_usd: 10, rank: 2, blocked: false },
      { product_id: 'NAN-USD', pnl_usd: NaN, rank: 1, blocked: true },
      { product_id: 'INF-USD', pnl_usd: Infinity, rank: 3, blocked: false },
    ]
    expect(houseComposite(dirty)).toBe(10)
    expect(houseIndexSeries(dirty)).toEqual([10])
    const spread = probationSpread(dirty)
    expect(spread.blockedAvg).toBeNull()
    expect(spread.unblockedAvg).toBe(10)
    expect(spread.spread).toBeNull()
    expect(houseComposite([
      { product_id: 'NAN-USD', pnl_usd: NaN, rank: 1, blocked: false },
    ])).toBeNull()
  })
})
