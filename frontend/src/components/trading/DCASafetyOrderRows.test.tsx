import { describe, it, expect } from 'vitest'
import { describeCondition } from './advancedConditionHelpers'
import type { Condition } from './AdvancedConditionBuilder'

function cond(overrides: Partial<Condition>): Condition {
  return {
    id: 'c1',
    type: 'rsi',
    operator: 'increasing',
    value: 0,
    timeframe: 'ONE_MINUTE',
    ...overrides,
  }
}

describe('describeCondition strength labels', () => {
  it('shows the dropdown label Any instead of raw 0', () => {
    expect(describeCondition(cond({ operator: 'increasing', value: 0 }))).toBe('rsi ↗ Any')
  })

  it('shows the dropdown label for other presets', () => {
    expect(describeCondition(cond({ operator: 'increasing', value: 2 }))).toBe(
      'rsi ↗ Medium+ (>2%)',
    )
    expect(describeCondition(cond({ operator: 'decreasing', value: 5 }))).toBe(
      'rsi ↘ Strong+ (>5%)',
    )
  })

  it('leaves non-directional operators untouched', () => {
    expect(describeCondition(cond({ operator: 'greater_than', value: 30 }))).toBe('rsi > 30')
  })

  it('falls back to the raw value when no preset matches', () => {
    expect(describeCondition(cond({ operator: 'increasing', value: 3 }))).toBe('rsi ↗ 3')
  })
})
