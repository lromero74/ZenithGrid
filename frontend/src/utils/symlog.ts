/**
 * Symmetric log scale for charts whose values can be negative (e.g. PnL).
 * transform: sign(x) * log10(1 + |x| / c); `c` is the linear threshold (use a
 * small c for tiny-magnitude series such as BTC so they don't collapse flat).
 */
export const PNL_LOG_SCALE_KEY = 'zenith-bots-pnl-log-scale'

export function symlog(x: number, c = 1): number {
  if (!Number.isFinite(x) || x === 0) return 0
  return Math.sign(x) * Math.log10(1 + Math.abs(x) / c)
}

export function symlogInverse(y: number, c = 1): number {
  if (!Number.isFinite(y) || y === 0) return 0
  return Math.sign(y) * c * (Math.pow(10, Math.abs(y)) - 1)
}

export function loadLogScalePref(): boolean {
  try { return localStorage.getItem(PNL_LOG_SCALE_KEY) === '1' } catch { return false }
}

export function saveLogScalePref(on: boolean): void {
  try { localStorage.setItem(PNL_LOG_SCALE_KEY, on ? '1' : '0') } catch { /* ignored */ }
}
