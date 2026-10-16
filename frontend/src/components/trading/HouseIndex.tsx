import { useMemo } from 'react'
import { formatUsd } from '../../utils/numberFormat'
import {
  houseBreadth,
  houseComposite,
  houseIndexSeries,
  probationSpread,
} from './softBlockIndex'
import type { SoftBlockPair } from './softBlock'

// House market-index view: the user's own market composite from the page's
// existing soft-block query data (pairs prop — never fetched here).
// Presentational only: one index sparkline + two small readouts, slate-only,
// static SVG (no motion to reduce). Shows nothing on empty payload.
export function HouseIndex({ pairs }: { pairs: SoftBlockPair[] }) {
  const composite = useMemo(() => houseComposite(pairs), [pairs])
  const breadth = useMemo(() => houseBreadth(pairs), [pairs])
  const cohorts = useMemo(() => probationSpread(pairs), [pairs])
  const series = useMemo(() => houseIndexSeries(pairs), [pairs])

  if (pairs.length === 0 || composite === null) return null

  const min = Math.min(...series)
  const max = Math.max(...series)
  const span = max - min > 0 ? max - min : 1
  const W = 120
  const H = 36
  const points = series
    .map((v, i) => {
      const x = series.length === 1 ? W / 2 : (i / (series.length - 1)) * W
      const y = H - 3 - ((v - min) / span) * (H - 6)
      return `${x.toFixed(1)},${y.toFixed(1)}`
    })
    .join(' ')

  return (
    <div
      data-testid="house-index"
      className="flex items-center gap-4 rounded bg-slate-800 px-3 py-2"
      title="Equal-weighted composite of your pairs' 30d realized PnL. Mirror only — it never gates trading."
    >
      <div className="flex flex-col gap-1">
        <span className="text-xs text-slate-400">
          House index {formatUsd(composite)} · your pairs, 30d
        </span>
        <svg
          width={W}
          height={H}
          viewBox={`0 0 ${W} ${H}`}
          role="img"
          aria-label="House index sparkline"
          className="text-slate-400"
        >
          <polyline
            data-testid="house-index-sparkline"
            points={points}
            fill="none"
            stroke="currentColor"
            strokeWidth={1.5}
          />
        </svg>
      </div>
      <div className="flex flex-col gap-1 text-xs text-slate-400">
        <span title="Share of your pairs with positive 30d realized PnL">
          {breadth.green} of {breadth.total} green
        </span>
        {cohorts.spread !== null && (
          <span title="Blocked cohort average minus the unblocked average, 30d realized PnL. Negative is expected — these are your worst pairs.">
            blocked cohort {formatUsd(cohorts.blockedAvg as number)} vs others{' '}
            {formatUsd(cohorts.unblockedAvg as number)}
          </span>
        )}
      </div>
    </div>
  )
}
