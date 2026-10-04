import { describe, test, expect, beforeEach } from 'vitest'
import {
  DEFAULT_PRICE_BAR_EFFECTS as D,
  PRICE_BAR_EFFECTS_EVENT,
  PRICE_BAR_EFFECTS_KEY,
  getPriceBarEffects,
  sanitizePriceBarEffects,
  setPriceBarEffects,
} from './priceBarEffects'

beforeEach(() => localStorage.clear())

describe('priceBarEffects', () => {
  test('defaults: master OFF, screenshot values', () => {
    expect(getPriceBarEffects()).toEqual(D)
    expect(D).toMatchObject({ enabled: false, heat: 100, flameHeight: 7, tipHeat: 100, speed: 0.4, pixelSize: 4, iceLength: 6, fullFreezePct: 20, freezeMode: 'percent', fullFreezeAtr: 3, fireMode: 'atr' })
  })
  test('clamps out-of-range numbers', () => {
    const s = sanitizePriceBarEffects({ heat: 999, flameHeight: -3, tipHeat: 101, speed: 50, iceLength: 0, fullFreezePct: 99 })
    expect(s).toMatchObject({ heat: 100, flameHeight: 1, tipHeat: 100, speed: 2, iceLength: 3, fullFreezePct: 30 })
  })
  test('garbage falls back to defaults', () => {
    const s = sanitizePriceBarEffects({
      enabled: 'true', heat: '<script>', flameHeight: NaN, speed: Infinity, pixelSize: 5, drips: 1, snow: null, cracks: {},
    })
    expect(s).toEqual(D)
    expect(sanitizePriceBarEffects('x')).toEqual(D)
    expect(sanitizePriceBarEffects([1])).toEqual(D)
  })
  test('pixel size whitelist', () => {
    expect(sanitizePriceBarEffects({ pixelSize: 8 }).pixelSize).toBe(8)
    expect(sanitizePriceBarEffects({ pixelSize: 7 }).pixelSize).toBe(4)
  })
  test('corrupt storage -> defaults', () => {
    localStorage.setItem(PRICE_BAR_EFFECTS_KEY, '{not json')
    expect(getPriceBarEffects()).toEqual(D)
  })
  test('set persists sanitized value and broadcasts', () => {
    let n = 0
    const f = () => { n += 1 }
    window.addEventListener(PRICE_BAR_EFFECTS_EVENT, f)
    setPriceBarEffects({ enabled: true, heat: 500 })
    window.removeEventListener(PRICE_BAR_EFFECTS_EVENT, f)
    expect(n).toBe(1)
    expect(getPriceBarEffects()).toMatchObject({ enabled: true, heat: 100 })
    expect(JSON.parse(localStorage.getItem(PRICE_BAR_EFFECTS_KEY) ?? '{}').heat).toBe(100)
  })
})

test('fullFreezePct clamps to 2-30 and rejects non-numbers', () => {
  expect(sanitizePriceBarEffects({ fullFreezePct: 0 }).fullFreezePct).toBe(2)
  expect(sanitizePriceBarEffects({ fullFreezePct: 12.4 }).fullFreezePct).toBe(12)
  expect(sanitizePriceBarEffects({ fullFreezePct: 'x' }).fullFreezePct).toBe(20)
})

test('freeze mode and ATR multiple default, persist, normalize and clamp', () => {
  expect(sanitizePriceBarEffects({ freezeMode: 'atr' }).freezeMode).toBe('atr')
  expect(sanitizePriceBarEffects({ freezeMode: '<script>' }).freezeMode).toBe('percent')
  expect(sanitizePriceBarEffects({ fullFreezeAtr: 0 }).fullFreezeAtr).toBe(0.5)
  expect(sanitizePriceBarEffects({ fullFreezeAtr: 99 }).fullFreezeAtr).toBe(6)
  expect(sanitizePriceBarEffects({ fullFreezeAtr: 2.7 }).fullFreezeAtr).toBe(2.5)
  expect(sanitizePriceBarEffects({ fullFreezeAtr: 'x' }).fullFreezeAtr).toBe(3)
})

test('fire mode / full-fire settings default, persist, normalize and clamp; old saves load defaults', () => {
  const d = sanitizePriceBarEffects({ enabled: true })
  expect(d).toMatchObject({ fireMode: 'atr', fullFireTarget: 2, fullFireAtr: 3 })
  expect(sanitizePriceBarEffects({ fireMode: 'target' }).fireMode).toBe('target')
  expect(sanitizePriceBarEffects({ fireMode: '<script>' }).fireMode).toBe('atr')
  expect(sanitizePriceBarEffects({ fullFireTarget: 0 }).fullFireTarget).toBe(1.25)
  expect(sanitizePriceBarEffects({ fullFireTarget: 99 }).fullFireTarget).toBe(5)
  expect(sanitizePriceBarEffects({ fullFireTarget: 2.6 }).fullFireTarget).toBe(2.5)
  expect(sanitizePriceBarEffects({ fullFireTarget: 'x' }).fullFireTarget).toBe(2)
  expect(sanitizePriceBarEffects({ fullFireAtr: 0 }).fullFireAtr).toBe(0.5)
  expect(sanitizePriceBarEffects({ fullFireAtr: 99 }).fullFireAtr).toBe(6)
})
