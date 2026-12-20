import {
  ConditionExpression,
  ConditionGroup,
  Condition,
  Timeframe,
} from './AdvancedConditionBuilder'
import { createEmptyExpression } from './advancedConditionHelpers'
import { ConditionType } from './PhaseConditionSelector'
import { getDCAMultiplier } from '../bots/botUtils'

// Safe number parsing that returns undefined for invalid input (instead of NaN)
export const safeParseFloat = (value: string): number | undefined => {
  const parsed = parseFloat(value)
  return isNaN(parsed) ? undefined : parsed
}

export const safeParseInt = (value: string): number | undefined => {
  const parsed = parseInt(value, 10)
  return isNaN(parsed) ? undefined : parsed
}

// Numeric input helper — allows the field to be empty while typing,
// applies the default only when the user leaves the field blank.
export const numericProps = (
  current: number | string | null | undefined,
  fallback: number,
  commit: (v: number | '') => void,
  isInt = false,
) => ({
  value: current === '' || current === null || current === undefined ? '' : current,
  onChange: (e: React.ChangeEvent<HTMLInputElement>) => {
    if (e.target.value === '') { commit(''); return }
    const v = isInt ? safeParseInt(e.target.value) : safeParseFloat(e.target.value)
    if (v !== undefined) commit(v)
  },
  onBlur: (e: React.ChangeEvent<HTMLInputElement>) => {
  const raw = e.target.value
  const v = isInt ? safeParseInt(raw) : safeParseFloat(raw)
  if (v === undefined || raw === '') {
    commit(fallback)
    return
  }
  commit(v)
  },
  onKeyDown: (e: React.KeyboardEvent<HTMLInputElement>) => {
  if (e.key === 'Enter') {
    e.currentTarget.blur()
  }
  },
})

export interface DCABudgetBreakdown {
  totalBudget: number
  budgetPerDeal: number
  baseOrderSize: number
  safetyOrders: { order: number; size: number; total: number }[]
  totalCapitalPerDeal: number
  maxSimultaneousCapital: number
  budgetUtilization: number  // %
  isOverAllocated: boolean  // True if minimum enforcement causes over-budget
  minimumEnforced: boolean  // True if any order was bumped to minimum
}

// DCA ladder calculation: divides the bot's budget equally among
// max concurrent deals, then within each deal splits budget across a base order
// plus exponentially scaled safety orders. Mirrors the backend authority
// (backend/app/strategies/safety_order_calculator.py::calculate_safety_order_size):
//   percentage_of_base: SO_i = base * (safety_order_percentage / 100) * scale^(i-1)
//   fixed / fixed_btc:  SO_i = base * scale^(i-1)  (auto-calculate style)
export function calculateDCABudget(
  aggregateValue: number,
  budgetPercentage: number,
  maxConcurrentDeals: number,
  maxSafetyOrders: number,
  safetyOrderVolumeScale: number,
  exchangeMinimum: number,
  safetyOrderPercentage = 50.0,
  safetyOrderType = 'percentage_of_base'
): DCABudgetBreakdown | null {
  const totalBudget = (aggregateValue * budgetPercentage) / 100

  // L2: no budget → not computable, like calculateSoftCeiling's null
  // contract. A minimum-enforced breakdown against a zero budget
  // would fabricate order sizes (and the auto-calc effect would
  // write them into the bot config).
  if (!(totalBudget > 0)) return null

  // Budget per deal (divided by max concurrent deals)
  // NOTE: We divide by maxConcurrentDeals, NOT numPairs
  // The bot can analyze many pairs but only open maxConcurrentDeals positions at once
  const budgetPerDeal = totalBudget / Math.max(1, maxConcurrentDeals)

  // Per-SO coefficient matching the backend: a fraction of base for
  // percentage_of_base, whole-base for fixed types, 0.5 fallback (backend
  // get_total_multiplier falls back to 1.0 + n * 0.5 for unknown types).
  const soCoefficient =
    safetyOrderType === 'percentage_of_base'
      ? safetyOrderPercentage / 100.0
      : safetyOrderType === 'fixed' || safetyOrderType === 'fixed_btc'
        ? 1.0
        : 0.5

  // M5: the ladder total comes from the ONE multiplier implementation
  // (botUtils.getDCAMultiplier, the closed form of the loop this
  // replaces; parity pinned by tests). Note the unknown-type case now
  // follows getDCAMultiplier/backend (1 + n * 0.5, unscaled) where the
  // old loop scaled the 0.5 coefficient — the two disagreed there.
  const totalRatio = getDCAMultiplier({
    max_safety_orders: maxSafetyOrders,
    safety_order_volume_scale: safetyOrderVolumeScale,
    safety_order_type: safetyOrderType,
    safety_order_percentage: safetyOrderPercentage,
  })

  let baseOrderSize = budgetPerDeal / totalRatio
  let minimumEnforced = false

  if (baseOrderSize < exchangeMinimum) {
    baseOrderSize = exchangeMinimum
    minimumEnforced = true
  }

  const safetyOrders: { order: number; size: number; total: number }[] = []
  let runningTotal = baseOrderSize

  for (let i = 0; i < maxSafetyOrders; i++) {
    let soSize = baseOrderSize * soCoefficient * Math.pow(safetyOrderVolumeScale, i)

    if (soSize < exchangeMinimum) {
      soSize = exchangeMinimum
      minimumEnforced = true
    }

    runningTotal += soSize
    safetyOrders.push({
      order: i + 1,
      size: soSize,
      total: runningTotal
    })
  }

  const totalCapitalPerDeal = runningTotal
  const maxSimultaneousCapital = totalCapitalPerDeal * maxConcurrentDeals

  // Utilization measured against per-deal budget, not total bot budget.
  const budgetUtilization = (totalCapitalPerDeal / budgetPerDeal) * 100

  const isOverAllocated = minimumEnforced && budgetUtilization > 100

  return {
    totalBudget,
    budgetPerDeal,
    baseOrderSize,
    safetyOrders,
    totalCapitalPerDeal,
    maxSimultaneousCapital,
    budgetUtilization,
    isOverAllocated,
    minimumEnforced
  }
}

// A condition as stored in the DB / strategy_config: a partial Condition that
// may carry `indicator` instead of the frontend's `type`. Trusted on read.
type RawStoredCondition = Partial<Condition> & { indicator?: string }

// Stored conditions are either a grouped expression or a legacy flat array.
type RawStoredGroup = Partial<ConditionGroup> & { conditions?: RawStoredCondition[] }
type RawStoredExpression = { groups?: RawStoredGroup[]; groupLogic?: 'and' | 'or' }

// Normalize conditions from DB format (indicator) to frontend format (type).
// DB stores: { indicator: "ai_buy", ... }
// Frontend expects: { type: "ai_buy", ... }
export function normalizeCondition(c: RawStoredCondition): Condition {
  return {
    ...c,
    type: (c.type || c.indicator) as ConditionType,
    negate: c.negate || false,
  } as Condition
}

// Convert stored conditions (flat array or expression) to ConditionExpression.
export function toConditionExpression(stored: unknown, logic: 'and' | 'or' = 'and'): ConditionExpression {
  const expr = stored as RawStoredExpression | null
  if (expr && Array.isArray(expr.groups)) {
    return {
      groups: expr.groups.map((g): ConditionGroup => ({
        ...g,
        conditions: (g.conditions || []).map(normalizeCondition),
      } as ConditionGroup)),
      groupLogic: expr.groupLogic || 'and',
    }
  }

  if (Array.isArray(stored) && stored.length > 0) {
    return {
      groups: [{
        id: `grp_legacy_${Date.now()}`,
        conditions: (stored as RawStoredCondition[]).map(normalizeCondition),
        logic,
      }],
      groupLogic: 'and',
    }
  }

  return createEmptyExpression()
}

export function hasBullFlagEntry(expression: ConditionExpression): boolean {
  if (!expression?.groups) return false
  return expression.groups.some(group =>
    group.conditions?.some(c => c.type === 'bull_flag')
  )
}

// ---------------------------------------------------------------------------
// Toggle-gated per-safety-order conditions + grace-budget UI.
// Wire contract (engine keys ONLY — UI state such as so_custom_enabled must
// never be persisted; the backend lane owns the readers for these keys):
//   safety_order_overrides: SafetyOrderOverride[]  (customized orders only)
//   grace_budget_pct: number | null                 (null = unbounded = today)
//   grace_budget_pct_by_market: Record<string, number | null>
// ---------------------------------------------------------------------------

export const SO_OVERRIDES_KEY = 'safety_order_overrides'
export const GRACE_BUDGET_PCT_KEY = 'grace_budget_pct'
export const GRACE_BUDGET_BY_MARKET_KEY = 'grace_budget_pct_by_market'

export type SoOverrideMode = 'escalate' | 'custom'

export interface SafetyOrderOverride {
  order_number: number
  mode: SoOverrideMode
  conditions: ConditionExpression
}

// Canonical timeframe ladder (TIMEFRAME_MAP members). The escalate editor
// only offers these members — free-text timeframes are refused.
export const TIMEFRAME_ORDER: Timeframe[] = [
  'ONE_MINUTE',
  'THREE_MINUTE',
  'FIVE_MINUTE',
  'TEN_MINUTE',
  'FIFTEEN_MINUTE',
  'THIRTY_MINUTE',
  'ONE_HOUR',
  'TWO_HOUR',
  'FOUR_HOUR',
  'SIX_HOUR',
  'ONE_DAY',
]

export const TIMEFRAME_LABELS: Record<Timeframe, string> = {
  ONE_MINUTE: '1m',
  THREE_MINUTE: '3m',
  FIVE_MINUTE: '5m',
  TEN_MINUTE: '10m',
  FIFTEEN_MINUTE: '15m',
  THIRTY_MINUTE: '30m',
  ONE_HOUR: '1h',
  TWO_HOUR: '2h',
  FOUR_HOUR: '4h',
  SIX_HOUR: '6h',
  ONE_DAY: '1d',
}

export const TIMEFRAME_RANK: Record<Timeframe, number> = Object.fromEntries(
  TIMEFRAME_ORDER.map((tf, i) => [tf, i]),
) as Record<Timeframe, number>

export function stepTimeframe(tf: Timeframe, delta: 1 | -1): Timeframe {
  const i = TIMEFRAME_RANK[tf] ?? TIMEFRAME_RANK.FIFTEEN_MINUTE
  const next = Math.min(TIMEFRAME_ORDER.length - 1, Math.max(0, i + delta))
  return TIMEFRAME_ORDER[next]
}

export function deepCopyExpression(expr: ConditionExpression): ConditionExpression {
  return JSON.parse(JSON.stringify(expr)) as ConditionExpression
}

export function countConditions(expr: ConditionExpression): number {
  if (!expr?.groups) return 0
  return expr.groups.reduce((sum, g) => sum + (g.conditions?.length || 0), 0)
}

export function isExpressionEmpty(expr: ConditionExpression): boolean {
  return countConditions(expr) === 0
}

// Read validated overrides from a strategy config (never throws on junk).
export function getSoOverrides(config: {
  [key: string]: unknown
}): SafetyOrderOverride[] {
  const raw = config?.safety_order_overrides
  if (!Array.isArray(raw)) return []
  return raw.filter(
    (o): o is SafetyOrderOverride =>
      !!o &&
      typeof o === 'object' &&
      typeof (o as SafetyOrderOverride).order_number === 'number' &&
      ((o as SafetyOrderOverride).mode === 'escalate' ||
        (o as SafetyOrderOverride).mode === 'custom') &&
      !!((o as SafetyOrderOverride).conditions as ConditionExpression)?.groups,
  )
}

// First custom-mode order with no conditions (1-based), or null. Used by the
// Save gate: an empty custom order will never fill, so Save is hard-blocked.
export function findEmptyCustomSoOrder(config: {
  [key: string]: unknown
}): number | null {
  for (const o of getSoOverrides(config)) {
    if (o.mode === 'custom' && isExpressionEmpty(o.conditions)) {
      return o.order_number
    }
  }
  return null
}

// Strip every editor/UI-state key for the OFF transition. Engine keys that
// are NOT toggle-gated (grace_budget_pct, grace_budget_pct_by_market) stay.
export function stripSoEditorKeys<T extends Record<string, unknown>>(
  config: T,
): T {
  const {
    [SO_OVERRIDES_KEY]: _overrides,
    so_custom_enabled: _enabled,
    so_mode: _mode,
    so_draft: _draft,
    ...rest
  } = config as Record<string, unknown>
  return rest as T
}

// Grace cap validation: null/empty = unbounded (valid), otherwise must be a
// number > 0. Returns the parsed value, null for unbounded, undefined for
// invalid (caller must refuse inline and never commit).
export function parseGraceBudgetCap(
  raw: string,
): number | null | undefined {
  const trimmed = raw.trim()
  if (trimmed === '') return null
  const v = Number(trimmed)
  if (!Number.isFinite(v) || v <= 0) return undefined
  return v
}
