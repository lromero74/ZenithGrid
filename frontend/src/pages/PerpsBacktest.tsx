/**
 * Perps Bull-Flag 2R Backtest (experimental).
 *
 * Replays the bull-flag setup over historical candles and simulates leveraged
 * perpetual-futures deals with the live engine's trailing 2R exit math. The
 * candle product (e.g. BTC-USD) is a price proxy for the matching perp
 * (BTC-PERP); `leverage` applies the perps return multiplier.
 */
import { useMemo, useState } from 'react'
import { useHasPermission } from '../hooks/usePermission'
import { backtestingApi, type BacktestResult } from '../services/api'
import { formatUsd } from '../utils/numberFormat'
import {
  buildBullFlagPerpsRequest,
  DEFAULT_PERPS_BACKTEST_FORM,
  type PerpsBacktestForm,
} from './perpsBacktest.helpers'

const GRANULARITIES = [
  'ONE_MINUTE', 'FIVE_MINUTE', 'FIFTEEN_MINUTE', 'THIRTY_MINUTE',
  'ONE_HOUR', 'TWO_HOUR', 'SIX_HOUR', 'ONE_DAY',
]

function isoDaysAgo(days: number): string {
  const d = new Date(Date.now() - days * 86400_000)
  return d.toISOString().slice(0, 10)
}

function Metric({ label, value, tone }: { label: string; value: string; tone?: 'pos' | 'neg' }) {
  const color = tone === 'pos' ? 'text-green-400' : tone === 'neg' ? 'text-red-400' : 'text-slate-100'
  return (
    <div className="bg-slate-800 rounded-lg p-3">
      <div className="text-[11px] uppercase tracking-wide text-slate-400">{label}</div>
      <div className={`text-lg font-semibold ${color}`}>{value}</div>
    </div>
  )
}

export default function PerpsBacktest() {
  const canWritePrefs = useHasPermission('preferences:write')
  const [form, setForm] = useState<PerpsBacktestForm>({
    ...DEFAULT_PERPS_BACKTEST_FORM,
    startDate: isoDaysAgo(30),
    endDate: isoDaysAgo(0),
  })
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [result, setResult] = useState<BacktestResult | null>(null)

  const set = <K extends keyof PerpsBacktestForm>(key: K, value: PerpsBacktestForm[K]) =>
    setForm((f) => ({ ...f, [key]: value }))

  const num = (key: keyof PerpsBacktestForm) => (e: React.ChangeEvent<HTMLInputElement>) =>
    set(key, Number(e.target.value) as never)

  async function run() {
    setError(null)
    setResult(null)
    let payload
    try {
      payload = buildBullFlagPerpsRequest(form)
    } catch (e) {
      setError((e as Error).message)
      return
    }
    setLoading(true)
    try {
      const res = await backtestingApi.runBullFlagPerps(payload)
      if (res.status === 'ok' && res.result) setResult(res.result)
      else setError(res.error || 'Backtest failed.')
    } catch (e) {
      setError((e as Error).message || 'Request failed.')
    } finally {
      setLoading(false)
    }
  }

  const positions = useMemo(() => result?.positions ?? [], [result])

  return (
    <div className="max-w-5xl mx-auto px-4 py-6 text-slate-200">
      <h1 className="text-xl font-bold mb-1">Perps Bull-Flag 2R Backtest</h1>
      <p className="text-sm text-amber-400/90 mb-4">
        Experimental. Simulates leveraged perp deals (1R stop → 2R target → trailing) using the
        live exit engine. Candle product is a price proxy for the matching perp.
      </p>

      <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4">
        <label className="text-sm">Product (candles)
          <input className="w-full mt-1 bg-slate-800 rounded px-2 py-1" value={form.productId}
            onChange={(e) => set('productId', e.target.value)} />
        </label>
        <label className="text-sm">Granularity
          <select className="w-full mt-1 bg-slate-800 rounded px-2 py-1" value={form.granularity}
            onChange={(e) => set('granularity', e.target.value)}>
            {GRANULARITIES.map((g) => <option key={g} value={g}>{g}</option>)}
          </select>
        </label>
        <label className="text-sm">Start
          <input type="date" className="w-full mt-1 bg-slate-800 rounded px-2 py-1" value={form.startDate}
            onChange={(e) => set('startDate', e.target.value)} />
        </label>
        <label className="text-sm">End
          <input type="date" className="w-full mt-1 bg-slate-800 rounded px-2 py-1" value={form.endDate}
            onChange={(e) => set('endDate', e.target.value)} />
        </label>
        <label className="text-sm">Leverage (1–10)
          <input type="number" min={1} max={10} className="w-full mt-1 bg-slate-800 rounded px-2 py-1"
            value={form.leverage} onChange={num('leverage')} />
        </label>
        <label className="text-sm">Initial capital
          <input type="number" className="w-full mt-1 bg-slate-800 rounded px-2 py-1"
            value={form.initialCapital} onChange={num('initialCapital')} />
        </label>
        <label className="text-sm">Fee % (per side)
          <input type="number" step="0.01" className="w-full mt-1 bg-slate-800 rounded px-2 py-1"
            value={form.feePct} onChange={num('feePct')} />
        </label>
        <label className="text-sm">Maint. margin %
          <input type="number" step="0.1" className="w-full mt-1 bg-slate-800 rounded px-2 py-1"
            value={form.maintenanceMarginPct} onChange={num('maintenanceMarginPct')} />
        </label>
        <label className="text-sm">Reward:Risk (R)
          <input type="number" step="0.1" className="w-full mt-1 bg-slate-800 rounded px-2 py-1"
            value={form.rewardRiskRatio} onChange={num('rewardRiskRatio')} />
        </label>
        <label className="text-sm">Min pullback candles
          <input type="number" className="w-full mt-1 bg-slate-800 rounded px-2 py-1"
            value={form.minPullbackCandles} onChange={num('minPullbackCandles')} />
        </label>
        <label className="text-sm">Max pullback candles
          <input type="number" className="w-full mt-1 bg-slate-800 rounded px-2 py-1"
            value={form.maxPullbackCandles} onChange={num('maxPullbackCandles')} />
        </label>
      </div>

      <button onClick={run} disabled={loading || !canWritePrefs}
        className="bg-blue-600 hover:bg-blue-500 disabled:opacity-50 rounded px-4 py-2 text-sm font-medium">
        {loading ? 'Running…' : 'Run backtest'}
      </button>

      {error && <div className="mt-4 text-sm text-red-400 bg-red-950/40 rounded px-3 py-2">{error}</div>}

      {result && (
        <div className="mt-6">
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
            <Metric label="Total return" value={`${result.total_return_pct.toFixed(2)}%`}
              tone={result.total_return_pct >= 0 ? 'pos' : 'neg'} />
            <Metric label="Net P&L" value={formatUsd(result.total_profit_quote)}
              tone={result.total_profit_quote >= 0 ? 'pos' : 'neg'} />
            <Metric label="Deals" value={`${result.num_trades}`} />
            <Metric label="Win rate" value={`${result.win_rate.toFixed(1)}%`} />
            <Metric label="Wins / Losses" value={`${result.num_wins} / ${result.num_losses}`} />
            <Metric label="Profit factor"
              value={Number.isFinite(result.profit_factor) ? result.profit_factor.toFixed(2) : '∞'} />
            <Metric label="Max drawdown" value={`${result.max_drawdown_pct.toFixed(2)}%`} />
            <Metric label="Avg duration (bars)" value={`${result.avg_trade_duration_bars.toFixed(1)}`} />
          </div>

          {positions.length > 0 && (
            <div className="mt-5 overflow-x-auto">
              <table className="w-full text-sm">
                <thead className="text-slate-400 text-left">
                  <tr>
                    <th className="py-1 pr-4">#</th>
                    <th className="py-1 pr-4">Entry</th>
                    <th className="py-1 pr-4">Exit</th>
                    <th className="py-1 pr-4">P&L</th>
                    <th className="py-1 pr-4">Return</th>
                  </tr>
                </thead>
                <tbody>
                  {positions.map((p, i) => (
                    <tr key={i} className="border-t border-slate-800">
                      <td className="py-1 pr-4">{i + 1}</td>
                      <td className="py-1 pr-4">{p.entry_price?.toLocaleString() ?? '—'}</td>
                      <td className="py-1 pr-4">{p.exit_price?.toLocaleString() ?? '—'}</td>
                      <td className={`py-1 pr-4 ${(p.profit_quote ?? 0) >= 0 ? 'text-green-400' : 'text-red-400'}`}>
                        {p.profit_quote != null ? formatUsd(p.profit_quote) : '—'}
                      </td>
                      <td className={`py-1 pr-4 ${p.profit_pct >= 0 ? 'text-green-400' : 'text-red-400'}`}>
                        {p.profit_pct.toFixed(1)}%
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
