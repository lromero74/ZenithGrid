import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import type { Bot } from '../../../types'
import type { Account } from '../../../contexts/AccountContext'
import { BotListItem } from './BotListItem'

vi.mock('../../../contexts/NotificationContext', () => ({
  useNotifications: () => ({ addToast: vi.fn() }),
}))
vi.mock('../../../contexts/ConfirmContext', () => ({
  useConfirm: () => vi.fn(),
}))

const accounts = [{ id: 1, name: 'Paper', is_active: true, is_paper_trading: true } as Account]

const mutation = () => ({ mutate: vi.fn(), isPending: false }) as never

function renderItem(bot: Bot) {
  return render(
    <table>
      <tbody>
        <BotListItem
          bot={bot}
          strategies={[]}
          handleOpenEdit={() => {}}
          handleDelete={() => {}}
          startBot={mutation()}
          stopBot={mutation()}
          cloneBot={mutation()}
          copyToAccount={mutation()}
          accounts={accounts}
          forceRunBot={mutation()}
          cancelAllPositions={mutation()}
          sellAllPositions={mutation()}
          openMenuId={null}
          setOpenMenuId={() => {}}
          setAiLogsBotId={() => {}}
          setIndicatorLogsBotId={() => {}}
          setScannerLogsBotId={() => {}}
          canWrite
          onLinkBot={() => {}}
          onSyncBot={() => {}}
          onUnlinkBot={() => {}}
        />
      </tbody>
    </table>,
  )
}

function makeBot(overrides: Partial<Bot>): Bot {
  return {
    id: 146,
    name: 'RSI RUNNING (USDC) (Paper)',
    account_id: 1,
    is_active: true,
    strategy_type: 'indicator_based',
    strategy_config: { max_concurrent_deals: 30 },
    product_id: 'BTC-USDC',
    product_ids: ['BTC-USDC'],
    budget_percentage: 51.62,
    open_positions_count: 37,
    ...overrides,
  } as Bot
}

describe('BotListItem deal-exchange Active trades line', () => {
  it('borrower keeps the configured denominator and explains the borrowed slots', () => {
    renderItem(makeBot({ deal_exchange_net_slots: 12, effective_max_deals: 42 }))
    expect(screen.getByText('+12 borrowed · 42 allowed')).toBeInTheDocument()
    expect(screen.getByText('+12 borrowed · 42 allowed').getAttribute('title')).toContain(
      'borrowed 12 slots — allowance 42 (30 configured + 12)',
    )
    expect(screen.getByText('+12 borrowed · 42 allowed').getAttribute('title')).toContain(
      '5 slots of headroom left',
    )
  })

  it('lender shows the reduced allowance', () => {
    renderItem(
      makeBot({
        id: 147,
        name: 'RSI OVERSOLD (USDC) (Paper)',
        open_positions_count: 2,
        deal_exchange_net_slots: -18,
        effective_max_deals: 12,
      }),
    )
    expect(screen.getByText('−18 lent · 12 allowed')).toBeInTheDocument()
    expect(screen.getByText('−18 lent · 12 allowed').getAttribute('title')).toContain(
      '30 configured − 18',
    )
  })

  it('neutral participant and non-participant show no deal-exchange line', () => {
    const { unmount } = renderItem(
      makeBot({ deal_exchange_net_slots: 0, effective_max_deals: 30, open_positions_count: 23 }),
    )
    expect(screen.queryByText(/borrowed ·|lent ·/)).not.toBeInTheDocument()
    unmount()
    renderItem(makeBot({ deal_exchange_net_slots: null, effective_max_deals: null }))
    expect(screen.queryByText(/borrowed ·|lent ·/)).not.toBeInTheDocument()
  })
})
