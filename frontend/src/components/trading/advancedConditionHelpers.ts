/**
 * Pure helpers and presets for AdvancedConditionBuilder. Extracted so the
 * component file only exports a component (keeps Fast Refresh happy).
 */

import type { RiskPreset, Condition, ConditionExpression } from './AdvancedConditionBuilder'

// Risk preset defaults for AI indicators
export const RISK_PRESETS: Record<RiskPreset, {
  label: string
  description: string
  min_confluence_score: number
  ai_confidence_threshold: number
}> = {
  aggressive: {
    label: 'Aggressive',
    description: 'Lower thresholds, more signals',
    min_confluence_score: 50,
    ai_confidence_threshold: 60,
  },
  moderate: {
    label: 'Moderate',
    description: 'Balanced risk/reward',
    min_confluence_score: 65,
    ai_confidence_threshold: 70,
  },
  conservative: {
    label: 'Conservative',
    description: 'Higher thresholds, fewer but stronger signals',
    min_confluence_score: 80,
    ai_confidence_threshold: 80,
  },
  speculative: {
    label: 'Speculative (2x Hunter)',
    description: 'Catalyst-hunt mode — respects the account Speculative Allocation cap; expect low win rate with asymmetric upside',
    min_confluence_score: 35,
    ai_confidence_threshold: 70,
  },
}

// Create empty expression
export const createEmptyExpression = (): ConditionExpression => ({
  groups: [],
  groupLogic: 'and',
})

// Strength presets for increasing/decreasing operators (min % change)
export const STRENGTH_LEVELS: Record<string, { label: string; value: number }> = {
  any: { label: 'Any', value: 0 },
  mild: { label: 'Mild+ (>1%)', value: 1 },
  medium: { label: 'Medium+ (>2%)', value: 2 },
  strong: { label: 'Strong+ (>5%)', value: 5 },
  very_strong: { label: 'Very Strong (>10%)', value: 10 },
}

// Dropdown label for a strength value (min % change). Falls back to the raw
// number when no preset matches so compact labels never mislead.
function strengthLabelFor(value: number): string {
  const hit = Object.values(STRENGTH_LEVELS).find(level => level.value === value)
  return hit ? hit.label : String(value)
}

const OPERATOR_SYMBOLS: Record<string, string> = {
  greater_than: '>',
  less_than: '<',
  greater_equal: '≥',
  less_equal: '≤',
  crossing_above: 'X↑',
  crossing_below: 'X↓',
  equal: '=',
  increasing: '↗',
  decreasing: '↘',
}

export function describeCondition(c: Condition): string {
  const op = OPERATOR_SYMBOLS[c.operator] || c.operator
  const value =
    c.operator === 'increasing' || c.operator === 'decreasing'
      ? strengthLabelFor(c.value)
      : String(c.value)
  return `${c.type} ${op} ${value}`
}
