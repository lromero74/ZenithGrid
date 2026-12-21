/**
 * Pure data-shaping helpers for AccountValueChart.
 *
 * Extracted so the series-building logic (split-vs-total value selection and the
 * appended live "now" point) is unit-testable and has one authoritative
 * definition, independent of the chart's React/lightweight-charts lifecycle.
 */

export interface AccountValueSnapshot {
  date: string
  timestamp: string
  total_value_btc: number
  total_value_usd: number
  usd_portion_usd?: number | null
  btc_portion_btc?: number | null
}

export type TimeRange = '7d' | '14d' | '30d' | '3m' | '6m' | '1y' | 'all'

/** Days of history the chart requests for a range ('all' = 5 years max). */
export function getDaysForTimeRange(range: TimeRange): number {
  switch (range) {
    case '7d': return 7
    case '14d': return 14
    case '30d': return 30
    case '3m': return 90
    case '6m': return 180
    case '1y': return 365
    case 'all': return 1825
    default: return 30
  }
}

export type ChartMode = 'total' | 'split'

/** A single {time, value} point for a lightweight-charts line series. */
export interface SeriesPoint {
  time: string
  value: number
}

/**
 * Build the BTC and USD line-series data from account-value history.
 *
 * - `total` mode plots `total_value_btc` / `total_value_usd`, and (when live
 *   values are provided and the last snapshot isn't already "today") appends a
 *   live "now" point so the chart reaches the current value.
 * - `split` mode plots the BTC/USD *portions*, dropping snapshots that lack
 *   portion data, and never appends a live point (no live portion breakdown).
 *
 * `today` is injected (the caller passes the current YYYY-MM-DD) so the result
 * is deterministic and testable.
 */
export function buildAccountValueSeries(
  history: AccountValueSnapshot[],
  chartMode: ChartMode,
  liveBtcValue: number | null | undefined,
  liveUsdValue: number | null | undefined,
  today: string,
): { btcData: SeriesPoint[]; usdData: SeriesPoint[] } {
  const isSplit = chartMode === 'split'

  const chartData = isSplit
    ? history.filter(s => s.usd_portion_usd != null && s.btc_portion_btc != null)
    : history

  const btcData: SeriesPoint[] = chartData.map(s => ({
    time: s.date,
    value: isSplit ? (s.btc_portion_btc ?? 0) : s.total_value_btc,
  }))
  const usdData: SeriesPoint[] = chartData.map(s => ({
    time: s.date,
    value: isSplit ? (s.usd_portion_usd ?? 0) : s.total_value_usd,
  }))

  // Append a live "now" point (total mode only — split needs portion data we
  // don't have live), unless the latest snapshot is already today's.
  if (!isSplit && liveBtcValue != null && liveUsdValue != null) {
    const lastDate = chartData.length > 0 ? chartData[chartData.length - 1].date : null
    if (lastDate !== today) {
      btcData.push({ time: today, value: liveBtcValue })
      usdData.push({ time: today, value: liveUsdValue })
    }
  }

  return { btcData, usdData }
}

/** Activity categories that can appear as chart markers. */
export type MarkerCategory = 'trade_win' | 'trade_loss' | 'deposit' | 'withdrawal'

/** One aggregated activity event from the account-value activity endpoint. */
export interface ActivityMarkerInput {
  date: string
  category: MarkerCategory
  line: 'btc' | 'usd'
  amount: number
  count: number
}

/** A plain series marker (shape matches lightweight-charts SeriesMarker). */
export interface ActivityMarker {
  time: string
  position: 'belowBar' | 'aboveBar'
  color: string
  shape: 'arrowUp' | 'arrowDown'
  text: string
}

/** Marker placement and color per activity category. */
export const MARKER_STYLE: Record<MarkerCategory, {
  position: 'belowBar' | 'aboveBar'
  color: string
  shape: 'arrowUp' | 'arrowDown'
  label: string
}> = {
  trade_win:  { position: 'belowBar', color: '#10b981', shape: 'arrowUp',   label: 'Wins' },
  trade_loss: { position: 'aboveBar', color: '#ef4444', shape: 'arrowDown', label: 'Losses' },
  deposit:    { position: 'belowBar', color: '#3b82f6', shape: 'arrowUp',   label: 'Deposits' },
  withdrawal: { position: 'aboveBar', color: '#f59e0b', shape: 'arrowDown', label: 'Withdrawals' },
}

/** BTC amount with trailing zeros trimmed (0.10000000 -> "0.1"). */
function formatBtcAmount(amount: number): string {
  return amount.toFixed(8).replace(/\.?0+$/, '')
}

function formatMarkerText(item: ActivityMarkerInput): string {
  const cfg = MARKER_STYLE[item.category]
  const isBtc = item.line === 'btc'

  if (item.category === 'trade_win' || item.category === 'trade_loss') {
    const sign = item.amount >= 0 ? '+' : ''
    const amt = isBtc ? `${sign}${formatBtcAmount(item.amount)} BTC` : `${sign}$${Math.abs(item.amount).toLocaleString()}`
    const singular = item.category === 'trade_win' ? 'Win' : 'Loss'
    const plural = item.count > 1 ? `${item.count} ${singular}${singular === 'Loss' ? 'es' : 's'}` : singular
    return `${plural}: ${amt}`
  }
  // Deposits/withdrawals
  const amt = isBtc ? `${formatBtcAmount(item.amount)} BTC` : `$${Math.abs(item.amount).toLocaleString()}`
  const singular = cfg.label.replace(/s$/, '')
  const plural = item.count > 1 ? `${item.count} ${cfg.label}` : singular
  return `${plural}: ${amt}`
}

const DAY_MS = 86_400_000

/**
 * Label spacing model for marker de-cluttering.
 *
 * lightweight-charts draws each marker's text centered on its x position, so
 * two labels on the same side collide when their text ranges overlap. The
 * builder cannot know the pixel plot width, so label width is modeled as a
 * fraction of the visible time span: each character costs
 * MARKER_LABEL_CHAR_WIDTH_FRACTION of the span (a conservative ~10px per
 * character on a 1200px plot), with a minimum half-width so even short
 * labels keep breathing room. Clustering below guarantees that no two
 * rendered labels on the same side overlap under this model.
 */
export const MARKER_LABEL_CHAR_WIDTH_FRACTION = 0.0084
export const MARKER_LABEL_MIN_HALF_WIDTH_FRACTION = 0.01

/** Half-width, in days, of a marker label under the spacing model. */
export function markerLabelHalfWidthDays(text: string, spanDays: number): number {
  const span = Math.max(spanDays, 1)
  return Math.max(
    span * MARKER_LABEL_MIN_HALF_WIDTH_FRACTION,
    (span * text.length * MARKER_LABEL_CHAR_WIDTH_FRACTION) / 2,
  )
}

interface MarkerEntry {
  item: ActivityMarkerInput
  marker: ActivityMarker
  timeMs: number
}

const CATEGORY_ORDER: MarkerCategory[] = ['trade_win', 'trade_loss', 'deposit', 'withdrawal']

type CategoryTotals = Map<MarkerCategory, { amount: number; count: number }>

/** Combined label for a cluster: one part per category, amounts summed. */
function aggregateText(parts: CategoryTotals, line: 'btc' | 'usd', date: string): string {
  return CATEGORY_ORDER.filter(c => parts.has(c))
    .map(c => {
      const p = parts.get(c)!
      return formatMarkerText({ date, category: c, line, amount: p.amount, count: p.count })
    })
    .join(' · ')
}

interface LabelCluster {
  anchor: MarkerEntry
  parts: CategoryTotals
  text: string
  left: number
  right: number
}

/**
 * Cluster one side's entries (time-ordered) into non-overlapping labels.
 *
 * An entry joins the current cluster when its own label range would overlap
 * the cluster's label range; joining sums its amount/count into the cluster
 * label (so a deposit inside a win cluster stays visible as a "Deposit: …"
 * part instead of being suppressed). If growing a cluster's label makes it
 * overlap the previous cluster, the two merge. By construction the final
 * label ranges are pairwise non-overlapping under the spacing model.
 * Returns the label text for each cluster's anchor entry; every entry keeps
 * its arrow regardless.
 */
function clusterSideLabels(entries: MarkerEntry[], spanDays: number): Map<MarkerEntry, string> {
  const rangeOf = (entry: MarkerEntry, text: string): [number, number] => {
    const center = entry.timeMs / DAY_MS
    const half = markerLabelHalfWidthDays(text, spanDays)
    return [center - half, center + half]
  }
  const overlaps = (a: { left: number; right: number }, b: { left: number; right: number }) =>
    a.left < b.right && b.left < a.right
  const refresh = (cluster: LabelCluster): void => {
    cluster.text = aggregateText(cluster.parts, cluster.anchor.item.line, cluster.anchor.item.date)
    const [left, right] = rangeOf(cluster.anchor, cluster.text)
    cluster.left = left
    cluster.right = right
  }
  const addTo = (parts: CategoryTotals, category: MarkerCategory, amount: number, count: number) => {
    const existing = parts.get(category)
    if (existing) {
      existing.amount += amount
      existing.count += count
    } else {
      parts.set(category, { amount, count })
    }
  }

  const clusters: LabelCluster[] = []
  for (const entry of entries) {
    const ownParts: CategoryTotals = new Map([
      [entry.item.category, { amount: entry.item.amount, count: entry.item.count }],
    ])
    const ownText = aggregateText(ownParts, entry.item.line, entry.item.date)
    const [ownLeft, ownRight] = rangeOf(entry, ownText)
    const last = clusters[clusters.length - 1]
    if (last && overlaps({ left: ownLeft, right: ownRight }, last)) {
      addTo(last.parts, entry.item.category, entry.item.amount, entry.item.count)
      refresh(last)
      while (clusters.length >= 2 && overlaps(clusters[clusters.length - 1], clusters[clusters.length - 2])) {
        const cur = clusters.pop()!
        const prev = clusters[clusters.length - 1]
        for (const [category, p] of cur.parts) addTo(prev.parts, category, p.amount, p.count)
        refresh(prev)
      }
    } else {
      clusters.push({ anchor: entry, parts: ownParts, text: ownText, left: ownLeft, right: ownRight })
    }
  }

  const labels = new Map<MarkerEntry, string>()
  for (const cluster of clusters) labels.set(cluster.anchor, cluster.text)
  return labels
}

/**
 * Build sorted, de-cluttered series markers from activity events, split by
 * the BTC/USD line each event belongs to. Every event keeps its arrow;
 * labels are clustered per side so dense stretches render one aggregated,
 * non-overlapping label instead of colliding texts.
 */
export function buildActivityMarkers(
  items: ActivityMarkerInput[],
  visibleCategories: ReadonlySet<string>,
): { btcMarkers: ActivityMarker[]; usdMarkers: ActivityMarker[] } {
  const byLine: Record<'btc' | 'usd', MarkerEntry[]> = { btc: [], usd: [] }
  for (const item of items) {
    if (!visibleCategories.has(item.category)) continue
    const style = MARKER_STYLE[item.category]
    byLine[item.line].push({
      item,
      timeMs: new Date(item.date).getTime(),
      marker: {
        time: item.date,
        position: style.position,
        color: style.color,
        shape: style.shape,
        text: formatMarkerText(item),
      },
    })
  }
  const finish = (entries: MarkerEntry[]): ActivityMarker[] => {
    const sorted = [...entries].sort((a, b) => a.timeMs - b.timeMs)
    if (sorted.length === 0) return []
    const spanDays = Math.max(1, (sorted[sorted.length - 1].timeMs - sorted[0].timeMs) / DAY_MS)
    const labelText = new Map<MarkerEntry, string>()
    for (const position of ['belowBar', 'aboveBar'] as const) {
      const side = sorted.filter(e => e.marker.position === position)
      for (const [entry, text] of clusterSideLabels(side, spanDays)) {
        labelText.set(entry, text)
      }
    }
    return sorted.map(e => ({ ...e.marker, text: labelText.get(e) ?? '' }))
  }
  return { btcMarkers: finish(byLine.btc), usdMarkers: finish(byLine.usd) }
}
