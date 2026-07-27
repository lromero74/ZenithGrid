/**
 * Tests for pages/bots/helpers.ts
 *
 * Tests bot indicator detection helpers.
 */

import { describe, test, expect } from 'vitest'
import {
  conditionUsesAI,
  botUsesAIIndicators,
  botUsesBullFlagIndicator,
  botUsesNonAIIndicators,
  buildRebalancerBotsRevision,
} from './helpers'
import type { Bot } from '../../types'

describe('conditionUsesAI', () => {
  test('returns true for ai_buy type', () => {
    expect(conditionUsesAI({ type: 'ai_buy' })).toBe(true)
  })

  test('returns true for ai_sell indicator', () => {
    expect(conditionUsesAI({ indicator: 'ai_sell' })).toBe(true)
  })

  test('returns false for rsi', () => {
    expect(conditionUsesAI({ type: 'rsi' })).toBe(false)
  })

  test('returns false for empty object', () => {
    expect(conditionUsesAI({})).toBe(false)
  })
})

describe('botUsesAIIndicators', () => {
  test('returns true for ai_autonomous strategy', () => {
    const bot = { strategy_type: 'ai_autonomous', strategy_config: {} } as unknown as Bot
    expect(botUsesAIIndicators(bot)).toBe(true)
  })

  test('returns true when base_order_conditions has ai_buy', () => {
    const bot = {
      strategy_type: 'indicator_based',
      strategy_config: {
        base_order_conditions: [{ type: 'ai_buy' }],
      },
    } as unknown as Bot
    expect(botUsesAIIndicators(bot)).toBe(true)
  })

  test('returns true for grouped conditions format', () => {
    const bot = {
      strategy_type: 'indicator_based',
      strategy_config: {
        base_order_conditions: {
          groups: [{ conditions: [{ type: 'ai_buy' }] }],
        },
      },
    } as unknown as Bot
    expect(botUsesAIIndicators(bot)).toBe(true)
  })

  test('returns false for non-AI bot', () => {
    const bot = {
      strategy_type: 'dca',
      strategy_config: {
        base_order_conditions: [{ type: 'rsi' }],
      },
    } as unknown as Bot
    expect(botUsesAIIndicators(bot)).toBe(false)
  })

  test('returns false when no config', () => {
    const bot = { strategy_type: 'dca', strategy_config: null } as unknown as Bot
    expect(botUsesAIIndicators(bot)).toBe(false)
  })
})

describe('botUsesBullFlagIndicator', () => {
  test('returns true for bull_flag strategy type', () => {
    const bot = { strategy_type: 'bull_flag', strategy_config: {} } as unknown as Bot
    expect(botUsesBullFlagIndicator(bot)).toBe(true)
  })

  test('returns true when conditions have bull_flag', () => {
    const bot = {
      strategy_type: 'indicator_based',
      strategy_config: {
        base_order_conditions: [{ type: 'bull_flag' }],
      },
    } as unknown as Bot
    expect(botUsesBullFlagIndicator(bot)).toBe(true)
  })

  test('returns false for non-bull-flag bot', () => {
    const bot = {
      strategy_type: 'dca',
      strategy_config: { base_order_conditions: [{ type: 'rsi' }] },
    } as unknown as Bot
    expect(botUsesBullFlagIndicator(bot)).toBe(false)
  })

  test('returns false when no config', () => {
    const bot = { strategy_type: 'dca', strategy_config: null } as unknown as Bot
    expect(botUsesBullFlagIndicator(bot)).toBe(false)
  })
})

describe('botUsesNonAIIndicators', () => {
  test('returns true for indicator_based with non-AI conditions', () => {
    const bot = {
      strategy_type: 'indicator_based',
      strategy_config: {
        base_order_conditions: [{ type: 'rsi' }],
      },
    } as unknown as Bot
    expect(botUsesNonAIIndicators(bot)).toBe(true)
  })

  test('returns false for AI-based indicator bot', () => {
    const bot = {
      strategy_type: 'indicator_based',
      strategy_config: {
        base_order_conditions: [{ type: 'ai_buy' }],
      },
    } as unknown as Bot
    expect(botUsesNonAIIndicators(bot)).toBe(false)
  })

  test('returns false for non-indicator strategy', () => {
    const bot = {
      strategy_type: 'dca',
      strategy_config: {
        base_order_conditions: [{ type: 'rsi' }],
      },
    } as unknown as Bot
    expect(botUsesNonAIIndicators(bot)).toBe(false)
  })

  test('handles grouped conditions format', () => {
    const bot = {
      strategy_type: 'indicator_based',
      strategy_config: {
        base_order_conditions: {
          groups: [{ conditions: [{ type: 'rsi' }] }],
        },
      },
    } as unknown as Bot
    expect(botUsesNonAIIndicators(bot)).toBe(true)
  })
})

describe('buildRebalancerBotsRevision', () => {
  const bot = {
    id: 39,
    name: 'Converted bot',
    quote_currency: 'USD',
    product_id: 'BTC-USD',
    product_ids: ['BTC-USD', 'ETH-USD'],
    is_active: true,
  } as unknown as Bot

  test('changes when the legacy primary pair changes while derived quote is stale', () => {
    const converted = { ...bot, product_id: 'BTC-USDC' }

    expect(buildRebalancerBotsRevision([converted])).not.toBe(
      buildRebalancerBotsRevision([bot])
    )
  })

  test('changes when the multi-pair primary changes while other quote fields are stale', () => {
    const converted = { ...bot, product_ids: ['BTC-USDC', 'ETH-USDC'] }

    expect(buildRebalancerBotsRevision([converted])).not.toBe(
      buildRebalancerBotsRevision([bot])
    )
  })

  test('is stable across bot ordering and unrelated field changes', () => {
    const second = { ...bot, id: 41, name: 'Second bot' }
    const unrelatedUpdate = { ...bot, name: 'Renamed', is_active: false }

    expect(buildRebalancerBotsRevision([second, unrelatedUpdate])).toBe(
      buildRebalancerBotsRevision([bot, second])
    )
  })
})
