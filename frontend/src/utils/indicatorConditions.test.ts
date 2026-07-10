import { describe, expect, test } from 'vitest'
import { formatConditionTimeframe, isTimeframeScopedCondition } from './indicatorConditions'

describe('indicator condition timeframe display', () => {
  test('hides timeframe for live spread conditions', () => {
    expect(isTimeframeScopedCondition('spread_pct')).toBe(false)
    expect(formatConditionTimeframe('spread_pct', 'FIFTEEN_MINUTE')).toBeNull()
  })

  test('formats candle timeframe conditions', () => {
    expect(isTimeframeScopedCondition('rsi')).toBe(true)
    expect(formatConditionTimeframe('rsi', 'FIFTEEN_MINUTE')).toBe('FIFTEEN MINUTE')
  })

  test('hides sentinel and missing timeframes', () => {
    expect(formatConditionTimeframe('budget', 'required')).toBeNull()
    expect(formatConditionTimeframe('rsi', undefined)).toBeNull()
  })
})
