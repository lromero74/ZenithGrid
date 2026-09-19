import { Bot } from '../../types'
import type { BotFormData } from '../../components/bots'

// A single entry/DCA/exit condition. The backend stores these as open dicts;
// only the indicator identity is needed here.
type ConditionLike = { type?: string; indicator?: string }

// Grouped-condition container: { groups: [{ conditions: [...] }] }
type ConditionGroups = { groups?: Array<{ conditions?: ConditionLike[] }> }

function conditionUsesAI(cond: ConditionLike): boolean {
  const indicatorType = cond.type || cond.indicator
  return indicatorType === 'ai_buy' || indicatorType === 'ai_sell'
}

// Helper function to check if a bot uses AI indicators in its conditions
function botUsesAIIndicators(bot: Bot): boolean {
  // Check legacy ai_autonomous strategy type
  if (bot.strategy_type === 'ai_autonomous') return true

  // Check for AI indicators in strategy_config conditions
  const config = bot.strategy_config
  if (!config) return false

  // Check all condition arrays/objects for ai_buy or ai_sell
  const conditionSources = [
    config.base_order_conditions,
    config.safety_order_conditions,
    config.take_profit_conditions,
  ]

  for (const conditions of conditionSources) {
    // Handle flat array format: [{indicator: "ai_buy"...}]
    if (Array.isArray(conditions)) {
      for (const cond of conditions) {
        if (conditionUsesAI(cond)) return true
      }
    }
    // Handle grouped format: {groups: [{conditions: [...]}]}
    else if (conditions && typeof conditions === 'object' && 'groups' in conditions) {
      for (const group of (conditions as ConditionGroups).groups ?? []) {
        if (Array.isArray(group.conditions)) {
          for (const cond of group.conditions) {
            if (conditionUsesAI(cond)) return true
          }
        }
      }
    }
  }
  return false
}

// Helper function to check if a bot uses Bull Flag indicator in its conditions
function botUsesBullFlagIndicator(bot: Bot): boolean {
  // Check legacy bull_flag strategy type
  if (bot.strategy_type === 'bull_flag') return true

  // Check for bull_flag indicator in strategy_config conditions
  const config = bot.strategy_config
  if (!config) return false

  const conditionArrays = [
    config.base_order_conditions,
    config.safety_order_conditions,
    config.take_profit_conditions,
  ]

  for (const conditions of conditionArrays) {
    if (Array.isArray(conditions)) {
      for (const cond of conditions) {
        if (cond.type === 'bull_flag' || cond.indicator === 'bull_flag') {
          return true
        }
      }
    }
  }
  return false
}

// Helper function to check if a bot uses non-AI indicator conditions
// Shows the chart icon for bots that have conditions but NOT AI indicators
function botUsesNonAIIndicators(bot: Bot): boolean {
  // Skip if it uses AI indicators (they have their own Brain icon)
  if (botUsesAIIndicators(bot)) return false

  // Check if it's indicator_based strategy type
  if (bot.strategy_type !== 'indicator_based') return false

  // Check if it has any conditions configured
  const config = bot.strategy_config
  if (!config) return false

  const conditionSources = [
    config.base_order_conditions,
    config.safety_order_conditions,
    config.take_profit_conditions,
  ]

  for (const conditions of conditionSources) {
    // Handle flat array format
    if (Array.isArray(conditions) && conditions.length > 0) {
      return true
    }
    // Handle grouped format: {groups: [{conditions: [...]}]}
    else if (conditions && typeof conditions === 'object' && 'groups' in conditions) {
      for (const group of (conditions as ConditionGroups).groups ?? []) {
        if (Array.isArray(group.conditions) && group.conditions.length > 0) {
          return true
        }
      }
    }
  }
  return false
}

function buildRebalancerBotsRevision(bots: Bot[]): string {
  return bots.map((bot) => (
    `${bot.id}:${bot.quote_currency ?? ''}:${bot.product_id ?? ''}:${bot.product_ids?.[0] ?? ''}`
  )).sort().join('|')
}

// Maps a live bot to the BotFormData shape the create/edit form expects.
// Single source of truth for "open this bot in the form" — used by the Edit
// action, the Dashboard-navigation deep link, Clone, and the Quick-Start
// repo's "Use this config" action, so all four stay in sync.
function botToFormData(bot: Bot): BotFormData {
  const productIds = bot.product_ids || (bot.product_id ? [bot.product_id] : [])
  return {
    name: bot.name,
    description: bot.description || '',
    market_type: bot.market_type || 'spot',
    reserved_btc_balance: bot.reserved_btc_balance || 0,
    reserved_usd_balance: bot.reserved_usd_balance || 0,
    budget_percentage: bot.budget_percentage || 0,
    check_interval_seconds: bot.check_interval_seconds || 300,
    strategy_type: bot.strategy_type,
    product_id: bot.product_id,
    product_ids: productIds,
    split_budget_across_pairs: bot.split_budget_across_pairs || false,
    strategy_config: bot.strategy_config,
    exchange_type: bot.exchange_type || 'cex',
  }
}

// Maps a live bot to the payload shape the backend's POST /templates
// endpoint expects (TemplateCreate), for the Quick-Start repo's
// "Save as template" action.
function botToTemplatePayload(bot: Bot) {
  const productIds = bot.product_ids || (bot.product_id ? [bot.product_id] : [])
  return {
    name: bot.name,
    description: bot.description || undefined,
    strategy_type: bot.strategy_type,
    strategy_config: bot.strategy_config,
    product_ids: productIds,
    split_budget_across_pairs: bot.split_budget_across_pairs || false,
  }
}

// Counts entry/DCA/exit conditions in either the flat-array or grouped
// ({ groups: [{ conditions: [...] }] }) shape the backend accepts.
function countConditions(conditions: unknown): number {
  if (Array.isArray(conditions)) return conditions.length
  if (conditions && typeof conditions === 'object' && 'groups' in conditions) {
    return (conditions as ConditionGroups).groups?.reduce(
      (sum, group) => sum + (group.conditions?.length ?? 0), 0
    ) ?? 0
  }
  return 0
}

export {
  conditionUsesAI,
  botUsesAIIndicators,
  botUsesBullFlagIndicator,
  botUsesNonAIIndicators,
  buildRebalancerBotsRevision,
  botToFormData,
  botToTemplatePayload,
  countConditions,
}
