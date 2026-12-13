// Reuse locale data across table rows. The browser chooses the local zone at page load.
const calendar = { year: 'numeric', month: '2-digit', day: '2-digit' } as const
const clock = { hour: '2-digit', minute: '2-digit', timeZoneName: 'short' } as const
const fullTime = { ...clock, second: '2-digit' } as const
const dateTime = new Intl.DateTimeFormat('en-US', { ...calendar, ...fullTime })
const dateOnly = new Intl.DateTimeFormat('en-US', { ...calendar, timeZoneName: 'short' })
const timeOnly = new Intl.DateTimeFormat('en-US', fullTime)
const compact = new Intl.DateTimeFormat('en-US', { ...calendar, ...clock, year: '2-digit' })

export function parseUtcDate(date: string): number {
  // Server timestamps without an explicit offset are UTC.
  if (/^\d{4}-\d{2}-\d{2}$/.test(date)) return Date.parse(date)
  const zoned = /z$|[+-]\d{2}:?\d{2}$/i.test(date)
  return Date.parse(zoned ? date : `${date}Z`)
}

function formatTimestamp(formatter: Intl.DateTimeFormat, date: Date | string | number): string {
  const ms = typeof date === 'string' ? parseUtcDate(date) : new Date(date).getTime()
  return Number.isFinite(ms) ? formatter.format(ms) : 'Invalid Date'
}

/**
 * Format a date/timestamp to include timezone information
 * Shows both date, time, and timezone (e.g., "11/16/2025, 3:45:30 PM EST")
 */
export function formatDateTime(date: Date | string | number): string {
  return formatTimestamp(dateTime, date)
}

/**
 * Format a date to show only date with timezone
 * (e.g., "11/16/2025 EST")
 */
export function formatDate(date: Date | string | number): string {
  return formatTimestamp(dateOnly, date)
}

/**
 * Format a date to show only time with timezone
 * (e.g., "3:45:30 PM EST")
 */
export function formatTime(date: Date | string | number): string {
  return formatTimestamp(timeOnly, date)
}

/**
 * A rounded, human duration for an estimate (e.g. "about 18 min",
 * "about 5 h 25 min"). For exact elapsed time use formatDuration.
 */
export function formatApproxDuration(seconds: number): string {
  if (seconds < 60) return 'under a minute'
  const minutes = Math.round(seconds / 60)
  const hours = Math.floor(minutes / 60)
  const rest = minutes % 60
  if (hours === 0) return `about ${minutes} min`
  return rest === 0 ? `about ${hours} h` : `about ${hours} h ${rest} min`
}

/**
 * Format a duration from a start date to now (or to an end date)
 * Shows "Xd Yh Zm" format (e.g., "17d 4h 32m" or "2h 15m")
 */
export function formatDuration(
  startDate: Date | string | number,
  endDate: Date | string | number = Date.now()
): string {
  const start = typeof startDate === 'string' ? parseUtcDate(startDate) : Number(startDate)
  const end = typeof endDate === 'string' ? parseUtcDate(endDate) : Number(endDate)
  const diffMs = end - start
  const diffMinutes = Math.floor(diffMs / (1000 * 60))
  const diffHours = Math.floor(diffMs / (1000 * 60 * 60))
  const diffDays = Math.floor(diffMs / (1000 * 60 * 60 * 24))

  if (diffDays > 0) {
    const remainingHours = diffHours % 24
    return `${diffDays}d ${remainingHours}h`
  } else if (diffHours > 0) {
    const remainingMinutes = diffMinutes % 60
    return `${diffHours}h ${remainingMinutes}m`
  } else {
    return `${diffMinutes}m`
  }
}

/**
 * Format a date for compact display (shorter timezone)
 * (e.g., "11/16/25 3:45 PM EST")
 */
export function formatDateTimeCompact(date: Date | string | number): string {
  return formatTimestamp(compact, date)
}

/**
 * Short human date without time or timezone: "Nov 16, 2025".
 * The shared implementation of the ad-hoc `toLocaleDateString(..., { month:
 * 'short', day: 'numeric', year: 'numeric' })` pattern.
 */
export function formatShortDate(date: Date | string | number): string {
  const d = date instanceof Date ? date : new Date(date)
  return d.toLocaleDateString('en-US', {
    month: 'short',
    day: 'numeric',
    year: 'numeric',
  })
}
