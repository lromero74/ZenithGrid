import type { PhaseCondition, Operator, Timeframe } from './PhaseConditionSelector'
import { OPERATORS, STRENGTH_LEVELS, TIMEFRAMES } from './PhaseConditionSelector'

// Per-condition-type field editors + readable summaries for the phase
// condition builder. Extracted verbatim from PhaseConditionSelector.

export function renderConditionFields(
condition: PhaseCondition,
updateCondition: (id: string, updates: Partial<PhaseCondition>) => void,
) {
  switch (condition.type) {
    case 'rsi':
      return (
        <>
          <div className="flex items-center gap-2">
            <label className="text-xs text-slate-400 w-16">Period:</label>
            <input
              type="number"
              value={condition.period || 14}
              onChange={(e) =>
                updateCondition(condition.id, { period: parseInt(e.target.value) })
              }
              min="2"
              max="100"
              className="w-20 bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
            />
          </div>
          <div className="flex items-center gap-2">
            <select
              value={condition.operator}
              onChange={(e) => {
                const newOp = e.target.value as Operator
                const updates: Partial<PhaseCondition> = { operator: newOp }
                if ((newOp === 'increasing' || newOp === 'decreasing') &&
                    condition.operator !== 'increasing' && condition.operator !== 'decreasing') {
                  updates.value = 0
                }
                updateCondition(condition.id, updates)
              }}
              className="bg-slate-600 text-white px-3 py-1 rounded text-sm border border-slate-500"
            >
              <option value="greater_than">&gt;</option>
              <option value="greater_equal">≥</option>
              <option value="less_than">&lt;</option>
              <option value="less_equal">≤</option>
              <option value="crossing_above">Crossing Above</option>
              <option value="crossing_below">Crossing Below</option>
              <option value="increasing">Increasing</option>
              <option value="decreasing">Decreasing</option>
            </select>
            {condition.operator === 'increasing' || condition.operator === 'decreasing' ? (
              <select
                value={condition.value || 0}
                onChange={(e) => updateCondition(condition.id, { value: parseFloat(e.target.value) })}
                className="bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
                title="Minimum % change strength"
              >
                {Object.entries(STRENGTH_LEVELS).map(([key, { label, value }]) => (
                  <option key={key} value={value}>{label}</option>
                ))}
              </select>
            ) : (
              <input
                type="number"
                value={condition.value}
                onChange={(e) => updateCondition(condition.id, { value: parseFloat(e.target.value) })}
                min="0"
                max="100"
                step="1"
                className="w-20 bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
              />
            )}
          </div>
        </>
      )

    case 'macd':
      return (
        <>
          <div className="flex items-center gap-2 flex-wrap">
            <div className="flex items-center gap-1">
              <label className="text-xs text-slate-400">Fast:</label>
              <input
                type="number"
                value={condition.fast_period || 12}
                onChange={(e) =>
                  updateCondition(condition.id, { fast_period: parseInt(e.target.value) })
                }
                min="5"
                max="50"
                className="w-16 bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
              />
            </div>
            <div className="flex items-center gap-1">
              <label className="text-xs text-slate-400">Slow:</label>
              <input
                type="number"
                value={condition.slow_period || 26}
                onChange={(e) =>
                  updateCondition(condition.id, { slow_period: parseInt(e.target.value) })
                }
                min="10"
                max="100"
                className="w-16 bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
              />
            </div>
            <div className="flex items-center gap-1">
              <label className="text-xs text-slate-400">Signal:</label>
              <input
                type="number"
                value={condition.signal_period || 9}
                onChange={(e) =>
                  updateCondition(condition.id, { signal_period: parseInt(e.target.value) })
                }
                min="5"
                max="50"
                className="w-16 bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
              />
            </div>
          </div>
          <div className="flex items-center gap-2">
            <span className="text-sm text-slate-300">Histogram</span>
            <select
              value={condition.operator}
              onChange={(e) => {
                const newOp = e.target.value as Operator
                const updates: Partial<PhaseCondition> = { operator: newOp }
                if ((newOp === 'increasing' || newOp === 'decreasing') &&
                    condition.operator !== 'increasing' && condition.operator !== 'decreasing') {
                  updates.value = 0
                }
                updateCondition(condition.id, updates)
              }}
              className="bg-slate-600 text-white px-3 py-1 rounded text-sm border border-slate-500"
            >
              <option value="crossing_above">Crossing Above</option>
              <option value="crossing_below">Crossing Below</option>
              <option value="greater_than">&gt;</option>
              <option value="greater_equal">≥</option>
              <option value="less_than">&lt;</option>
              <option value="less_equal">≤</option>
              <option value="increasing">Increasing</option>
              <option value="decreasing">Decreasing</option>
            </select>
            {condition.operator === 'increasing' || condition.operator === 'decreasing' ? (
              <select
                value={condition.value || 0}
                onChange={(e) => updateCondition(condition.id, { value: parseFloat(e.target.value) })}
                className="bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
                title="Minimum % change strength"
              >
                {Object.entries(STRENGTH_LEVELS).map(([key, { label, value }]) => (
                  <option key={key} value={value}>{label}</option>
                ))}
              </select>
            ) : (
              <input
                type="number"
                value={condition.value}
                onChange={(e) => updateCondition(condition.id, { value: parseFloat(e.target.value) })}
                step="0.0001"
                className="w-24 bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
              />
            )}
          </div>
        </>
      )

    case 'bb_percent':
      return (
        <>
          <div className="flex items-center gap-2">
            <label className="text-xs text-slate-400">Period:</label>
            <input
              type="number"
              value={condition.period || 20}
              onChange={(e) =>
                updateCondition(condition.id, { period: parseInt(e.target.value) })
              }
              min="5"
              max="100"
              className="w-20 bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
            />
            <label className="text-xs text-slate-400">Std Dev:</label>
            <input
              type="number"
              value={condition.std_dev || 2}
              onChange={(e) =>
                updateCondition(condition.id, { std_dev: parseFloat(e.target.value) })
              }
              min="1"
              max="5"
              step="0.1"
              className="w-20 bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
            />
          </div>
          <div className="flex items-center gap-2">
            <select
              value={condition.operator}
              onChange={(e) => {
                const newOp = e.target.value as Operator
                const updates: Partial<PhaseCondition> = { operator: newOp }
                if ((newOp === 'increasing' || newOp === 'decreasing') &&
                    condition.operator !== 'increasing' && condition.operator !== 'decreasing') {
                  updates.value = 0
                }
                updateCondition(condition.id, updates)
              }}
              className="bg-slate-600 text-white px-3 py-1 rounded text-sm border border-slate-500"
            >
              <option value="greater_than">&gt;</option>
              <option value="greater_equal">≥</option>
              <option value="less_than">&lt;</option>
              <option value="less_equal">≤</option>
              <option value="crossing_above">Crossing Above</option>
              <option value="crossing_below">Crossing Below</option>
              <option value="increasing">Increasing</option>
              <option value="decreasing">Decreasing</option>
            </select>
            {condition.operator === 'increasing' || condition.operator === 'decreasing' ? (
              <select
                value={condition.value || 0}
                onChange={(e) => updateCondition(condition.id, { value: parseFloat(e.target.value) })}
                className="bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
                title="Minimum % change strength"
              >
                {Object.entries(STRENGTH_LEVELS).map(([key, { label, value }]) => (
                  <option key={key} value={value}>{label}</option>
                ))}
              </select>
            ) : (
              <>
                <input
                  type="number"
                  value={condition.value ?? ''}
                  onChange={(e) => updateCondition(condition.id, { value: parseFloat(e.target.value) })}
                  min="0"
                  max="100"
                  step="1"
                  className="w-20 bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
                />
                <span className="text-xs text-slate-400">%</span>
              </>
            )}
          </div>
        </>
      )

    case 'ema_cross':
    case 'sma_cross':
      return (
        <>
          <div className="flex items-center gap-2">
            <label className="text-xs text-slate-400">Period:</label>
            <input
              type="number"
              value={condition.period || 50}
              onChange={(e) =>
                updateCondition(condition.id, { period: parseInt(e.target.value) })
              }
              min="5"
              max="200"
              className="w-20 bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
            />
          </div>
          <div className="flex items-center gap-2">
            <span className="text-sm text-slate-300">Price</span>
            <select
              value={condition.operator}
              onChange={(e) => {
                const newOp = e.target.value as Operator
                const updates: Partial<PhaseCondition> = { operator: newOp }
                if ((newOp === 'increasing' || newOp === 'decreasing') &&
                    condition.operator !== 'increasing' && condition.operator !== 'decreasing') {
                  updates.value = 0
                }
                updateCondition(condition.id, updates)
              }}
              className="bg-slate-600 text-white px-3 py-1 rounded text-sm border border-slate-500"
            >
              <option value="greater_than">&gt;</option>
              <option value="greater_equal">≥</option>
              <option value="less_than">&lt;</option>
              <option value="less_equal">≤</option>
              <option value="crossing_above">Crossing Above</option>
              <option value="crossing_below">Crossing Below</option>
              <option value="increasing">Increasing</option>
              <option value="decreasing">Decreasing</option>
            </select>
            <span className="text-sm text-slate-300">{condition.type === 'ema_cross' ? 'EMA' : 'SMA'}</span>
            {condition.operator === 'increasing' || condition.operator === 'decreasing' ? (
              <select
                value={condition.value || 0}
                onChange={(e) => updateCondition(condition.id, { value: parseFloat(e.target.value) })}
                className="bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
                title="Minimum % change strength"
              >
                {Object.entries(STRENGTH_LEVELS).map(([key, { label, value }]) => (
                  <option key={key} value={value}>{label}</option>
                ))}
              </select>
            ) : (
              <input
                type="number"
                value={condition.value}
                onChange={(e) => updateCondition(condition.id, { value: parseFloat(e.target.value) })}
                step="0.01"
                className="w-20 bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
              />
            )}
          </div>
        </>
      )

    case 'vwap':
      return (
        <div className="flex items-center gap-2 flex-wrap">
          <span className="text-sm text-slate-300">Price</span>
          <select
            value={condition.operator}
            onChange={(e) => {
              const newOp = e.target.value as Operator
              const updates: Partial<PhaseCondition> = { operator: newOp }
              if ((newOp === 'increasing' || newOp === 'decreasing') &&
                  condition.operator !== 'increasing' && condition.operator !== 'decreasing') {
                updates.value = 0
              }
              updateCondition(condition.id, updates)
            }}
            className="bg-slate-600 text-white px-3 py-1 rounded text-sm border border-slate-500"
          >
            <option value="greater_than">Above (&gt;)</option>
            <option value="less_than">Below (&lt;)</option>
            <option value="crossing_above">Crossing Above</option>
            <option value="crossing_below">Crossing Below</option>
            <option value="increasing">Increasing</option>
            <option value="decreasing">Decreasing</option>
          </select>
          <span className="text-sm text-slate-300">VWAP</span>
          {condition.operator === 'increasing' || condition.operator === 'decreasing' ? (
            <select
              value={condition.value || 0}
              onChange={(e) => updateCondition(condition.id, { value: parseFloat(e.target.value) })}
              className="bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
              title="Minimum % change strength"
            >
              {Object.entries(STRENGTH_LEVELS).map(([key, { label, value }]) => (
                <option key={key} value={value}>{label}</option>
              ))}
            </select>
          ) : null}
        </div>
      )

    case 'stochastic':
      return (
        <>
          <div className="flex items-center gap-2">
            <label className="text-xs text-slate-400">Period:</label>
            <input
              type="number"
              value={condition.period || 14}
              onChange={(e) =>
                updateCondition(condition.id, { period: parseInt(e.target.value) })
              }
              min="5"
              max="50"
              className="w-20 bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
            />
          </div>
          <div className="flex items-center gap-2">
            <select
              value={condition.operator}
              onChange={(e) => {
                const newOp = e.target.value as Operator
                const updates: Partial<PhaseCondition> = { operator: newOp }
                if ((newOp === 'increasing' || newOp === 'decreasing') &&
                    condition.operator !== 'increasing' && condition.operator !== 'decreasing') {
                  updates.value = 0
                }
                updateCondition(condition.id, updates)
              }}
              className="bg-slate-600 text-white px-3 py-1 rounded text-sm border border-slate-500"
            >
              <option value="greater_than">&gt;</option>
              <option value="greater_equal">≥</option>
              <option value="less_than">&lt;</option>
              <option value="less_equal">≤</option>
              <option value="crossing_above">Crossing Above</option>
              <option value="crossing_below">Crossing Below</option>
              <option value="increasing">Increasing</option>
              <option value="decreasing">Decreasing</option>
            </select>
            {condition.operator === 'increasing' || condition.operator === 'decreasing' ? (
              <select
                value={condition.value || 0}
                onChange={(e) => updateCondition(condition.id, { value: parseFloat(e.target.value) })}
                className="bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
                title="Minimum % change strength"
              >
                {Object.entries(STRENGTH_LEVELS).map(([key, { label, value }]) => (
                  <option key={key} value={value}>{label}</option>
                ))}
              </select>
            ) : (
              <input
                type="number"
                value={condition.value}
                onChange={(e) => updateCondition(condition.id, { value: parseFloat(e.target.value) })}
                min="0"
                max="100"
                step="1"
                className="w-20 bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
              />
            )}
          </div>
        </>
      )

    case 'price_change':
      return (
        <div className="flex items-center gap-2">
          <span className="text-sm text-slate-300">Price change</span>
          <select
            value={condition.operator}
            onChange={(e) => {
              const newOp = e.target.value as Operator
              const updates: Partial<PhaseCondition> = { operator: newOp }
              if ((newOp === 'increasing' || newOp === 'decreasing') &&
                  condition.operator !== 'increasing' && condition.operator !== 'decreasing') {
                updates.value = 0
              }
              updateCondition(condition.id, updates)
            }}
            className="bg-slate-600 text-white px-3 py-1 rounded text-sm border border-slate-500"
          >
            <option value="greater_than">&gt;</option>
            <option value="greater_equal">≥</option>
            <option value="less_than">&lt;</option>
            <option value="less_equal">≤</option>
            <option value="crossing_above">Crossing Above</option>
            <option value="crossing_below">Crossing Below</option>
            <option value="increasing">Increasing</option>
            <option value="decreasing">Decreasing</option>
          </select>
          {condition.operator === 'increasing' || condition.operator === 'decreasing' ? (
            <select
              value={condition.value || 0}
              onChange={(e) => updateCondition(condition.id, { value: parseFloat(e.target.value) })}
              className="bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
              title="Minimum % change strength"
            >
              {Object.entries(STRENGTH_LEVELS).map(([key, { label, value }]) => (
                <option key={key} value={value}>{label}</option>
              ))}
            </select>
          ) : (
            <>
              <input
                type="number"
                value={condition.value}
                onChange={(e) => updateCondition(condition.id, { value: parseFloat(e.target.value) })}
                step="0.1"
                className="w-24 bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
              />
              <span className="text-xs text-slate-400">%</span>
            </>
          )}
        </div>
      )

    case 'volume':
      return (
        <div className="flex items-center gap-2">
          <span className="text-sm text-slate-300">Volume</span>
          <select
            value={condition.operator}
            onChange={(e) => updateCondition(condition.id, { operator: e.target.value as Operator })}
            className="bg-slate-600 text-white px-3 py-1 rounded text-sm border border-slate-500"
          >
            <option value="greater_than">&gt;</option>
            <option value="greater_equal">≥</option>
            <option value="less_than">&lt;</option>
            <option value="less_equal">≤</option>
            <option value="crossing_above">Crossing Above</option>
            <option value="crossing_below">Crossing Below</option>
          </select>
          <input
            type="number"
            value={condition.value}
            onChange={(e) => updateCondition(condition.id, { value: parseFloat(e.target.value) })}
            step="1000"
            className="w-32 bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
          />
        </div>
      )

    case 'volume_rsi':
      return (
        <>
          <div className="flex items-center gap-2">
            <label className="text-xs text-slate-400">Period:</label>
            <input
              type="number"
              value={condition.period || 14}
              onChange={(e) =>
                updateCondition(condition.id, { period: parseInt(e.target.value) })
              }
              min="5"
              max="100"
              className="w-20 bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
            />
          </div>
          <div className="flex items-center gap-2">
            <select
              value={condition.operator}
              onChange={(e) => {
                const newOp = e.target.value as Operator
                const updates: Partial<PhaseCondition> = { operator: newOp }
                if ((newOp === 'increasing' || newOp === 'decreasing') &&
                    condition.operator !== 'increasing' && condition.operator !== 'decreasing') {
                  updates.value = 0
                }
                updateCondition(condition.id, updates)
              }}
              className="bg-slate-600 text-white px-3 py-1 rounded text-sm border border-slate-500"
            >
              <option value="greater_than">&gt;</option>
              <option value="greater_equal">≥</option>
              <option value="less_than">&lt;</option>
              <option value="less_equal">≤</option>
              <option value="crossing_above">Crossing Above</option>
              <option value="crossing_below">Crossing Below</option>
              <option value="increasing">Increasing</option>
              <option value="decreasing">Decreasing</option>
            </select>
            {condition.operator === 'increasing' || condition.operator === 'decreasing' ? (
              <select
                value={condition.value || 0}
                onChange={(e) => updateCondition(condition.id, { value: parseFloat(e.target.value) })}
                className="bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
                title="Minimum % change strength"
              >
                {Object.entries(STRENGTH_LEVELS).map(([key, { label, value }]) => (
                  <option key={key} value={value}>{label}</option>
                ))}
              </select>
            ) : (
              <input
                type="number"
                value={condition.value}
                onChange={(e) => updateCondition(condition.id, { value: parseFloat(e.target.value) })}
                min="0"
                max="100"
                step="1"
                className="w-20 bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
              />
            )}
          </div>
        </>
      )

    case 'gap_fill_pct':
      return (
        <div className="flex items-center gap-2">
          <span className="text-sm text-slate-300">Gap fill</span>
          <select
            value={condition.operator}
            onChange={(e) => {
              const newOp = e.target.value as Operator
              const updates: Partial<PhaseCondition> = { operator: newOp }
              if ((newOp === 'increasing' || newOp === 'decreasing') &&
                  condition.operator !== 'increasing' && condition.operator !== 'decreasing') {
                updates.value = 0
              }
              updateCondition(condition.id, updates)
            }}
            className="bg-slate-600 text-white px-3 py-1 rounded text-sm border border-slate-500"
          >
            <option value="greater_than">&gt;</option>
            <option value="greater_equal">≥</option>
            <option value="less_than">&lt;</option>
            <option value="less_equal">≤</option>
            <option value="crossing_above">Crossing Above</option>
            <option value="crossing_below">Crossing Below</option>
            <option value="increasing">Increasing</option>
            <option value="decreasing">Decreasing</option>
          </select>
          {condition.operator === 'increasing' || condition.operator === 'decreasing' ? (
            <select
              value={condition.value || 0}
              onChange={(e) => updateCondition(condition.id, { value: parseFloat(e.target.value) })}
              className="bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
              title="Minimum % change strength"
            >
              {Object.entries(STRENGTH_LEVELS).map(([key, { label, value }]) => (
                <option key={key} value={value}>{label}</option>
              ))}
            </select>
          ) : (
            <>
              <input
                type="number"
                value={condition.value}
                onChange={(e) => updateCondition(condition.id, { value: parseFloat(e.target.value) })}
                step="0.1"
                className="w-24 bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
              />
              <span className="text-xs text-slate-400">%</span>
            </>
          )}
        </div>
      )

    // Aggregate indicators (return 0 or 1)
    case 'ai_buy':
    case 'ai_sell':
    case 'bull_flag':
      return (
        <div className="flex items-center gap-2">
          <span className="text-sm text-slate-300">
            {condition.type === 'ai_buy' ? 'AI Buy Signal' :
             condition.type === 'ai_sell' ? 'AI Sell Signal' :
             'Bull Flag Pattern'}
          </span>
          <span className="text-sm text-green-400 font-medium">= Active (1)</span>
          <span className="text-xs text-slate-500 ml-2">
            (Triggers when multi-timeframe analysis signals {condition.type === 'ai_sell' ? 'sell' : 'buy'})
          </span>
        </div>
      )

    case 'vwap_bounce_up':
      return (
        <div className="flex flex-col gap-1.5">
          <div className="flex items-center gap-2">
            <span className="text-sm text-green-400 font-medium">▲ Bullish VWAP Bounce</span>
            <span className="text-sm text-green-400 font-medium">= Active (1)</span>
          </div>
          <p className="text-xs text-slate-400">
            Fires when: penultimate closed candle's <strong>low ≤ VWAP</strong> (wick retest) and
            last closed candle's <strong>close &gt; VWAP</strong> (bounce confirmation).
          </p>
        </div>
      )

    case 'vwap_bounce_down':
      return (
        <div className="flex flex-col gap-1.5">
          <div className="flex items-center gap-2">
            <span className="text-sm text-red-400 font-medium">▼ Bearish VWAP Bounce</span>
            <span className="text-sm text-red-400 font-medium">= Active (1)</span>
          </div>
          <p className="text-xs text-slate-400">
            Fires when: penultimate closed candle's <strong>high ≥ VWAP</strong> (wick retest) and
            last closed candle's <strong>close &lt; VWAP</strong> (bounce confirmation).
          </p>
        </div>
      )

    case 'qfl_crack':
      return (
        <div className="flex flex-col gap-2">
          <div className="flex items-center gap-2">
            <span className="text-sm text-amber-400 font-medium">⚡ QFL Crack</span>
            <span className="text-sm text-amber-400 font-medium">= Active (1)</span>
          </div>
          <div className="flex items-center gap-3 flex-wrap">
            <div className="flex items-center gap-1.5">
              <label className="text-xs text-slate-400 whitespace-nowrap">Base TF:</label>
              <select
                value={condition.base_timeframe || 'ONE_HOUR'}
                onChange={(e) => updateCondition(condition.id, { base_timeframe: e.target.value as Timeframe })}
                className="bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
                title="Timeframe for identifying support bases (use a higher TF than the condition timeframe for the pro setup)"
              >
                {Object.entries(TIMEFRAMES).map(([value, label]) => (
                  <option key={value} value={value}>{label}</option>
                ))}
              </select>
            </div>
            <div className="flex items-center gap-1.5">
              <label className="text-xs text-slate-400 whitespace-nowrap">Lookback:</label>
              <input
                type="number"
                value={condition.lookback_candles ?? 100}
                onChange={(e) => updateCondition(condition.id, { lookback_candles: parseInt(e.target.value) })}
                min="20" max="500" step="10"
                className="w-20 bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
              />
            </div>
            <div className="flex items-center gap-1.5">
              <label className="text-xs text-slate-400 whitespace-nowrap">Min bounce %:</label>
              <input
                type="number"
                value={condition.bounce_pct ?? 3.0}
                onChange={(e) => updateCondition(condition.id, { bounce_pct: parseFloat(e.target.value) })}
                min="0.5" max="20" step="0.5"
                className="w-16 bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
              />
            </div>
            <div className="flex items-center gap-1.5">
              <label className="text-xs text-slate-400 whitespace-nowrap">Crack %:</label>
              <input
                type="number"
                value={condition.crack_pct ?? 2.0}
                onChange={(e) => updateCondition(condition.id, { crack_pct: parseFloat(e.target.value) })}
                min="0.1" max="20" step="0.1"
                className="w-16 bg-slate-600 text-white px-2 py-1 rounded text-sm border border-slate-500"
              />
            </div>
          </div>
          <p className="text-xs text-slate-400">
            Fires when price drops <strong>{condition.crack_pct ?? 2}%</strong> below a base
            (identified on <strong>{TIMEFRAMES[condition.base_timeframe || 'ONE_HOUR']}</strong>) that bounced
            at least <strong>{condition.bounce_pct ?? 3}%</strong> (scans last <strong>{condition.lookback_candles ?? 100}</strong> candles).
          </p>
        </div>
      )
  }
}


export function getReadableCondition(condition: PhaseCondition): string {
  const op = OPERATORS[condition.operator]
  const tf = TIMEFRAMES[condition.timeframe || 'FIVE_MINUTE']
  const isDirectional = condition.operator === 'increasing' || condition.operator === 'decreasing'
  const strengthLabel = isDirectional && condition.value > 0 ? ` (>${condition.value}%)` : ''

  switch (condition.type) {
    case 'rsi':
      return isDirectional
        ? `[${tf}] RSI(${condition.period || 14}) ${op}${strengthLabel}`
        : `[${tf}] RSI(${condition.period || 14}) ${op} ${condition.value}`
    case 'macd':
      return isDirectional
        ? `[${tf}] MACD Histogram(${condition.fast_period},${condition.slow_period},${condition.signal_period}) ${op}${strengthLabel}`
        : `[${tf}] MACD Histogram(${condition.fast_period},${condition.slow_period},${condition.signal_period}) ${op} ${condition.value}`
    case 'bb_percent':
      return isDirectional
        ? `[${tf}] BB%(${condition.period},${condition.std_dev}) ${op}${strengthLabel}`
        : `[${tf}] BB%(${condition.period},${condition.std_dev}) ${op} ${condition.value}%`
    case 'ema_cross':
      return isDirectional
        ? `[${tf}] EMA(${condition.period}) ${op}${strengthLabel}`
        : `[${tf}] Price ${op} EMA(${condition.period})`
    case 'sma_cross':
      return isDirectional
        ? `[${tf}] SMA(${condition.period}) ${op}${strengthLabel}`
        : `[${tf}] Price ${op} SMA(${condition.period})`
    case 'vwap':
      return isDirectional
        ? `[${tf}] VWAP ${op}${strengthLabel}`
        : `[${tf}] Price ${op} VWAP`
    case 'stochastic':
      return isDirectional
        ? `[${tf}] Stochastic(${condition.period}) ${op}${strengthLabel}`
        : `[${tf}] Stochastic(${condition.period}) ${op} ${condition.value}`
    case 'price_change':
      return isDirectional
        ? `[${tf}] Price Change ${op}${strengthLabel}`
        : `[${tf}] Price Change ${op} ${condition.value}%`
    case 'volume':
      return `[${tf}] Volume ${op} ${condition.value}`
    case 'volume_rsi':
      return isDirectional
        ? `[${tf}] Volume RSI(${condition.period || 14}) ${op}${strengthLabel}`
        : `[${tf}] Volume RSI(${condition.period || 14}) ${op} ${condition.value}`
    case 'gap_fill_pct':
      return isDirectional
        ? `[${tf}] Gap Fill % ${op}${strengthLabel}`
        : `[${tf}] Gap Fill % ${op} ${condition.value}%`
    // Aggregate indicators
    case 'ai_buy':
      return `[${tf}] AI Buy Signal = Active`
    case 'ai_sell':
      return `[${tf}] AI Sell Signal = Active`
    case 'bull_flag':
      return `[${tf}] Bull Flag Pattern = Active`
    case 'vwap_bounce_up':
      return `[${tf}] VWAP Bounce Up = Active`
    case 'vwap_bounce_down':
      return `[${tf}] VWAP Bounce Down = Active`
    case 'qfl_crack': {
      const btf = TIMEFRAMES[condition.base_timeframe || 'ONE_HOUR']
      return `[${tf}] QFL Crack (base:${btf}, bounce≥${condition.bounce_pct ?? 3}%, crack≥${condition.crack_pct ?? 2}%) = Active`
    }
    default:
      return 'Unknown condition'
  }
}
