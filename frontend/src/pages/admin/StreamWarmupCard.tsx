/**
 * Quote warmup progress for superusers: how much of the candle history the
 * trading engine needs is loaded (after a restart it rebuilds it), and when
 * that should be complete. Data: GET /api/market-stream/warmup.
 */

import { useQuery } from '@tanstack/react-query'
import { Activity, CheckCircle2 } from 'lucide-react'
import { adminApi, type StreamWarmup } from '../../services/api'
import { formatApproxDuration } from '../../utils/dateFormat'

const nf = new Intl.NumberFormat()

function clock(iso: string): string {
  return new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
}

function Estimate({ warmup }: { warmup: StreamWarmup }) {
  if (warmup.eta_seconds !== null && warmup.estimated_complete_at) {
    return (
      <span>
        Estimated complete in {formatApproxDuration(warmup.eta_seconds)} (around {clock(warmup.estimated_complete_at)})
      </span>
    )
  }
  if (warmup.rate_candles_per_minute !== null && warmup.rate_candles_per_minute <= 0) {
    return <span className="text-amber-400">No progress in the last few minutes</span>
  }
  return <span>Estimating completion time…</span>
}

export function StreamWarmupCard() {
  const { data: warmup, isError, isLoading } = useQuery({
    queryKey: ['market-stream-warmup'],
    queryFn: () => adminApi.getStreamWarmup(),
    refetchInterval: 15000,
    refetchIntervalInBackground: false,
  })

  return (
    <div className="bg-slate-800/50 rounded-lg p-4 border border-slate-700">
      <div className="flex items-center justify-between gap-3 mb-2">
        <div className="flex items-center gap-2">
          <Activity className="w-5 h-5 text-sky-400" />
          <h2 className="font-semibold text-white">Quote warmup</h2>
        </div>
        {warmup?.complete && (
          <span className="flex items-center gap-1 text-sm text-green-400">
            <CheckCircle2 className="w-4 h-4" />
            Warm
          </span>
        )}
        {warmup && !warmup.complete && (
          <span className="text-lg font-semibold text-white tabular-nums">{warmup.progress_pct}%</span>
        )}
      </div>

      {isLoading && <p className="text-sm text-slate-400">Loading…</p>}
      {isError && !warmup && (
        <p className="text-sm text-slate-400">Warmup progress unavailable (is the trader running?)</p>
      )}

      {warmup && warmup.complete && (
        <p className="text-sm text-slate-300">
          All {nf.format(warmup.series_total)} series ready
          {warmup.completed_at && <> since {clock(warmup.completed_at)}</>}
        </p>
      )}

      {warmup && !warmup.complete && (
        <>
          <div
            role="progressbar"
            aria-label="Quote warmup progress"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={warmup.progress_pct}
            className="h-2 rounded-full bg-slate-700 overflow-hidden"
          >
            <div className="h-full bg-sky-500 transition-all" style={{ width: `${warmup.progress_pct}%` }} />
          </div>
          <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-sm text-slate-300">
            <span>
              {nf.format(warmup.series_ready)} of {nf.format(warmup.series_total)} series ready
              {warmup.series_gap > 0 && <> · {nf.format(warmup.series_gap)} awaiting repair</>}
            </span>
            <Estimate warmup={warmup} />
          </div>
        </>
      )}
    </div>
  )
}
