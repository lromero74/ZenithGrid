/**
 * Single global toggle for the take-profit primed glow on deal price lines.
 * Persisted in localStorage; changes broadcast so every mounted PriceBar
 * updates without a reload.
 */
export const PRIMED_GLOW_KEY = 'pricebar-primed-glow'
export const PRIMED_GLOW_EVENT = 'primed-glow-changed'

export function isPrimedGlowEnabled(): boolean {
  try {
    return localStorage.getItem(PRIMED_GLOW_KEY) !== 'off'
  } catch {
    return true
  }
}

export function setPrimedGlowEnabled(on: boolean): void {
  try {
    localStorage.setItem(PRIMED_GLOW_KEY, on ? 'on' : 'off')
  } catch {
    /* storage unavailable — broadcast only */
  }
  window.dispatchEvent(new CustomEvent(PRIMED_GLOW_EVENT))
}
