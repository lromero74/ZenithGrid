import { useState } from 'react'
import { FlaskConical, Loader2, AlertTriangle } from 'lucide-react'
import { backtestingApi } from '../../services/api'
import { summarizeBacktest, type PreviewMetric } from './backtestSummary'
import { useHasPermission } from '../../hooks/usePermission'

interface StrategyPreviewProps {
  strategyType: string
  strategyConfig: Record<string, unknown>
  productId?: string
  accountId?: number
}

const LOOKBACK_DAYS = 30
const GRANULARITY = 'FIVE_MINUTE'
const FEE_PCT = 0.6

const TONE_CLASS: Record<PreviewMetric['tone'], string> = {
  good: 'text-green-400',
  bad: 'text-red-400',
  neutral: 'text-slate-200',
}

/**
 * "Preview" panel: replays the bot's current config over the last 30 days of
 * candles via the backtest engine and shows headline metrics, so the user can
 * sanity-check settings before enabling a bot. Read-only; no money at risk.
 */
function StrategyPreview({ strategyType, strategyConfig, productId, accountId }: StrategyPreviewProps) {
  const canWritePrefs = useHasPermission('preferences:write')
  const [loading, setLoading] = useState(false)
  const [metrics, setMetrics] = useState<PreviewMetric[] | null>(null)
  const [error, setError] = useState<string | null>(null)

  const canRun = !!productId && !!strategyType

  const runPreview = async () => {
    if (!productId) return
    setLoading(true)
    setError(null)
    setMetrics(null)
    try {
      const endTs = Math.floor(Date.now() / 1000)
      const startTs = endTs - LOOKBACK_DAYS * 24 * 60 * 60
      const res = await backtestingApi.run({
        strategy_type: strategyType,
        strategy_config: strategyConfig,
        product_id: productId,
        start_ts: startTs,
        end_ts: endTs,
        granularity: GRANULARITY,
        fee_pct: FEE_PCT,
        account_id: accountId,
      })
      if (res.status === 'success' && res.result) {
        setMetrics(summarizeBacktest(res.result))
      } else {
        setError(res.error || 'Backtest returned no result (not enough history?).')
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Preview failed. Please try again.')
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="bg-slate-800/60 rounded-lg border border-slate-700 p-4 space-y-3">
      <div className="flex items-center justify-between">
        <div className="flex items-center space-x-2">
          <FlaskConical className="w-4 h-4 text-amber-400" />
          <span className="text-sm font-semibold text-slate-200">Strategy Preview</span>
        </div>
        <button
          type="button"
          onClick={runPreview}
          disabled={loading || !canRun || !canWritePrefs}
          className="px-3 py-1.5 text-sm rounded-lg bg-amber-600 hover:bg-amber-500 disabled:opacity-50 disabled:cursor-not-allowed text-white font-medium transition-colors flex items-center space-x-1.5"
        >
          {loading ? <Loader2 className="w-4 h-4 animate-spin" /> : <FlaskConical className="w-4 h-4" />}
          <span>{loading ? 'Running…' : `Preview last ${LOOKBACK_DAYS} days`}</span>
        </button>
      </div>

      {!canRun && (
        <p className="text-xs text-slate-400">Select a trading pair to preview this configuration.</p>
      )}

      {error && (
        <div className="flex items-start space-x-2 text-sm text-red-400" role="alert">
          <AlertTriangle className="w-4 h-4 mt-0.5 flex-shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {metrics && (
        <>
          <div className="grid grid-cols-3 gap-3">
            {metrics.map((m) => (
              <div key={m.label} className="bg-slate-900/60 rounded p-2 text-center">
                <div className={`text-base font-bold ${TONE_CLASS[m.tone]}`}>{m.value}</div>
                <div className="text-[11px] text-slate-400 mt-0.5">{m.label}</div>
              </div>
            ))}
          </div>
          <p className="text-[11px] text-slate-500">
            Backtest over the last {LOOKBACK_DAYS} days ({GRANULARITY.toLowerCase().replace('_', ' ')} candles,
            {' '}{FEE_PCT}% fee). Past performance does not guarantee future results.
          </p>
        </>
      )}
    </div>
  )
}

export default StrategyPreview
