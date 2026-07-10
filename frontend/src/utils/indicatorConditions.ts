const LIVE_INDICATOR_TYPES = new Set([
  'spread_pct',
])

export function isTimeframeScopedCondition(type?: string | null): boolean {
  if (!type) return true
  return !LIVE_INDICATOR_TYPES.has(type)
}

export function formatConditionTimeframe(type?: string | null, timeframe?: string | null): string | null {
  if (!isTimeframeScopedCondition(type)) return null
  if (!timeframe || timeframe === 'required') return null
  return timeframe.replace(/_/g, ' ')
}
