import type { Operator, Timeframe } from './PhaseConditionSelector'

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

