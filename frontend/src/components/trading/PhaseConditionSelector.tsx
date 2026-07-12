import { Plus, X } from 'lucide-react'
import { getReadableCondition, renderConditionFields } from './PhaseConditionFields'

// Condition types for indicator-based strategies
export type ConditionType =
  | 'rsi'
  | 'macd'
  | 'bb_percent'
  | 'ema_cross'
  | 'sma_cross'
  | 'vwap'
  | 'price_change'
  | 'stochastic'
  | 'volume'
  | 'volume_rsi'
  | 'gap_fill_pct'
  // Aggregate indicators (return 0 or 1)
  | 'ai_buy'
  | 'ai_sell'
  | 'bull_flag'
  | 'vwap_bounce_up'
  | 'vwap_bounce_down'
  | 'qfl_crack'
  // Live market conditions (real-time, not candle-based)
  | 'spread_pct'

export type Operator = 'greater_than' | 'less_than' | 'greater_equal' | 'less_equal' | 'crossing_above' | 'crossing_below' | 'increasing' | 'decreasing'

export type Timeframe =
  | 'ONE_MINUTE'
  | 'THREE_MINUTE'
  | 'FIVE_MINUTE'
  | 'FIFTEEN_MINUTE'
  | 'THIRTY_MINUTE'
  | 'ONE_HOUR'
  | 'TWO_HOUR'
  | 'SIX_HOUR'
  | 'ONE_DAY'
  | 'TWO_DAY'
  | 'THREE_DAY'
  | 'ONE_WEEK'
  | 'TWO_WEEK'
  | 'ONE_MONTH'

export interface PhaseCondition {
  id: string
  type: ConditionType
  operator: Operator
  value: number
  timeframe: Timeframe
  period?: number
  fast_period?: number
  slow_period?: number
  signal_period?: number
  std_dev?: number
  // QFL-specific
  lookback_candles?: number
  bounce_pct?: number
  crack_pct?: number
  base_timeframe?: Timeframe
}

interface PhaseConditionSelectorProps {
  title: string
  description: string
  conditions: PhaseCondition[]
  onChange: (conditions: PhaseCondition[]) => void
  allowMultiple?: boolean
  logic?: 'and' | 'or'
  onLogicChange?: (logic: 'and' | 'or') => void
}

// Available condition types for each phase
const CONDITION_TYPES: Record<ConditionType, { label: string; description: string; isAggregate?: boolean }> = {
  rsi: {
    label: 'RSI (Relative Strength Index)',
    description: 'Momentum oscillator (0-100). Oversold < 30, Overbought > 70',
  },
  macd: {
    label: 'MACD',
    description: 'Trend-following momentum. Histogram crossing above/below 0',
  },
  bb_percent: {
    label: 'Bollinger Band %',
    description: 'Position within bands. 0% = lower band, 100% = upper band',
  },
  ema_cross: {
    label: 'EMA',
    description: 'Price vs. exponential moving average, or the average’s own trend (increasing/decreasing).',
  },
  sma_cross: {
    label: 'SMA',
    description: 'Price vs. simple moving average, or the average’s own trend (increasing/decreasing).',
  },
  vwap: {
    label: 'VWAP',
    description: 'Price vs. Volume-Weighted Average Price, or VWAP’s own trend (increasing/decreasing).',
  },
  price_change: {
    label: 'Price Change %',
    description: 'Percentage change from previous candle',
  },
  stochastic: {
    label: 'Stochastic',
    description: 'Momentum oscillator (0-100). Oversold < 20, Overbought > 80',
  },
  volume: {
    label: 'Volume',
    description: 'Trading volume threshold',
  },
  volume_rsi: {
    label: 'Volume RSI',
    description: 'RSI applied to volume (0-100). >70 = volume surging, <30 = volume drying up.',
  },
  gap_fill_pct: {
    label: 'Gap Fill %',
    description: 'Percentage of synthetic/filler candles (0-100). High values = unreliable data.',
  },
  // Aggregate indicators (return 0 or 1)
  ai_buy: {
    label: 'AI Buy Signal',
    description: 'Multi-timeframe confluence analysis. Returns 1 when buy conditions align.',
    isAggregate: true,
  },
  ai_sell: {
    label: 'AI Sell Signal',
    description: 'Multi-timeframe confluence analysis. Returns 1 when sell conditions align.',
    isAggregate: true,
  },
  bull_flag: {
    label: 'Bull Flag Pattern',
    description: 'Technical pattern detection. Returns 1 when bull flag is identified.',
    isAggregate: true,
  },
  vwap_bounce_up: {
    label: 'VWAP Bounce Up',
    description: 'Bullish: price retested VWAP from above (wick touch) and last closed candle closed back above.',
    isAggregate: true,
  },
  vwap_bounce_down: {
    label: 'VWAP Bounce Down',
    description: 'Bearish: price retested VWAP from below (wick touch) and last closed candle closed back below.',
    isAggregate: true,
  },
  qfl_crack: {
    label: 'QFL Crack (Quick Fingers Luke)',
    description: 'Fires when price cracks below a historically validated support base. Classic panic-buy entry.',
    isAggregate: true,
  },
  spread_pct: {
    label: 'Spread %',
    description: 'Live bid-ask spread as % of mid price (e.g. 0.5 = 0.5%). Use > to block buys when spread is wide, or NOT > to require tight spread.',
  },
}

export const OPERATORS: Record<Operator, string> = {
  greater_than: '>',
  less_than: '<',
  greater_equal: '≥',
  less_equal: '≤',
  crossing_above: 'Crossing Above',
  crossing_below: 'Crossing Below',
  increasing: 'Increasing',
  decreasing: 'Decreasing',
}

// Strength presets for increasing/decreasing operators
export const STRENGTH_LEVELS: Record<string, { label: string; value: number }> = {
  any: { label: 'Any', value: 0 },
  mild: { label: 'Mild+ (>1%)', value: 1 },
  medium: { label: 'Medium+ (>2%)', value: 2 },
  strong: { label: 'Strong+ (>5%)', value: 5 },
  very_strong: { label: 'Very Strong (>10%)', value: 10 },
}


export const TIMEFRAMES: Record<Timeframe, string> = {
  ONE_MINUTE: '1m',
  THREE_MINUTE: '3m*',  // * = synthetic, aggregated from 1-minute candles
  FIVE_MINUTE: '5m',
  FIFTEEN_MINUTE: '15m',
  THIRTY_MINUTE: '30m',
  ONE_HOUR: '1h',
  TWO_HOUR: '2h',
  SIX_HOUR: '6h',
  ONE_DAY: '1d',
  TWO_DAY: '2d*',      // * = synthetic, aggregated from 1-day candles
  THREE_DAY: '3d*',    // * = synthetic, aggregated from 1-day candles
  ONE_WEEK: '1w*',     // * = synthetic, aggregated from 1-day candles
  TWO_WEEK: '2w*',     // * = synthetic, aggregated from 1-day candles
  ONE_MONTH: '1M*',    // * = synthetic, aggregated from 1-day candles (30 days)
}

function PhaseConditionSelector({
  title,
  description,
  conditions,
  onChange,
  allowMultiple = true,
  logic = 'and',
  onLogicChange,
}: PhaseConditionSelectorProps) {
  const addCondition = () => {
    const newCondition: PhaseCondition = {
      id: `cond_${Date.now()}_${Math.random()}`,
      type: 'rsi',
      operator: 'less_than',
      value: 30,
      timeframe: 'FIVE_MINUTE',
      period: 14,
    }
    onChange([...conditions, newCondition])
  }

  const removeCondition = (id: string) => {
    onChange(conditions.filter((c) => c.id !== id))
  }

  const updateCondition = (id: string, updates: Partial<PhaseCondition>) => {
    onChange(
      conditions.map((c) => {
        if (c.id !== id) return c

        // When changing type, reset parameters to defaults
        if (updates.type && updates.type !== c.type) {
          const newCondition: PhaseCondition = {
            ...c,
            type: updates.type,
            timeframe: c.timeframe || 'FIVE_MINUTE',
          }

          // Set default parameters based on type
          switch (updates.type) {
            case 'rsi':
              newCondition.period = 14
              newCondition.operator = 'less_than'
              newCondition.value = 30
              break
            case 'macd':
              newCondition.fast_period = 12
              newCondition.slow_period = 26
              newCondition.signal_period = 9
              newCondition.operator = 'crossing_above'
              newCondition.value = 0
              break
            case 'bb_percent':
              newCondition.period = 20
              newCondition.std_dev = 2
              newCondition.operator = 'less_than'
              newCondition.value = 0
              break
            case 'ema_cross':
            case 'sma_cross':
              newCondition.period = 50
              newCondition.operator = 'crossing_above'
              newCondition.value = 0
              break
            case 'vwap':
              newCondition.operator = 'crossing_above'
              newCondition.value = 0
              break
            case 'stochastic':
              newCondition.period = 14
              newCondition.operator = 'less_than'
              newCondition.value = 20
              break
            case 'price_change':
              newCondition.operator = 'less_than'
              newCondition.value = -2
              break
            case 'volume':
              newCondition.operator = 'greater_than'
              newCondition.value = 1000000
              break
            case 'volume_rsi':
              newCondition.period = 14
              newCondition.operator = 'greater_than'
              newCondition.value = 70
              break
            case 'gap_fill_pct':
              newCondition.operator = 'less_than'
              newCondition.value = 50
              break
            // Aggregate indicators (return 0 or 1, compare to 1 for "is active")
            case 'ai_buy':
            case 'ai_sell':
            case 'bull_flag':
            case 'vwap_bounce_up':
            case 'vwap_bounce_down':
              newCondition.operator = 'greater_than'
              newCondition.value = 0  // > 0 means signal is active (equals 1)
              break
            case 'qfl_crack':
              newCondition.operator = 'greater_than'
              newCondition.value = 0
              newCondition.lookback_candles = 100
              newCondition.bounce_pct = 3.0
              newCondition.crack_pct = 2.0
              newCondition.base_timeframe = 'ONE_HOUR'
              break
          }

          return newCondition
        }

        return { ...c, ...updates }
      })
    )
  }



  return (
    <div className="bg-slate-800 rounded-lg p-4 border border-slate-700">
      <div className="mb-3">
        <h4 className="text-md font-semibold text-white">{title}</h4>
        <p className="text-xs text-slate-400 mt-1">{description}</p>
      </div>

      {conditions.length > 0 && (
        <div className="space-y-3 mb-3">
          {conditions.map((condition, index) => (
            <div key={condition.id}>
              {index > 0 && allowMultiple && onLogicChange && (
                <div className="flex items-center justify-center my-2">
                  <button
                    type="button"
                    onClick={() => onLogicChange(logic === 'and' ? 'or' : 'and')}
                    className={`px-3 py-1 rounded text-xs font-medium ${
                      logic === 'and' ? 'bg-blue-600 text-white' : 'bg-purple-600 text-white'
                    }`}
                  >
                    {logic.toUpperCase()}
                  </button>
                </div>
              )}

              <div className="bg-slate-700/50 rounded-lg p-3 border border-slate-600">
                <div className="flex items-start gap-2 mb-2">
                  <div className="flex-1">
                    <div className="flex gap-2 mb-2">
                      <select
                        value={condition.type}
                        onChange={(e) =>
                          updateCondition(condition.id, { type: e.target.value as ConditionType })
                        }
                        className="flex-1 bg-slate-600 text-white px-3 py-2 rounded text-sm border border-slate-500 font-medium"
                      >
                        {Object.entries(CONDITION_TYPES).sort(([, a], [, b]) => a.label.localeCompare(b.label)).map(([value, { label }]) => (
                          <option key={value} value={value}>
                            {label}
                          </option>
                        ))}
                      </select>
                      {condition.type !== 'spread_pct' && (
                        <select
                          value={condition.timeframe || 'FIVE_MINUTE'}
                          onChange={(e) =>
                            updateCondition(condition.id, { timeframe: e.target.value as Timeframe })
                          }
                          className="bg-slate-600 text-white px-3 py-2 rounded text-sm border border-slate-500 font-medium"
                          title="Timeframe"
                        >
                          {Object.entries(TIMEFRAMES).map(([value, label]) => (
                            <option key={value} value={value}>
                              {label}
                            </option>
                          ))}
                        </select>
                      )}
                    </div>
                    <p className="text-xs text-slate-400">
                      {CONDITION_TYPES[condition.type].description}
                    </p>
                  </div>
                  <button
                    type="button"
                    onClick={() => removeCondition(condition.id)}
                    className="text-red-400 hover:text-red-300 transition-colors p-1"
                    title="Remove condition"
                  >
                    <X size={16} />
                  </button>
                </div>

                <div className="flex flex-wrap items-center gap-3">
                  {renderConditionFields(condition, updateCondition)}
                </div>

                {/* Human-readable summary */}
                <div className="mt-2 pt-2 border-t border-slate-600">
                  <span className="text-xs font-mono text-blue-300">
                    {getReadableCondition(condition)}
                  </span>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}

      {(allowMultiple || conditions.length === 0) && (
        <button
          type="button"
          onClick={addCondition}
          className="flex items-center gap-2 bg-blue-600 hover:bg-blue-700 text-white px-3 py-2 rounded text-sm transition-colors w-full justify-center"
        >
          <Plus size={16} />
          Add Condition
        </button>
      )}

      {conditions.length === 0 && (
        <p className="text-xs text-slate-500 text-center mt-2">No conditions - will use DCA settings only</p>
      )}
    </div>
  )
}

export default PhaseConditionSelector
