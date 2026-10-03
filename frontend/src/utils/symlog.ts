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

/** Format a real-valued BTC axis tick with 2 significant digits (min 6 decimals) so tiny log-scale ticks stay distinct. */
export function formatLogBtcTick(x: number): string {
  if (x === 0) return (0).toFixed(6)
  const decimals = Math.min(12, Math.max(6, 1 - Math.floor(Math.log10(Math.abs(x)))))
  const trimmed = x.toFixed(decimals).replace(/0+$/, '')
  const minLen = trimmed.indexOf('.') + 1 + 6
  return trimmed.length < minLen ? trimmed.padEnd(minLen, '0') : trimmed
}
