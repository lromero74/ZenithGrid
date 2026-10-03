import { describe, test, expect } from 'vitest'
import { DEFAULT_PRICE_BAR_EFFECTS as FX } from '../priceBarEffects'
import { intensities } from './ramps'
import { FxSim, layoutFor, snowSwayX } from './sim'
import { selectAnimated } from './fxLoop'
import type { FxInstance } from './fxLoop'

function seeded(): () => number {
  let s = 12345
  return () => {
    s = (s * 1664525 + 1013904223) % 4294967296
    return s / 4294967296
  }
}
const alpha = (d: Uint8ClampedArray, cols: number, x: number, y: number) => d[(y * cols + x) * 4 + 3]

describe('FxSim', () => {
  test('fire paints only inside the fill; flames rise above; no rows below the bar', () => {
    const sim = new FxSim(seeded())
    sim.configure(layoutFor(200, false, FX))
    const d = new Uint8ClampedArray(sim.cols * sim.rows * 4)
    const cx0 = 10
    const cx1 = 30
    sim.paint(d, { cx0, cx1, intensity: intensities(true, 4, 0, true), seed: 5 }, FX, 0, 24)
    let flame = 0
    for (let y = 0; y < sim.rows; y++) {
      for (let x = 0; x < sim.cols; x++) {
        if (alpha(d, sim.cols, x, y)) {
          expect(x).toBeGreaterThanOrEqual(cx0)
          expect(x).toBeLessThanOrEqual(cx1)
          if (y < sim.above) flame++
        }
      }
    }
    expect(flame).toBeGreaterThan(0)
    expect(sim.rows).toBe(sim.above + sim.barRows)
  })

  test('ice stays inside the fill; icicles weighted toward the left (price) tip', () => {
    const sim = new FxSim(seeded())
    sim.configure(layoutFor(400, true, FX))
    const d = new Uint8ClampedArray(sim.cols * sim.rows * 4)
    const cx0 = 20
    const cx1 = 80
    sim.paint(d, { cx0, cx1, intensity: intensities(false, 0, 1, true), seed: 11 }, FX, 0)
    const below = sim.above + sim.barRows
    let left = 0
    let right = 0
    for (let y = 0; y < sim.rows; y++) {
      for (let x = 0; x < sim.cols; x++) {
        if (!alpha(d, sim.cols, x, y)) continue
        expect(x).toBeGreaterThanOrEqual(cx0)
        expect(x).toBeLessThanOrEqual(cx1)
        if (y >= below) {
          if (x < (cx0 + cx1) / 2) left++
          else right++
        }
      }
    }
    expect(left).toBeGreaterThan(right)
  })

  test('below the fire threshold only the plain bar rows are painted', () => {
    const sim = new FxSim(seeded())
    sim.configure(layoutFor(200, false, FX))
    const d = new Uint8ClampedArray(sim.cols * sim.rows * 4)
    sim.paint(d, { cx0: 5, cx1: 20, intensity: intensities(true, 1, 0, true), seed: 1 }, FX, 3)
    for (let y = 0; y < sim.above; y++) {
      for (let x = 0; x < sim.cols; x++) expect(alpha(d, sim.cols, x, y)).toBe(0)
    }
  })

  test('tick caps catch-up steps and ignores negative dt', () => {
    const sim = new FxSim(seeded())
    expect(sim.tick(5, 1)).toBeLessThanOrEqual(4)
    expect(sim.tick(-1, 1)).toBe(0)
  })
})

describe('selectAnimated', () => {
  const mk = (p: number, visible = true): FxInstance => ({ visible, priority: () => p, render: () => undefined })
  test('caps at N by priority and skips off-screen', () => {
    const sel = selectAnimated([mk(1), mk(5), mk(3), mk(9, false), mk(4)], 2)
    expect(sel.map((i) => i.priority())).toEqual([5, 4])
  })
})

describe('snowSwayX', () => {
  test('a falling flake sways around its column and never drifts away from it', () => {
    for (const phase of [0, 1.3, 2.9, 4.4]) {
      let left = false
      let right = false
      for (let y = 0; y <= 40; y += 0.25) {
        const x = snowSwayX(20, y, phase)
        expect(Math.abs(x - 20)).toBeLessThanOrEqual(1)
        if (x < 19.6) left = true
        if (x > 20.4) right = true
      }
      // it actually sways both ways (not straight down, not a one-way slide)
      expect(left && right).toBe(true)
    }
  })

  test('same inputs give the same position (deterministic, no hidden state)', () => {
    expect(snowSwayX(7.5, 3.2, 0.8)).toBe(snowSwayX(7.5, 3.2, 0.8))
  })
})
