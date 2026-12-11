import { describe, it, expect, vi } from 'vitest'
import { act, render, screen, fireEvent } from '@testing-library/react'
import '@testing-library/jest-dom'
import type { Bot } from '../../../types'
import type { Account } from '../../../contexts/AccountContext'
import type { BotSyncPreview } from '../../../services/api/bots'
import { BotLinkBadge, SyncBotsModal } from './BotLinkModals'

const paperAcc = {
  id: 1,
  name: 'Paper',
  is_active: true,
  is_paper_trading: true,
} as Account
const liveAcc = {
  id: 2,
  name: 'Coinbase Live',
  is_active: true,
  is_paper_trading: false,
} as Account
const accounts = [paperAcc, liveAcc]

const baseBot = {
  id: 10,
  name: 'Grid Bot',
  account_id: 1,
  link_group_id: 'grp-1',
  linked_account_ids: [1, 2],
  in_sync: false,
} as Bot

const paperSibling = { id: 11, name: 'Twin Paper', account_id: 1 } as Bot

const driftedPreview: BotSyncPreview = {
  '11': {
    in_sync: false,
    field_diffs: [{ field: 'budget_percentage', source: 10, target: 5 }],
    added_pairs: ['ETH-USD'],
    removed_pairs: ['BTC-USD'],
    sibling_account_id: 2,
    sibling_account_name: 'Coinbase Live',
  },
}

describe('BotLinkBadge drift preview', () => {
  it('fetches the bot preview on first hover and renders field/pair lines', async () => {
    let resolvePreview!: (preview: BotSyncPreview) => void
    const fetchPreview = vi.fn(
      () =>
        new Promise<BotSyncPreview>((resolve) => {
          resolvePreview = resolve
        }),
    )
    const bot = { ...baseBot, id: 201 }
    render(<BotLinkBadge bot={bot} fetchPreview={fetchPreview} accounts={accounts} />)
    const badge = screen.getByTestId('bot-link-badge')
    fireEvent.mouseEnter(badge)
    expect(fetchPreview).toHaveBeenCalledTimes(1)
    expect(fetchPreview).toHaveBeenCalledWith(201, 'all')
    expect(badge).toHaveAttribute('title', 'Loading…')
    resolvePreview(driftedPreview)
    const updated = await screen.findByTitle(/budget_percentage/)
    expect(updated).toHaveAttribute(
      'title',
      expect.stringContaining('budget_percentage — Paper: 10, Coinbase Live: 5'),
    )
    expect(updated).toHaveAttribute(
      'title',
      expect.stringContaining('+ ETH-USD (added)'),
    )
    expect(updated).toHaveAttribute(
      'title',
      expect.stringContaining('- BTC-USD (removed)'),
    )
  })

  it('fetches once: a second hover reuses the cached delta', async () => {
    const fetchPreview = vi.fn().mockResolvedValue(driftedPreview)
    const bot = { ...baseBot, id: 202 }
    render(<BotLinkBadge bot={bot} fetchPreview={fetchPreview} accounts={accounts} />)
    const badge = screen.getByTestId('bot-link-badge')
    fireEvent.mouseEnter(badge)
    await screen.findByTitle(/budget_percentage/)
    fireEvent.mouseEnter(badge)
    expect(fetchPreview).toHaveBeenCalledTimes(1)
  })

  it('does not fetch when the bot is in sync', () => {
    const fetchPreview = vi.fn()
    render(
      <BotLinkBadge
        bot={{ ...baseBot, id: 203, in_sync: true }}
        fetchPreview={fetchPreview}
        accounts={accounts}
      />,
    )
    const badge = screen.getByTestId('bot-link-badge')
    fireEvent.mouseEnter(badge)
    expect(fetchPreview).not.toHaveBeenCalled()
    expect(badge).toHaveAttribute('title', 'In sync with Paper, Coinbase Live')
  })
})

/** Flush the modal's in-flight preview promise so its setState lands in act. */
const settlePreview = () => act(async () => {})

describe('SyncBotsModal scope', () => {
  it('offers All / Definition only and no items-only option', async () => {
    const fetchPreview = vi.fn().mockResolvedValue({})
    render(
      <SyncBotsModal
        isOpen
        bot={baseBot}
        siblings={[paperSibling]}
        accounts={accounts}
        onClose={() => {}}
        onSubmit={() => {}}
        fetchPreview={fetchPreview}
      />,
    )
    await settlePreview()
    expect(screen.getByLabelText(/^all$/i)).toBeInTheDocument()
    expect(screen.getByLabelText(/definition only/i)).toBeInTheDocument()
    expect(screen.queryByLabelText(/items only/i)).not.toBeInTheDocument()
  })

  it('previews in the chosen scope and submits it with the sync payload', async () => {
    const onSubmit = vi.fn()
    const fetchPreview = vi.fn().mockResolvedValue({})
    render(
      <SyncBotsModal
        isOpen
        bot={baseBot}
        siblings={[paperSibling]}
        accounts={accounts}
        onClose={() => {}}
        onSubmit={onSubmit}
        fetchPreview={fetchPreview}
      />,
    )
    await settlePreview()
    expect(fetchPreview).toHaveBeenCalledWith(10, 'all')
    fireEvent.click(screen.getByLabelText(/definition only/i))
    await settlePreview()
    expect(fetchPreview).toHaveBeenCalledWith(10, 'definition')
    fireEvent.click(screen.getByRole('button', { name: /push config/i }))
    expect(onSubmit).toHaveBeenCalledWith([11], false, 'definition')
  })

  it('renders the preview delta for the selected sibling', async () => {
    const fetchPreview = vi.fn().mockResolvedValue(driftedPreview)
    render(
      <SyncBotsModal
        isOpen
        bot={baseBot}
        siblings={[paperSibling]}
        accounts={accounts}
        onClose={() => {}}
        onSubmit={() => {}}
        fetchPreview={fetchPreview}
      />,
    )
    expect(
      await screen.findByText(/budget_percentage — Paper: 10, Coinbase Live: 5/),
    ).toBeInTheDocument()
  })
})
