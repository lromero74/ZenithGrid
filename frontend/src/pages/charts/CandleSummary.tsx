import { formatPrice } from '../../components/positions/positionUtils'
import { formatDateTimeCompact } from '../../utils/dateFormat'
import type { CandleData } from '../../utils/indicators'

/** Actual market candle, even when the chart displays Heikin-Ashi. */
export function CandleSummary({ pair, candle }: { pair: string, candle: CandleData }) {
  const { time, open, high, low, close } = candle
  const start = new Date(typeof time === 'number' ? time * 1000 : NaN)
  const change = ((close - open) / open) * 100
  if (![open, high, low, close, start.getTime(), change].every(Number.isFinite)
    || low <= 0 || low > Math.min(open, close) || high < Math.max(open, close)) {
    return <p className="text-sm text-slate-400">Candle details unavailable</p>
  }

  const tone = close > open ? 'text-emerald-300' : close < open ? 'text-rose-300' : 'text-slate-200'
  return (
    <section aria-label="Latest market candle"
      className="mb-3 grid gap-4 border-b border-slate-700 pb-4 lg:grid-cols-2">
      <div>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-slate-400">
          <strong className="text-sm text-white">{pair.replace('-', '/')}</strong>
          <span>Market candle · <time dateTime={start.toISOString()}>
            {formatDateTimeCompact(start)}
          </time></span>
        </div>
        <div className="mt-1 flex flex-wrap items-baseline gap-x-3 tabular-nums">
          <span className="text-2xl font-semibold text-white">
            <span className="sr-only">Close </span>{formatPrice(close, pair)}
          </span>
          <span className={`text-sm font-semibold ${tone}`}>
            {change > 0 ? '+' : ''}{change.toFixed(2)}%
          </span>
          <span className="text-xs text-slate-400">Open {formatPrice(open, pair)}</span>
        </div>
      </div>
      <div className="flex flex-col justify-center gap-2 text-xs tabular-nums text-slate-300">
        <div className="flex flex-wrap justify-between gap-2">
          <span>Low {formatPrice(low, pair)}</span>
          <span>High {formatPrice(high, pair)}</span>
        </div>
        {high === low ? <span>Flat range</span> : (
          <div role="meter" aria-label="Close within candle range"
            aria-valuemin={low} aria-valuemax={high} aria-valuenow={close}
            className="relative mx-1.5 h-1.5 rounded-full bg-slate-600">
            <div className={`relative h-full rounded-full bg-current ${tone}`}
              style={{ width: `${100 * ((close - low) / (high - low))}%` }}>
              <span className="absolute right-0 h-3 w-3 -translate-y-1/4 translate-x-1/2 rounded-full
                border-2 border-slate-800 bg-white" />
            </div>
          </div>
        )}
      </div>
    </section>
  )
}
