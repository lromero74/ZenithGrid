import { describe, test, expect } from 'vitest'
import { personalityFor, seedFromId } from './personality'
import { DEFAULT_PRICE_BAR_EFFECTS } from '../priceBarEffects'
import { FxSim, layoutFor } from './sim'

describe('seedFromId', () => {
  test('stable for the same id, different across ids', () => {
    expect(seedFromId(609)).toBe(seedFromId(609))
    expect(seedFromId(609)).not.toBe(seedFromId(149))
    expect(seedFromId('ROBO-USD')).toBe(seedFromId('ROBO-USD'))
  })
  test('garbage falls back to a fixed seed instead of NaN', () => {
    expect(Number.isFinite(seedFromId(undefined))).toBe(true)
    expect(Number.isFinite(seedFromId(Number.NaN))).toBe(true)
    expect(seedFromId(null)).toBe(seedFromId(undefined))
  })
})

describe('personalityFor', () => {
  test('deterministic per seed, varied across seeds', () => {
    expect(personalityFor(7)).toEqual(personalityFor(7))
    const seen = new Set(Array.from({ length: 30 }, (_, i) => JSON.stringify(personalityFor(i + 1))))
    expect(seen.size).toBeGreaterThan(25)
  })
  test('every knob stays inside its bounds (the approved look is only nudged)', () => {
    for (let s = 1; s <= 200; s++) {
      const p = personalityFor(s)
      expect(p.icicleDensity).toBeGreaterThanOrEqual(0.7)
      expect(p.icicleDensity).toBeLessThanOrEqual(1.35)
      expect(p.icicleLen).toBeGreaterThanOrEqual(0.75)
      expect(p.icicleLen).toBeLessThanOrEqual(1.3)
      expect(p.frostBias).toBeGreaterThanOrEqual(0.7)
      expect(p.frostBias).toBeLessThanOrEqual(1.3)
      expect(p.tipExp).toBeGreaterThanOrEqual(1.8)
      expect(p.tipExp).toBeLessThanOrEqual(2.8)
      expect([1, 2, 3]).toContain(p.crackCount)
      expect(p.crackAt).toHaveLength(p.crackCount)
      expect(p.crackLen).toBeGreaterThanOrEqual(4)
      expect(p.crackLen).toBeLessThanOrEqual(8)
      expect(p.tongueScale).toBeGreaterThanOrEqual(0.25)
      expect(p.tongueScale).toBeLessThanOrEqual(0.5)
      expect(p.coolMul).toBeGreaterThanOrEqual(0.85)
      expect(p.coolMul).toBeLessThanOrEqual(1.2)
      expect(p.emberMul).toBeGreaterThanOrEqual(0.6)
      expect(p.emberMul).toBeLessThanOrEqual(1.5)
      expect(p.hotSpots).toHaveLength(2)
      for (const h of p.hotSpots) {
        expect(h.at).toBeGreaterThanOrEqual(0)
        expect(h.at).toBeLessThanOrEqual(1)
        expect(h.amp).toBeGreaterThanOrEqual(0.12)
        expect(h.amp).toBeLessThanOrEqual(0.35)
        expect(h.width).toBeGreaterThanOrEqual(0.08)
        expect(h.width).toBeLessThanOrEqual(0.2)
      }
    }
  })
})

describe('bars differ by seed', () => {
  const FX = { ...DEFAULT_PRICE_BAR_EFFECTS, enabled: true }
  function frame(seed: number, loss: boolean): Uint8ClampedArray {
    let k = 0
    const rng = () => ((k = (k * 1664525 + 1013904223) >>> 0) / 4294967296)
    const sim = new FxSim(rng)
    sim.configure(layoutFor(940, loss, FX))
    const d = new Uint8ClampedArray(sim.cols * sim.rows * 4)
    const intensity = loss
      ? { loss: true, glow: 0, fire: 0, heat: 0, depth: 0.9 }
      : { loss: false, glow: 1, fire: 1, heat: 0.7, depth: 0 }
    sim.paint(d, { cx0: 14, cx1: 205, intensity, seed }, FX, 0, 24)
    return d
  }
  test('ice: same seed identical, different seeds differ', () => {
    expect(Array.from(frame(5, true))).toEqual(Array.from(frame(5, true)))
    expect(Array.from(frame(5, true))).not.toEqual(Array.from(frame(6, true)))
  })
  test('fire: same seed identical, different seeds differ', () => {
    expect(Array.from(frame(5, false))).toEqual(Array.from(frame(5, false)))
    expect(Array.from(frame(5, false))).not.toEqual(Array.from(frame(6, false)))
  })
})
