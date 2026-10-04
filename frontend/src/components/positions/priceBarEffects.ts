/**
 * Price-bar "advanced effects" (pixel fire on profit, ice on loss) preference.
 * Master toggle + tuning knobs, persisted in localStorage and broadcast so every
 * mounted PriceBar updates live (same mechanism as primedGlow.ts).
 *
 * Every value is clamped / whitelisted on read AND write; anything that is not
 * the expected primitive type falls back to its default.
 */
import { useEffect, useState } from 'react'

export const PRICE_BAR_EFFECTS_KEY = 'pricebar-effects'
export const PRICE_BAR_EFFECTS_EVENT = 'pricebar-effects-changed'

export const PIXEL_SIZES = [3, 4, 6, 8] as const
export type PixelSize = (typeof PIXEL_SIZES)[number]

export const FREEZE_MODES = ['percent', 'atr'] as const
export type FreezeMode = (typeof FREEZE_MODES)[number]

export const FIRE_MODES = ['target', 'atr'] as const
export type FireMode = (typeof FIRE_MODES)[number]

export interface PriceBarEffects {
  enabled: boolean
  /** 0-100 */
  heat: number
  /** flame height in cells, 1-8 */
  flameHeight: number
  /** 0-100: 0 = even, 100 = hottest/coldest at the price tip */
  tipHeat: number
  /** simulation speed multiplier, 0.1-2.0 */
  speed: number
  pixelSize: PixelSize
  /** icicle length in cells, 3-10 */
  iceLength: number
  /** percent loss from average cost at which the bar is fully frozen, 2-30 */
  fullFreezePct: number
  /** what 'fully frozen' is measured in: percent loss or a multiple of ATR(14) */
  freezeMode: FreezeMode
  /** ATR multiple at which the bar is fully frozen (ATR mode), 0.5-6 */
  fullFreezeAtr: number
  /** what 'full fire' is measured in: multiple of the gate distance, or ATR above the gate price */
  fireMode: FireMode
  /** target mode: full fire at this multiple of the gate distance from cost, 1.25-5 */
  fullFireTarget: number
  /** ATR mode: full fire this many ATRs above the gate price, 0.5-6 */
  fullFireAtr: number
  drips: boolean
  snow: boolean
  cracks: boolean
}

export const DEFAULT_PRICE_BAR_EFFECTS: PriceBarEffects = {
  enabled: false,
  heat: 70,
  flameHeight: 4,
  tipHeat: 100,
  speed: 0.4,
  pixelSize: 4,
  iceLength: 6,
  fullFreezePct: 20,
  freezeMode: 'percent',
  fullFreezeAtr: 3,
  fireMode: 'target',
  fullFireTarget: 2,
  fullFireAtr: 3,
  drips: true,
  snow: true,
  cracks: true,
}

function num(v: unknown, lo: number, hi: number, fallback: number, step = 1): number {
  if (typeof v !== 'number' || !Number.isFinite(v)) return fallback
  const c = Math.min(hi, Math.max(lo, v))
  return Math.round(c / step) * step
}

function bool(v: unknown, fallback: boolean): boolean {
  return typeof v === 'boolean' ? v : fallback
}

function freeze(v: unknown, fallback: FreezeMode): FreezeMode {
  return FREEZE_MODES.find((m) => m === v) ?? fallback
}

function fire(v: unknown, fallback: FireMode): FireMode {
  return FIRE_MODES.find((m) => m === v) ?? fallback
}

function pixel(v: unknown, fallback: PixelSize): PixelSize {
  return PIXEL_SIZES.find((p) => p === v) ?? fallback
}

/** Coerce arbitrary input (parsed storage, form values) into valid settings. */
export function sanitizePriceBarEffects(raw: unknown): PriceBarEffects {
  const d = DEFAULT_PRICE_BAR_EFFECTS
  const o: Record<string, unknown> =
    typeof raw === 'object' && raw !== null && !Array.isArray(raw)
      ? (raw as Record<string, unknown>)
      : {}
  return {
    enabled: bool(o.enabled, d.enabled),
    heat: num(o.heat, 0, 100, d.heat),
    flameHeight: num(o.flameHeight, 1, 8, d.flameHeight),
    tipHeat: num(o.tipHeat, 0, 100, d.tipHeat),
    speed: Number(num(o.speed, 0.1, 2, d.speed, 0.05).toFixed(2)),
    pixelSize: pixel(o.pixelSize, d.pixelSize),
    iceLength: num(o.iceLength, 3, 10, d.iceLength),
    fullFreezePct: num(o.fullFreezePct, 2, 30, d.fullFreezePct),
    freezeMode: freeze(o.freezeMode, d.freezeMode),
    fullFreezeAtr: Number(num(o.fullFreezeAtr, 0.5, 6, d.fullFreezeAtr, 0.5).toFixed(1)),
    fireMode: fire(o.fireMode, d.fireMode),
    fullFireTarget: Number(num(o.fullFireTarget, 1.25, 5, d.fullFireTarget, 0.25).toFixed(2)),
    fullFireAtr: Number(num(o.fullFireAtr, 0.5, 6, d.fullFireAtr, 0.5).toFixed(1)),
    drips: bool(o.drips, d.drips),
    snow: bool(o.snow, d.snow),
    cracks: bool(o.cracks, d.cracks),
  }
}

export function getPriceBarEffects(): PriceBarEffects {
  try {
    const stored = localStorage.getItem(PRICE_BAR_EFFECTS_KEY)
    return sanitizePriceBarEffects(stored === null ? null : JSON.parse(stored))
  } catch {
    return { ...DEFAULT_PRICE_BAR_EFFECTS }
  }
}

export function setPriceBarEffects(patch: Partial<PriceBarEffects>): void {
  const next = sanitizePriceBarEffects({ ...getPriceBarEffects(), ...patch })
  try {
    localStorage.setItem(PRICE_BAR_EFFECTS_KEY, JSON.stringify(next))
  } catch {
    /* storage unavailable — broadcast only */
  }
  window.dispatchEvent(new CustomEvent(PRICE_BAR_EFFECTS_EVENT))
}

/** Live settings: re-reads whenever any component changes them. */
export function usePriceBarEffects(): PriceBarEffects {
  const [fx, setFx] = useState<PriceBarEffects>(getPriceBarEffects)
  useEffect(() => {
    const sync = () => setFx(getPriceBarEffects())
    window.addEventListener(PRICE_BAR_EFFECTS_EVENT, sync)
    return () => window.removeEventListener(PRICE_BAR_EFFECTS_EVENT, sync)
  }, [])
  return fx
}
