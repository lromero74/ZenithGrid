import { useState, useEffect } from 'react'
import { useQuery } from '@tanstack/react-query'
import { botsApi } from '../services/api'
import { BarChart2, Check, X, Clock, Target, TrendingUp, TrendingDown, Minus } from 'lucide-react'
import { formatDateTime, parseUtcDate } from '../utils/dateFormat'
import { formatConditionTimeframe } from '../utils/indicatorConditions'
import { ModalClose } from './shared/ModalClose'

interface IndicatorLogsProps {
  botId: number
  isOpen: boolean
  onClose: () => void
}

interface ConditionDetail {
  type: string
  timeframe?: string
  operator?: string
  threshold?: number
  actual_value: number | null
  result: boolean
  negated?: boolean
  error?: string
  reason?: string
  previous_value?: number
  indicator?: string
}

interface IndicatorLog {
  id: number
  bot_id: number
  timestamp: string
  product_id: string
  phase: string
  evaluation_engine: string | null
  candle_start: string | null
  candle_close: string | null
  evaluation_latency_ms: number | null
  conditions_met: boolean
  conditions_detail: ConditionDetail[]
  indicators_snapshot: Record<string, unknown> | null
  current_price: number | null
}

function IndicatorLogs({ botId, isOpen, onClose }: IndicatorLogsProps) {
  const [filterPhase, setFilterPhase] = useState<string>('all')
  const [filterResult, setFilterResult] = useState<string>('all')

  const { data: logs = [], isLoading, refetch } = useQuery({
    queryKey: ['indicator-logs', botId],
    queryFn: () => {
      const since = new Date(Date.now() - 24 * 60 * 60 * 1000).toISOString()
      return botsApi.getIndicatorLogs(botId, 1000, 0, undefined, undefined, undefined, since)
    },
    enabled: isOpen,
    refetchInterval: isOpen ? 10000 : false,
  })
  const { data: telemetry } = useQuery({
    queryKey: ['indicator-scan-telemetry', botId],
    queryFn: () => botsApi.getScanTelemetry(botId),
    enabled: isOpen,
    refetchInterval: isOpen ? 10000 : false,
  })

  useEffect(() => {
    if (isOpen) {
      refetch()
    }
  }, [isOpen, refetch])

  useEffect(() => {
    const handleEscape = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && isOpen) {
        onClose()
      }
    }

    document.addEventListener('keydown', handleEscape)
    return () => document.removeEventListener('keydown', handleEscape)
  }, [isOpen, onClose])

  if (!isOpen) return null

  const filteredLogs = logs.filter((log: IndicatorLog) => {
    if (filterPhase !== 'all' && log.phase !== filterPhase) return false
    if (filterResult !== 'all') {
      if (filterResult === 'met' && !log.conditions_met) return false
      if (filterResult === 'not_met' && log.conditions_met) return false
    }
    return true
  })

  // Calculate stats for display
  const totalMet = logs.filter((log: IndicatorLog) => log.conditions_met).length
  const totalNotMet = logs.filter((log: IndicatorLog) => !log.conditions_met).length
  const retainedLatestPass = telemetry
    ? logs.filter((log: IndicatorLog) => {
        const timestamp = parseUtcDate(log.timestamp)
        const started = parseUtcDate(telemetry.started_at)
        const finished = telemetry.finished_at ? parseUtcDate(telemetry.finished_at) : Date.now()
        return timestamp >= started && timestamp <= finished
      }).length
    : 0
  const entryEngineLabel = telemetry?.entry_engine === 'stream'
    ? 'Streaming'
    : 'REST'
  const streamLatest = telemetry?.stream?.latest
  const streamCompleted = streamLatest
    ? streamLatest.evaluated_pairs + streamLatest.suppressed_pairs + streamLatest.failed_pairs
    : 0
  const degradedReasonLabels: Record<string, string> = {
    warming: 'Warming',
    disconnected: 'Disconnected',
    stale_timeframe: 'Stale timeframe',
    gap_repair: 'Gap repair',
    product_offline: 'Product offline',
    category_excluded: 'Category excluded',
    capacity_gated: 'Capacity gated',
    evaluation_failed: 'Evaluation failed',
    policy_suppressed: 'Policy suppressed',
  }

  const getPhaseLabel = (phase: string) => {
    switch (phase) {
      case 'base_order':
        return 'Entry'
      case 'safety_order':
        return 'DCA'
      case 'take_profit':
        return 'Exit'
      default:
        return phase
    }
  }

  const formatLatency = (latencyMs: number | null | undefined) => {
    if (latencyMs == null || !Number.isFinite(latencyMs)) return null
    if (latencyMs < 1000) return `${Math.round(latencyMs)} ms`
    return `${(latencyMs / 1000).toFixed(1)} s`
  }

  const getPhaseColor = (phase: string) => {
    switch (phase) {
      case 'base_order':
        return 'bg-green-600/20 border-green-600/50 text-green-400'
      case 'safety_order':
        return 'bg-yellow-600/20 border-yellow-600/50 text-yellow-400'
      case 'take_profit':
        return 'bg-purple-600/20 border-purple-600/50 text-purple-400'
      default:
        return 'bg-slate-600/20 border-slate-600/50 text-slate-400'
    }
  }

  const getIndicatorLabel = (type: string) => {
    const labels: Record<string, string> = {
      rsi: 'RSI',
      macd: 'MACD',
      bb_percent: 'BB%',
      ema_cross: 'EMA',
      sma_cross: 'SMA',
      stochastic: 'Stoch',
      volume: 'Volume',
      ai_buy: 'AI Buy',
      ai_sell: 'AI Sell',
      bull_flag: 'Bull Flag',
      price_drop: 'Price Drop',
      budget: 'Budget',
      spread_pct: 'Spread %',
      vwap: 'VWAP',
      price_change: 'Price Change %',
      volume_rsi: 'Volume RSI',
      gap_fill_pct: 'Gap Fill %',
      vwap_bounce_up: 'VWAP Bounce Up',
      vwap_bounce_down: 'VWAP Bounce Down',
      qfl_crack: 'QFL Crack',
      order_size: 'Order Size',
    }
    return labels[type] || type
  }

  const getOperatorSymbol = (operator: string) => {
    const symbols: Record<string, string> = {
      greater_than: '>',
      less_than: '<',
      greater_equal: '>=',
      less_equal: '<=',
      equal: '=',
      not_equal: '!=',
      crossing_above: 'crossing above',
      crossing_below: 'crossing below',
      increasing: 'increasing',
      decreasing: 'decreasing',
    }
    return symbols[operator] || operator
  }

  const formatValue = (value: number | null, type: string) => {
    if (value === null || value === undefined) return 'N/A'
    if (type === 'bb_percent') return `${value.toFixed(1)}%`
    if (type === 'spread_pct') return `${value.toFixed(3)}%`
    if (type === 'volume') return value.toLocaleString()
    // MACD values can be very small (e.g., 0.00000123), use scientific notation for tiny values
    if (type === 'macd') {
      if (Math.abs(value) < 0.000001 && value !== 0) {
        return value.toExponential(2)  // e.g., 1.23e-8
      }
      return value.toFixed(8)  // Show 8 decimal precision for MACD
    }
    // RSI and Stochastic are 0-100, show 1 decimal
    if (type === 'rsi' || type === 'stochastic') return value.toFixed(1)
    // Price drop values are BTC prices, show 8 decimals
    if (type === 'price_drop') return value.toFixed(8)
    return value.toFixed(4)  // Default: 4 decimals for other indicators
  }

  return (
    <div className="fixed inset-0 modal-viewport bg-black/50 flex items-center justify-center p-1 sm:p-3 z-50">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="indicator-log-title"
        className="bg-slate-900 rounded-lg w-full max-w-[98vw] sm:max-w-6xl h-[calc(100dvh-1rem)] sm:h-[94dvh] flex flex-col overflow-hidden border border-slate-700"
      >
        {/* Header */}
        <div className="shrink-0 px-3 py-2 sm:px-4 sm:py-3 border-b border-slate-700 flex items-center justify-between">
          <div className="flex items-center space-x-2.5">
            <BarChart2 className="w-5 h-5 text-cyan-400" />
            <div>
              <h3 id="indicator-log-title" className="text-lg font-bold">Indicator Evaluation Log</h3>
              <p className="text-xs text-slate-400">Bot #{botId} - Condition History</p>
            </div>
          </div>
          <ModalClose onClose={onClose} label="Close indicator evaluation log" />
        </div>

        <div
          data-testid="indicator-summary-scroll"
          className="min-h-0 shrink max-h-[32dvh] overflow-y-auto [@media(min-height:700px)]:shrink-0 [@media(min-height:700px)]:max-h-none [@media(min-height:700px)]:overflow-visible"
        >
          {telemetry && (
            <div className="p-2 sm:p-3 border-b border-slate-700 bg-slate-900/70">
            <div className="flex items-start justify-between gap-3 mb-2">
              <div>
                <h3 className="text-sm font-semibold text-slate-100">
                  {telemetry.entry_engine === 'stream' ? 'Latest REST monitor pass' : 'Latest monitor pass'}
                </h3>
                <p className="text-xs text-slate-400">
                  {telemetry.finished_at ? formatDateTime(telemetry.finished_at) : 'Currently running'}
                </p>
                <div className="mt-1 flex flex-wrap gap-1.5 text-[10px] sm:text-[11px]">
                  <span className="rounded border border-cyan-700/60 bg-cyan-950/40 px-2 py-0.5 text-cyan-200">
                    Configured base-entry owner: {entryEngineLabel}
                  </span>
                  {telemetry.observation_engine === 'stream_shadow' && (
                    <span className="rounded border border-blue-700/60 bg-blue-950/40 px-2 py-0.5 text-blue-200">
                      Observation: Shadow comparison
                    </span>
                  )}
                  <span className="rounded border border-slate-600 bg-slate-800 px-2 py-0.5 text-slate-300">
                    DCA and exits: REST
                  </span>
                </div>
              </div>
              <span className="text-xs text-slate-400">
                {telemetry.configured_pairs} configured
              </span>
            </div>
            <div className="grid grid-cols-4 sm:grid-cols-8 gap-1.5">
              {[
                ['Eligible', telemetry.eligible_pairs],
                ['Selected', telemetry.selected_pairs],
                ['Completed', telemetry.completed_pairs],
                ['Timed out', telemetry.timed_out_pairs],
                ['Errors', telemetry.error_pairs],
                ['Not completed', telemetry.not_completed_pairs],
                ['Deferred', telemetry.deferred_pairs],
                ['Saved details', retainedLatestPass],
              ].map(([label, value]) => (
                <div key={label} className="rounded-md border border-slate-700 bg-slate-800 px-1.5 py-1 text-center">
                  <div className="text-base font-semibold leading-tight text-slate-100">{value}</div>
                  <div className="text-[10px] leading-tight text-slate-400">{label}</div>
                </div>
              ))}
            </div>
            <p className="mt-2 text-[11px] leading-tight text-amber-300/90">
              Routine no-signal evaluations are not stored below. Saved logs are diagnostic details, not the total scan count.
            </p>
            </div>
          )}

          {telemetry?.stream && (
            <div className="border-b border-cyan-900/70 bg-cyan-950/20 p-2 sm:p-3">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div>
                <h3 className="text-sm font-semibold text-cyan-100">Streaming candle coverage</h3>
                <p className="text-xs text-slate-400">
                  Latest close {formatDateTime(telemetry.stream.latest.candle_close)}
                </p>
              </div>
              <div className="flex flex-wrap gap-1.5 text-[11px]">
                <span className="rounded border border-cyan-700/60 bg-cyan-950/50 px-2 py-0.5 text-cyan-100">
                  {streamCompleted} / {telemetry.stream.latest.eligible_pairs} completed
                </span>
                <span className="rounded border border-slate-600 bg-slate-800 px-2 py-0.5 text-slate-200">
                  {telemetry.stream.rolling.coverage_pct ?? 0}% rolling
                </span>
                {telemetry.stream.latest.evaluation_latency_ms_p95 !== null && (
                  <span className="rounded border border-slate-600 bg-slate-800 px-2 py-0.5 text-slate-200">
                    p95 {telemetry.stream.latest.evaluation_latency_ms_p95} ms
                  </span>
                )}
                {telemetry.stream.rolling.evaluation_latency_ms_p95 !== null && (
                  <span className="rounded border border-slate-600 bg-slate-800 px-2 py-0.5 text-slate-200">
                    rolling p95 {telemetry.stream.rolling.evaluation_latency_ms_p95} ms
                  </span>
                )}
              </div>
            </div>
            <div className="mt-2 grid grid-cols-5 gap-1.5">
              {[
                ['Evaluated', telemetry.stream.latest.evaluated_pairs],
                ['Suppressed', telemetry.stream.latest.suppressed_pairs],
                ['Pending', telemetry.stream.latest.pending_pairs],
                ['Failed', telemetry.stream.latest.failed_pairs],
                ['Rolling passes', telemetry.stream.rolling.passes],
              ].map(([label, value]) => (
                <div key={label} className="rounded border border-cyan-900/60 bg-slate-900/70 px-1.5 py-1 text-center">
                  <div className="text-sm font-semibold leading-tight text-slate-100">{value}</div>
                  <div className="text-[10px] leading-tight text-slate-400">{label}</div>
                </div>
              ))}
            </div>
            {telemetry.stream.latest.evaluated_pairs === 0
              && telemetry.stream.latest.pending_pairs > 0
              && ['warming', 'gap_repair', 'stale_timeframe'].some(
                reason => (telemetry.stream!.latest.degraded_reasons[reason] ?? 0) > 0,
              ) && (
              <p className="mt-2 rounded border border-amber-700/50 bg-amber-950/30 p-2 text-xs text-amber-200">
                <span className="block font-medium">Latest reported status</span>
                <span>Waiting for complete, current candle history before evaluating entry conditions.</span>
              </p>
            )}
            {Object.keys(telemetry.stream.latest.degraded_reasons).length > 0 && (
              <div className="mt-2 flex flex-wrap gap-1.5 text-[10px]">
                {Object.entries(telemetry.stream.latest.degraded_reasons).map(([reason, count]) => (
                  <span
                    key={reason}
                    className="rounded border border-amber-700/50 bg-amber-950/30 px-2 py-0.5 text-amber-200"
                  >
                    {degradedReasonLabels[reason] ?? reason}: {count}
                  </span>
                ))}
              </div>
            )}
            <p className="mt-2 text-[11px] leading-tight text-slate-400">
              Suppressed pairs were observed but intentionally blocked by current policy or readiness checks.
            </p>
            </div>
          )}
        </div>

        <div className="shrink-0 p-2 border-b border-slate-700 bg-slate-800/50">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2 sm:gap-3">
              <div className="flex items-center space-x-2">
                <label className="text-xs font-medium text-slate-300">Phase:</label>
                <select
                  value={filterPhase}
                  onChange={(e) => setFilterPhase(e.target.value)}
                  className="bg-slate-700 text-white px-2 py-1 rounded border border-slate-600 text-xs"
                >
                  <option value="all">All Phases</option>
                  <option value="base_order">Entry Only</option>
                  <option value="safety_order">DCA Only</option>
                  <option value="take_profit">Exit Only</option>
                </select>
              </div>
              <div className="flex items-center space-x-2">
                <label className="text-xs font-medium text-slate-300">Result:</label>
                <select
                  value={filterResult}
                  onChange={(e) => setFilterResult(e.target.value)}
                  className="bg-slate-700 text-white px-2 py-1 rounded border border-slate-600 text-xs"
                >
                  <option value="all">All (Debug Mode)</option>
                  <option value="met">✓ Matches Only</option>
                  <option value="not_met">✗ Failures Only</option>
                </select>
              </div>
            </div>
            <div className="flex items-center space-x-3">
              <span className="text-xs text-slate-400">
                ({filteredLogs.length} {filteredLogs.length === 1 ? 'entry' : 'entries'})
              </span>
              {filterResult === 'all' && (
                <span className="text-xs text-yellow-400 bg-yellow-900/20 border border-yellow-700/50 px-2 py-1 rounded">
                  Debug: Showing all evaluations
                </span>
              )}
            </div>
          </div>
        </div>

        {/* Logs List */}
        <div
          data-testid="indicator-log-scroll"
          className="min-h-24 flex-1 overflow-y-auto p-2 sm:min-h-0 sm:p-3 space-y-2"
        >
          {isLoading ? (
            <div className="text-center text-slate-400 py-8">Loading indicator logs...</div>
          ) : filteredLogs.length === 0 ? (
            <div className="text-center text-slate-400 py-8">
              {filterPhase === 'all' && filterResult === 'all'
                ? 'No retained indicator details yet. Check the latest monitor pass above for actual scan activity.'
                : 'No matching logs found with current filters.'}
            </div>
          ) : (
            filteredLogs.map((log: IndicatorLog) => (
              <div
                key={log.id}
                className="bg-slate-800 rounded-lg p-3 border border-slate-700 hover:border-slate-600 transition-colors"
              >
                {/* Header Row */}
                <div className="flex items-start justify-between mb-2">
                  <div className="flex items-center space-x-3">
                    {log.conditions_met ? (
                      <Check className="w-5 h-5 text-green-400" />
                    ) : (
                      <X className="w-5 h-5 text-red-400" />
                    )}
                    <div>
                      <div className="flex items-center space-x-2">
                        <span className={`px-2 py-0.5 rounded text-xs font-medium border ${getPhaseColor(log.phase)}`}>
                          {getPhaseLabel(log.phase)}
                        </span>
                        <span className={`px-2 py-0.5 rounded text-xs font-medium border ${
                          log.conditions_met
                            ? 'bg-green-600/20 border-green-600/50 text-green-400'
                            : 'bg-red-600/20 border-red-600/50 text-red-400'
                        }`}>
                          {log.conditions_met ? 'MET' : 'NOT MET'}
                        </span>
                      </div>
                      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 mt-1 text-xs text-slate-400">
                        <span className="flex items-center space-x-1">
                          <Clock className="w-3 h-3" />
                          <span>{formatDateTime(log.timestamp)}</span>
                        </span>
                        <span className="px-1.5 py-0.5 bg-cyan-600/20 border border-cyan-600/50 rounded text-xs font-medium text-cyan-300">
                          {log.product_id}
                        </span>
                        {log.evaluation_engine && (
                          <span className="px-1.5 py-0.5 bg-slate-700/60 border border-slate-600 rounded text-xs font-medium text-slate-200">
                            {log.evaluation_engine === 'stream' ? 'Stream' : 'REST'}
                          </span>
                        )}
                        {log.candle_close && (
                          <span>
                            Candle close {formatDateTime(log.candle_close)}
                          </span>
                        )}
                        {formatLatency(log.evaluation_latency_ms) && (
                          <span>
                            Latency {formatLatency(log.evaluation_latency_ms)}
                          </span>
                        )}
                        {log.current_price && (
                          <span className="flex items-center space-x-1">
                            <Target className="w-3 h-3" />
                            <span>{(() => {
                              const quoteCurrency = log.product_id?.split('-')[1] || 'BTC'
                              if (quoteCurrency === 'USD') {
                                return `${log.current_price.toFixed(2)} USD`
                              }
                              return `${log.current_price.toFixed(8)} BTC`
                            })()}</span>
                          </span>
                        )}
                      </div>
                    </div>
                  </div>
                </div>

                {/* Conditions Detail */}
                <div className="bg-slate-900/50 rounded p-2 border border-slate-700">
                  <p className="text-xs font-medium text-cyan-300 mb-1.5">Condition Evaluations:</p>
                  <div className="space-y-1.5">
                    {(log.conditions_detail || []).map((cond, idx) => {
                      const conditionTimeframe = formatConditionTimeframe(cond.type, cond.timeframe)
                      return (
                      <div
                        key={idx}
                        className={`flex flex-col sm:flex-row sm:items-center sm:justify-between gap-1 p-1.5 rounded text-sm ${
                          cond.result
                            ? 'bg-green-900/20 border border-green-700/30'
                            : 'bg-red-900/20 border border-red-700/30'
                        }`}
                      >
                        <div className="flex items-center space-x-2">
                          {cond.result ? (
                            <TrendingUp className="w-4 h-4 text-green-400" />
                          ) : cond.error ? (
                            <Minus className="w-4 h-4 text-yellow-400" />
                          ) : (
                            <TrendingDown className="w-4 h-4 text-red-400" />
                          )}
                          <span className="font-medium text-slate-200">
                            {getIndicatorLabel(cond.type)}
                          </span>
                          {conditionTimeframe && (
                            <span className="text-slate-400 text-xs">
                              ({conditionTimeframe})
                            </span>
                          )}
                          {cond.negated && (
                            <span className="px-1 py-0.5 bg-yellow-600/20 border border-yellow-600/50 rounded text-xs text-yellow-400">
                              NOT
                            </span>
                          )}
                        </div>
                        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs sm:ml-0 ml-6">
                          {cond.error || cond.reason ? (
                            <span className="text-yellow-400">{cond.error || cond.reason}</span>
                          ) : (cond.operator === 'increasing' || cond.operator === 'decreasing') && cond.previous_value !== undefined ? (
                            <span className="text-slate-400">
                              {formatValue(cond.previous_value, cond.type)} → {formatValue(cond.actual_value, cond.type)}
                              {' '}{cond.operator === 'increasing' ? '↑' : '↓'}
                              {cond.threshold ? ` (min ${cond.threshold}%)` : ''}
                            </span>
                          ) : (
                            <>
                              <span className="text-slate-400">
                                {formatValue(cond.actual_value, cond.type)} {getOperatorSymbol(cond.operator || '')} {cond.threshold ?? ''}
                              </span>
                              {cond.previous_value !== undefined && (
                                <span className="text-slate-500">
                                  (prev: {formatValue(cond.previous_value, cond.type)})
                                </span>
                              )}
                            </>
                          )}
                          <span className={cond.result ? 'text-green-400' : 'text-red-400'}>
                            {cond.result ? 'PASS' : 'FAIL'}
                          </span>
                        </div>
                      </div>
                      )
                    })}
                  </div>
                </div>
              </div>
            ))
          )}
        </div>

        {/* Footer */}
        <div className="shrink-0 px-3 py-2 border-t border-slate-700 bg-slate-800/50">
          <div className="flex items-center justify-between text-xs">
            <div className="flex items-center space-x-4 text-slate-400">
              <span>Total: {logs.length}</span>
              <span className="text-green-400">✓ Matched: {totalMet}</span>
              <span className="text-red-400">✗ Failed: {totalNotMet}</span>
            </div>
            <p className="text-slate-400">
              Refreshes automatically every 10 seconds
            </p>
          </div>
        </div>
      </div>
    </div>
  )
}

export default IndicatorLogs
