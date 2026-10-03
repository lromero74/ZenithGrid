import { describe, test, expect } from 'vitest'
import {
  HEAT_SLIDER_DEFAULT, fireRamp, glowRamp, heatRamp, iceDepth, iceMix, intensities, isVisuallyActive, profitMultiple, smoothstep,
} from './ramps'

describe('profitMultiple', () => {
  test('ratio of profit to target', () => expect(profitMultiple(3, 1.5)).toBe(2))
  test('loss, zero target, garbage -> 0', () => {
    expect(profitMultiple(-1, 1.5)).toBe(0)
    expect(profitMultiple(3, 0)).toBe(0)
    expect(profitMultiple(NaN, 1.5)).toBe(0)
  })
})

describe('glow / fire ramps', () => {
  test('glow: off well below, ramping below 1x, full above', () => {
    expect(glowRamp(0.3)).toBe(0)
    const mid = glowRamp(0.8)
    expect(mid).toBeGreaterThan(0)
    expect(mid).toBeLessThan(1)
    expect(glowRamp(1)).toBeGreaterThan(0.8)
    expect(glowRamp(1.2)).toBe(1)
  })
  test('fire: none at 1x, fading in 1.7x-2.5x, full above', () => {
    expect(fireRamp(1)).toBe(0)
    expect(fireRamp(1.68)).toBe(0)
    expect(fireRamp(2)).toBeGreaterThan(0.2)
    expect(fireRamp(2)).toBeLessThan(0.8)
    expect(fireRamp(2.5)).toBe(1)
    expect(fireRamp(6)).toBe(1)
  })
  test('monotonic', () => {
    let prev = 0
    for (let m = 0; m <= 4; m += 0.1) {
      const f = fireRamp(m)
      expect(f).toBeGreaterThanOrEqual(prev)
      prev = f
    }
  })
})

describe('heatRamp / heat slider (approved mockup liveState)', () => {
  test('flames start warm and climb: 0.25 at p=0.45, ~0.48 at fire fully on, 1 at p=1', () => {
    expect(heatRamp(0.45 * 4)).toBeCloseTo(0.25)
    expect(heatRamp(0.62 * 4)).toBeCloseTo(0.25 + (0.17 / 0.55) * 0.75, 3)
    expect(heatRamp(4)).toBeCloseTo(1)
    expect(heatRamp(10)).toBe(1)
  })
  test('floor 0.05 below the fire start', () => {
    expect(heatRamp(0)).toBe(0.05)
  })
  test('slider default (70) leaves the mockup curve untouched; higher burns hotter, lower cooler', () => {
    const at = (scale: number) => intensities(true, 3, 0, true, scale).heat
    expect(at(1)).toBeCloseTo(heatRamp(3))
    expect(at(100 / HEAT_SLIDER_DEFAULT)).toBeGreaterThan(at(1))
    expect(at(30 / HEAT_SLIDER_DEFAULT)).toBeLessThan(at(1))
    expect(at(100 / HEAT_SLIDER_DEFAULT)).toBeLessThanOrEqual(1)
    expect(at(0)).toBe(0.05)
  })
})

describe('iceDepth / iceMix', () => {
  test('0 at/above cost basis, 0.5 at half the full-freeze loss, 1 at/after it', () => {
    expect(iceDepth(100, 100, 20)).toBe(0)
    expect(iceDepth(100, 110, 20)).toBe(0)
    expect(iceDepth(100, 90, 20)).toBeCloseTo(0.5)
    expect(iceDepth(100, 80, 20)).toBe(1)
    expect(iceDepth(100, 50, 20)).toBe(1)
  })
  test('a lower cost basis (after a fill) gives less depth at the same price', () => {
    expect(iceDepth(90, 85, 20)).toBeLessThan(iceDepth(100, 85, 20))
  })
  test('garbage / non-positive inputs -> 0', () => {
    expect(iceDepth(100, NaN, 20)).toBe(0)
    expect(iceDepth(0, 5, 20)).toBe(0)
    expect(iceDepth(100, 90, 0)).toBe(0)
  })
  test('red -> ice cross-fade over first 22% of depth', () => {
    expect(iceMix(0)).toBe(0)
    expect(iceMix(0.11)).toBeCloseTo(0.5)
    expect(iceMix(0.22)).toBe(1)
    expect(iceMix(1)).toBe(1)
  })
})

describe('intensities', () => {
  test('loss has no glow/fire', () => {
    const i = intensities(false, 0, 0.5, true)
    expect(i).toMatchObject({ loss: true, glow: 0, fire: 0, depth: 0.5 })
    expect(isVisuallyActive(i)).toBe(true)
  })
  test('plain profit is inactive; glow respects the glow toggle', () => {
    expect(isVisuallyActive(intensities(true, 0.2, 0, true))).toBe(false)
    expect(intensities(true, 1.5, 0, false).glow).toBe(0)
    expect(intensities(true, 1.5, 0, true).glow).toBe(1)
  })
  test('tiny loss stays classic red', () => {
    expect(isVisuallyActive(intensities(false, 0, 0.005, true))).toBe(false)
  })
  test('smoothstep clamps', () => {
    expect(smoothstep(0, 1, -5)).toBe(0)
    expect(smoothstep(0, 1, 5)).toBe(1)
  })
})
