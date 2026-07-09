/**
 * Sample Bots inventory tests.
 *
 * The user-facing "Sample Bots" section on /bots reads from this array. Each
 * entry flows through Bots.tsx::handleSampleCopy → setFormData, then into the
 * Create Bot modal form — from there the user clicks Save and the backend's
 * preset-merger fills in anything the sample left unset.
 *
 * Tests below focus on the speculative sample shipped with the
 * high-risk-doubling preset feature, since the sample is users' primary
 * entry point into that flow.
 */

import { describe, it, expect } from 'vitest'
import { SAMPLE_BOTS } from './sampleBots'

describe('SAMPLE_BOTS — AI Consistent Profit DCA (USD)', () => {
  const bot = SAMPLE_BOTS.find(b => b.id === 'ai-consistent-profit-dca-usd')

  it('exists as the recommended USD default sample', () => {
    expect(bot).toBeDefined()
    expect(bot?.market).toBe('USD')
    expect(bot?.strategy_type).toBe('indicator_based')
    expect(bot?.selectAllMarket).toBe('USD')
    expect(bot?.description).toMatch(/RECOMMENDED DEFAULT/i)
  })

  it('encodes institutional risk discipline', () => {
    const cfg = bot?.formData.strategy_config as Record<string, unknown>
    expect(cfg?.enable_soft_ceiling).toBe(true)
    expect(cfg?.stop_loss_enabled).toBe(true)
    expect(cfg?.stop_loss_percentage).toBe(-12)
    expect(cfg?.take_profit_mode).toBe('trailing')
    expect(cfg?.take_profit_percentage).toBe(2.5)
    expect(cfg?.max_safety_orders).toBe(5)
    expect(cfg?.safety_order_step_scale).toBe(1.5)
    expect(cfg?.safety_order_volume_scale).toBe(1.4)
    expect(cfg?.max_concurrent_deals).toBe(3)
    expect(cfg?.deal_cooldown_seconds).toBe(1800)
    expect(cfg?.allowed_categories).toEqual(['APPROVED'])
    expect(cfg?.ai_risk_preset).toBe('moderate')
    expect(cfg?.simulate_slippage).toBe(true)
  })

  it('requires HTF trend + pullback + dual AI buy on entry', () => {
    const cfg = bot?.formData.strategy_config as Record<string, unknown>
    const boc = cfg?.base_order_conditions as {
      groups: Array<{ conditions: Array<{ type: string, value: unknown, timeframe?: string, period?: number }> }>
    }
    const all = boc?.groups?.flatMap(g => g.conditions) ?? []
    expect(all.some(c => c.type === 'ema_cross' && c.period === 200 && c.timeframe === 'FOUR_HOUR')).toBe(true)
    expect(all.some(c => c.type === 'rsi' && c.timeframe === 'FIFTEEN_MINUTE')).toBe(true)
    expect(all.some(c => c.type === 'macd')).toBe(true)
    const aiBuys = all.filter(c => c.type === 'ai_buy')
    expect(aiBuys.length).toBeGreaterThanOrEqual(2)
    expect(aiBuys.every(c => typeof c.value === 'number')).toBe(true)
  })

  it('gates DCA on soft RSI and HTF trend (no blind averaging)', () => {
    const cfg = bot?.formData.strategy_config as Record<string, unknown>
    const soc = cfg?.safety_order_conditions as {
      groups: Array<{ conditions: Array<{ type: string }> }>
    }
    const all = soc?.groups?.flatMap(g => g.conditions) ?? []
    expect(all.some(c => c.type === 'rsi')).toBe(true)
    expect(all.some(c => c.type === 'ema_cross')).toBe(true)
  })
})

describe('SAMPLE_BOTS — speculative catalyst hunter', () => {
  const spec = SAMPLE_BOTS.find(b => b.id === 'speculative-catalyst-usd')

  it('exists', () => {
    expect(spec).toBeDefined()
  })

  it('is wired for the indicator_based strategy on the USD market', () => {
    expect(spec?.market).toBe('USD')
    expect(spec?.strategy_type).toBe('indicator_based')
    // Speculative hunts live across all USD pairs — the copy flow resolves
    // product_ids at copy time via selectAllMarket.
    expect(spec?.selectAllMarket).toBe('USD')
  })

  it('carries ai_risk_preset=speculative so backend preset-merger fills defaults on save', () => {
    const cfg = spec?.formData.strategy_config as Record<string, unknown>
    expect(cfg?.ai_risk_preset).toBe('speculative')
  })

  it('tags the bot into the shared account bucket at preview time', () => {
    // is_speculative must be the string "true" — PG-vs-SQLite JSON bool extraction
    // difference. See speculative_bucket_service._speculative_bot_filter docstring.
    const cfg = spec?.formData.strategy_config as Record<string, unknown>
    expect(cfg?.is_speculative).toBe('true')
  })

  it('includes at least one AI buy condition so catalyst-mode AI runs', () => {
    const cfg = spec?.formData.strategy_config as Record<string, unknown>
    const boc = cfg?.base_order_conditions as { groups: Array<{ conditions: Array<{ type: string, value: unknown }> }> }
    const allConditions = boc?.groups?.flatMap(g => g.conditions) ?? []
    // Must use ai_buy + numeric value 1 — the condition builder renders the
    // condition value into a <input type="number"> element, so a string like
    // "buy" triggers a "cannot be parsed" DOM warning and the sample won't
    // copy cleanly. See ai-autonomous-btc for the canonical shape.
    const aiBuy = allConditions.find(c => c.type === 'ai_buy')
    expect(aiBuy).toBeDefined()
    expect(typeof aiBuy?.value).toBe('number')
  })

  it('shows the speculative bracket discipline at preview time', () => {
    const cfg = spec?.formData.strategy_config as Record<string, unknown>
    expect(cfg?.stop_loss_enabled).toBe(true)
    expect(cfg?.stop_loss_percentage).toBe(-12)
    expect(cfg?.take_profit_percentage).toBe(25)
    expect(cfg?.trailing_take_profit).toBe(true)
    expect(cfg?.max_safety_orders).toBe(0)
    expect(cfg?.speculative_max_hold_hours).toBe(24)
  })

  it('does NOT get picked up as just another sample — the HIGH RISK tag in description must be preserved', () => {
    // The description is the user's only warning before they click Copy.
    expect(spec?.description).toMatch(/HIGH RISK/)
    expect(spec?.description).toMatch(/under 20%/)
  })
})
