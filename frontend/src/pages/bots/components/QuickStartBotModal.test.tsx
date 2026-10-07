/**
 * Tests for QuickStartBotModal — the Quick-Start Bot Repo.
 *
 * Covers: My Bots section visibility, View/Copy/Save-as-template actions for
 * a live bot, and Copy for a curated sample bot. Sample bot data itself is
 * covered by sampleBots.test.ts.
 */

import { describe, test, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { QuickStartBotModal } from './QuickStartBotModal'
import type { Bot } from '../../../types'
import type { BotTemplate } from '../../../services/api'

const baseBot: Bot = {
  id: 42,
  name: 'My Live Bot',
  description: 'A bot I built',
  strategy_type: 'indicator_based',
  strategy_config: { max_safety_orders: 3, take_profit_percentage: 2 },
  product_id: 'BTC-USD',
  product_ids: ['BTC-USD', 'ETH-USD'],
  split_budget_across_pairs: false,
  reserved_btc_balance: 0,
  reserved_usd_balance: 0,
  budget_percentage: 10,
  is_active: false,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
  last_signal_check: null,
  exchange_type: 'cex',
} as unknown as Bot

function renderModal(overrides: Partial<React.ComponentProps<typeof QuickStartBotModal>> = {}) {
  const props = {
    isOpen: true,
    onClose: vi.fn(),
    bots: [baseBot],
    templates: [] as BotTemplate[],
    TRADING_PAIRS: [],
    onCopy: vi.fn(),
    onSaveAsTemplate: vi.fn(),
    savingTemplateBotId: null,
    canWrite: true,
    ...overrides,
  }
  render(<QuickStartBotModal {...props} />)
  return props
}

describe('QuickStartBotModal', () => {
  test('renders nothing when isOpen is false', () => {
    const { container } = render(
      <QuickStartBotModal
        isOpen={false}
        onClose={vi.fn()}
        bots={[]}
        templates={[]}
        TRADING_PAIRS={[]}
        onCopy={vi.fn()}
        onSaveAsTemplate={vi.fn()}
      />
    )
    expect(container).toBeEmptyDOMElement()
  })

  test('shows My Bots section with the live bot when bots are present', () => {
    renderModal()
    expect(screen.getByText('My Bots')).toBeInTheDocument()
    expect(screen.getByText('My Live Bot')).toBeInTheDocument()
  })

  test('hides My Bots section when there are no bots on the account', () => {
    renderModal({ bots: [] })
    expect(screen.queryByText('My Bots')).not.toBeInTheDocument()
  })

  test('always shows the curated BTC and USD market sections', () => {
    renderModal({ bots: [] })
    expect(screen.getByText('BTC Market')).toBeInTheDocument()
    expect(screen.getByText('USD Market')).toBeInTheDocument()
  })

  test('View shows a compact read-only summary and Back returns to the grid', () => {
    renderModal()
    const viewButtons = screen.getAllByText('View')
    fireEvent.click(viewButtons[0])

    // Compact summary renders key stats, not the full create-bot form.
    expect(screen.getByText('My Live Bot')).toBeInTheDocument()
    expect(screen.getByText(/Max Safety Orders/)).toBeInTheDocument()
    expect(screen.queryByText('My Bots')).not.toBeInTheDocument()

    fireEvent.click(screen.getByText('Back'))
    expect(screen.getByText('My Bots')).toBeInTheDocument()
  })

  test('Copy on a live bot calls onCopy with a "(Copy)" name and the bot config', () => {
    const props = renderModal()
    const copyButtons = screen.getAllByText('Copy')
    fireEvent.click(copyButtons[0])

    expect(props.onCopy).toHaveBeenCalledTimes(1)
    const fd = props.onCopy.mock.calls[0][0]
    expect(fd.name).toBe('My Live Bot (Copy)')
    expect(fd.strategy_config.max_safety_orders).toBe(3)
    expect(fd.product_ids).toEqual(['BTC-USD', 'ETH-USD'])
  })

  test('Save as template calls onSaveAsTemplate with the raw bot', () => {
    const props = renderModal()
    const saveButton = screen.getByTitle("Save this bot's config as a reusable template")
    fireEvent.click(saveButton)
    expect(props.onSaveAsTemplate).toHaveBeenCalledWith(baseBot)
  })

  test('disables Save-as-template once a template with the bot name already exists', () => {
    renderModal({ templates: [{ name: 'My Live Bot' } as BotTemplate] })
    const saveButton = screen.getByTitle('Already saved as a template')
    expect(saveButton).toBeDisabled()
  })

  test('hides Copy and Save-as-template actions when canWrite is false', () => {
    renderModal({ canWrite: false })
    expect(screen.queryByText('Copy')).not.toBeInTheDocument()
    expect(screen.queryByTitle("Save this bot's config as a reusable template")).not.toBeInTheDocument()
  })

  test('close button calls onClose', () => {
    const props = renderModal()
    fireEvent.click(screen.getByLabelText('Close Quick-Start Bot Repo'))
    expect(props.onClose).toHaveBeenCalledTimes(1)
  })
})

describe('QuickStartBotModal template permission gating', () => {
  test('hides Save-as-template without templates:write even when bots:write', () => {
    renderModal({ canWrite: true, canSaveTemplate: false })
    expect(screen.getAllByText('Copy').length).toBeGreaterThan(0)
    expect(screen.queryByTitle("Save this bot's config as a reusable template")).not.toBeInTheDocument()
  })

  test('shows Save-as-template with templates:write', () => {
    renderModal({ canWrite: true, canSaveTemplate: true })
    expect(screen.getByTitle("Save this bot's config as a reusable template")).toBeInTheDocument()
  })
})
