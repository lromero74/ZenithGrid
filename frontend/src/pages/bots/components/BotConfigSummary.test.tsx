import { describe, test, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { BotConfigSummary } from './BotConfigSummary'
import { getDefaultFormData } from '../../../components/bots'
import type { BotFormData } from '../../../components/bots'

function makeFormData(overrides: Partial<BotFormData> = {}): BotFormData {
  return {
    ...getDefaultFormData(),
    name: 'Test Bot',
    description: 'Test description',
    strategy_type: 'indicator_based',
    product_ids: ['BTC-USD', 'ETH-USD'],
    budget_percentage: 12,
    check_interval_seconds: 300,
    strategy_config: {
      base_order_type: 'percentage',
      base_order_percentage: 5,
      max_safety_orders: 3,
      grace_safety_orders: 1,
      price_deviation: 2,
      safety_order_step_scale: 1.5,
      safety_order_volume_scale: 1.4,
      take_profit_percentage: 2.5,
      take_profit_mode: 'trailing',
      trailing_deviation: 0.9,
      stop_loss_enabled: true,
      stop_loss_percentage: -12,
      max_concurrent_deals: 3,
      base_order_conditions: [{ type: 'rsi' }],
      safety_order_conditions: { groups: [{ conditions: [{ type: 'rsi' }] }] },
      take_profit_conditions: [],
    },
    ...overrides,
  }
}

describe('BotConfigSummary', () => {
  test('renders name, description, and pairs label', () => {
    render(<BotConfigSummary formData={makeFormData()} pairsLabel="2 pairs" />)
    expect(screen.getByText('Test Bot')).toBeInTheDocument()
    expect(screen.getByText('Test description')).toBeInTheDocument()
    expect(screen.getByText(/2 pairs/)).toBeInTheDocument()
  })

  test('shows grace safety orders inline with the max count', () => {
    render(<BotConfigSummary formData={makeFormData()} pairsLabel="2 pairs" />)
    expect(screen.getByText('3 (+1 grace)')).toBeInTheDocument()
  })

  test('shows Disabled for stop loss when stop_loss_enabled is false', () => {
    const fd = makeFormData({
      strategy_config: { ...makeFormData().strategy_config, stop_loss_enabled: false },
    })
    render(<BotConfigSummary formData={fd} pairsLabel="2 pairs" />)
    expect(screen.getByText('Disabled')).toBeInTheDocument()
  })

  test('counts entry/DCA/exit conditions across flat and grouped shapes', () => {
    render(<BotConfigSummary formData={makeFormData()} pairsLabel="2 pairs" />)
    // base_order_conditions: 1 (flat), safety_order_conditions: 1 (grouped), take_profit_conditions: 0
    const entry = screen.getByText('Entry Conditions').parentElement
    const dca = screen.getByText('DCA Conditions').parentElement
    const exit = screen.getByText('Exit Conditions').parentElement
    expect(entry).toHaveTextContent('1')
    expect(dca).toHaveTextContent('1')
    expect(exit).toHaveTextContent('0')
  })

  test('lists each pair as a chip', () => {
    render(<BotConfigSummary formData={makeFormData()} pairsLabel="2 pairs" />)
    expect(screen.getByText('BTC-USD')).toBeInTheDocument()
    expect(screen.getByText('ETH-USD')).toBeInTheDocument()
  })

  test('renders without a description when none is set', () => {
    const fd = makeFormData({ description: '' })
    render(<BotConfigSummary formData={fd} pairsLabel="2 pairs" />)
    expect(screen.queryByText('Test description')).not.toBeInTheDocument()
  })
})
