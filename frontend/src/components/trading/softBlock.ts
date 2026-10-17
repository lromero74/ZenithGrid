import { authFetch } from '../../services/api'

// Soft-block losers: bottom-N pairs by 30d realized USD PnL, per account.
// Rank 1 is the worst loser (backend worst-first ordering). The by-pair
// chart plots best->worst, so blocked pairs are the rightmost N bars.

export interface SoftBlockPair {
  product_id: string
  pnl_usd: number
  rank: number
  blocked: boolean
}

export interface SoftBlockState {
  account_id: number
  enabled: boolean
  n: number
  window_days: number
  pairs: SoftBlockPair[]
}

// Must match the by-pair <BarChart margin>. Fallback only: recharts adds
// YAxis widths on top of these margins, so the live handle/drag math uses
// measured plot geometry (SoftBlockPlotGeom) whenever available.
// The fallback deliberately stays margin-only: YAxis widths are computed
// inside recharts layout (they depend on tick content and on one-vs-two
// axes) and are not observable until the grid renders, so no static
// constant can include them — measurement, not a better constant, is what
// keeps the handle on the true plot.
export const SOFT_BLOCK_PLOT_MARGIN_LEFT = 20
export const SOFT_BLOCK_PLOT_MARGIN_RIGHT = 30

/** Measured plot geometry: px offset of the plot area from the wrapper's
 *  left edge, plus its width. */
export interface SoftBlockPlotGeom {
  left: number
  width: number
}

/** frac in [0,1] -> px offset from the wrapper's left edge. Clamped, so
 *  N=0 lands exactly on the plot right edge and N=K on the plot left. */
export function handleLeftPx(frac: number, geom: SoftBlockPlotGeom): number {
  const f = Math.min(1, Math.max(0, frac))
  return geom.left + f * geom.width
}

/** Pointer clientX -> bar-boundary fraction against measured geometry.
 *  Out-of-range values are clamped downstream by handleFracToN. */
export function clientXToFrac(
  clientX: number,
  wrapLeft: number,
  geom: SoftBlockPlotGeom,
): number {
  if (geom.width <= 0) return 1
  return (clientX - wrapLeft - geom.left) / geom.width
}

/** Measure the rendered recharts plot area via its CartesianGrid bounds,
 *  relative to the wrapper. Null when unmeasurable (pre-mount, jsdom). */
export function measurePlotGeom(wrap: HTMLElement | null): SoftBlockPlotGeom | null {
  if (!wrap) return null
  const grid = wrap.querySelector('.recharts-cartesian-grid')
  const wrapRect = wrap.getBoundingClientRect()
  if (!grid || wrapRect.width <= 0) return null
  const gridRect = (grid as SVGGraphicsElement).getBoundingClientRect()
  if (gridRect.width <= 0) return null
  return { left: gridRect.left - wrapRect.left, width: gridRect.width }
}

// Opacity applied over the existing loss/profit fill for blocked bars.
// Same hue, only dimmed — no new color is introduced.
export const SOFT_BLOCK_FILL_OPACITY = 0.35

/** Pointer fraction (0 = far left, 1 = far right) -> N. LogScale-safe:
 *  it counts bar boundaries, never pixel values. Clamped to 0..K. */
export function handleFracToN(frac: number, k: number): number {
  if (k <= 0) return 0
  const n = k - Math.round(frac * k)
  return Math.min(k, Math.max(0, n))
}

/** N -> handle fraction for rendering. Clamped to 0..1. */
export function nToHandleFrac(n: number, k: number): number {
  if (k <= 0) return 1
  const frac = (k - n) / k
  return Math.min(1, Math.max(0, frac))
}

function rankOf(pairs: SoftBlockPair[], productId: string): number | undefined {
  return pairs.find((p) => p.product_id === productId)?.rank
}

/** Pure rank math for an (effective) N. Unit-tested only — never the
 *  displayed authority (the backend `blocked` flag is). Unranked pairs
 *  (zero closes in-window) never appear in pairs, so never block. */
export function blockedProductIds(
  pairs: SoftBlockPair[],
  n: number,
  enabled: boolean,
): Set<string> {
  if (!enabled || n <= 0) return new Set()
  const out = new Set<string>()
  for (const p of pairs) {
    if (p.rank >= 1 && p.rank <= n) out.add(p.product_id)
  }
  return out
}

/** Displayed authority: the backend `blocked` flag per pair (already the
 *  stored-N bottom set). Rank is ignored here — a flagged pair shades even
 *  when its rank sits outside N, an unflagged pair never shades. */
export function flaggedProductIds(
  pairs: SoftBlockPair[],
  enabled: boolean,
): Set<string> {
  if (!enabled) return new Set()
  const out = new Set<string>()
  for (const p of pairs) {
    if (p.blocked) out.add(p.product_id)
  }
  return out
}

/** Handle fraction from where flagged bars actually sit in chart order.
 *
 * Backend flags stay authoritative; the N/k line is only the fallback when
// nothing is flagged. Coherent sets render the line exactly at the flagged
// region's left edge; dust ties that sort a flagged bar left of N/k move
// the line with it instead of stranding shade across the line. */
export function flaggedBoundaryFrac(flaggedInChartOrder: boolean[], n: number): number {
  const k = flaggedInChartOrder.length
  const first = flaggedInChartOrder.indexOf(true)
  if (first === -1) return nToHandleFrac(n, k)
  return Math.min(1, Math.max(0, first / k))
}

/** Pure rank math, single-pair form. Unit-tested only — never displayed. */
export function isPairBlocked(
  productId: string,
  pairs: SoftBlockPair[],
  n: number,
  enabled: boolean,
): boolean {
  if (!enabled || n <= 0) return false
  const rank = rankOf(pairs, productId)
  return rank !== undefined && rank >= 1 && rank <= n
}

/** Per-bar reason. Honest copy only: rank/loss/scope/N, new-deals-only. */
export function softBlockReason(
  pair: SoftBlockPair,
  ofM: number,
  windowDays: number,
): string {
  const loss = pair.pnl_usd < 0 ? `-$${Math.abs(pair.pnl_usd).toFixed(2)}` : `$${pair.pnl_usd.toFixed(2)}`
  return (
    `Soft-blocked: #${pair.rank} of ${ofM}, ${loss} ${windowDays}d, this account. ` +
    `New deals only — open deals unaffected.`
  )
}

export async function fetchSoftBlockState(accountId: number): Promise<SoftBlockState> {
  const response = await authFetch(
    `/api/positions/realized-pnl?account_id=${accountId}&by_pair=1`,
  )
  if (!response.ok) throw new Error('Failed to fetch soft-block state')
  return response.json()
}

export async function saveSoftBlockConfig(
  accountId: number,
  enabled: boolean,
  n: number,
): Promise<{ enabled: boolean; n: number }> {
  const response = await authFetch(
    `/api/positions/soft-block-config?account_id=${accountId}`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled, n }),
    },
  )
  if (!response.ok) throw new Error('Failed to save soft-block config')
  return response.json()
}
