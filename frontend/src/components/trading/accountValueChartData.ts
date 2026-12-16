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
 * Suppress marker text that would collide with the previous kept label on the
 * same side of the series. Arrows stay for every event; only the text of
 * markers closer than 2% of the visible span (at least a day) to the last
 * labeled marker on that side is dropped, so dense clusters stay legible.
 */
function declutterMarkerText(markers: ActivityMarker[]): ActivityMarker[] {
  if (markers.length < 2) return markers
  const times = markers.map(m => new Date(m.time).getTime())
  const spanDays = (Math.max(...times) - Math.min(...times)) / DAY_MS
  const minGapDays = Math.max(1, spanDays * 0.02)
  const lastLabeledAt: Partial<Record<ActivityMarker['position'], number>> = {}
  return markers.map((marker, i) => {
    const last = lastLabeledAt[marker.position]
    if (last !== undefined && (times[i] - last) / DAY_MS < minGapDays) {
      return { ...marker, text: '' }
    }
    lastLabeledAt[marker.position] = times[i]
    return marker
  })
}

/**
 * Build sorted, de-cluttered series markers from activity events, split by
 * the BTC/USD line each event belongs to.
 */
export function buildActivityMarkers(
  items: ActivityMarkerInput[],
  visibleCategories: ReadonlySet<string>,
): { btcMarkers: ActivityMarker[]; usdMarkers: ActivityMarker[] } {
  const byLine: Record<'btc' | 'usd', ActivityMarker[]> = { btc: [], usd: [] }
  for (const item of items) {
    if (!visibleCategories.has(item.category)) continue
    const style = MARKER_STYLE[item.category]
    byLine[item.line].push({
      time: item.date,
      position: style.position,
      color: style.color,
      shape: style.shape,
      text: formatMarkerText(item),
    })
  }
  const finish = (markers: ActivityMarker[]) =>
    declutterMarkerText(markers.sort((a, b) => a.time.localeCompare(b.time)))
  return { btcMarkers: finish(byLine.btc), usdMarkers: finish(byLine.usd) }
}
