import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, test, vi } from 'vitest'

import { BotBudgetRebalancer } from './BotBudgetRebalancer'
import {
  getRebalancerLedger,
  getRebalancerState,
  saveRebalancerGroup,
} from '../../services/botRebalancerApi'
import { deriveRelationships } from './dealExchange'

const { mockAddToast, mockConfirm } = vi.hoisted(() => ({
  mockAddToast: vi.fn(),
  mockConfirm: vi.fn(),
}))

vi.mock('../../services/botRebalancerApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/botRebalancerApi')>()
  return {
    ...actual,
    getRebalancerState: vi.fn(),
    saveRebalancerGroup: vi.fn(),
    getRebalancerLedger: vi.fn(),
  }
})

vi.mock('../../contexts/ConfirmContext', () => ({
  useConfirm: () => mockConfirm,
}))

vi.mock('../../contexts/NotificationContext', () => ({
  useNotifications: () => ({ addToast: mockAddToast }),
}))

const permState = vi.hoisted(() => ({ canWrite: true }))

vi.mock('../../hooks/usePermission', () => ({
  usePermission: () => permState.canWrite,
}))

const mockGetRebalancerState = vi.mocked(getRebalancerState)
const mockSaveRebalancerGroup = vi.mocked(saveRebalancerGroup)
const mockGetRebalancerLedger = vi.mocked(getRebalancerLedger)

// Worked fixture (conserves exactly): Alpha borrows 2 slots from NightOwl.
// Alpha: 10% configured + 6.4 pts gained = 16.4% effective, max 10 -> 12.
// NightOwl: 20% configured - 6.4 pts surrendered = 13.6%, max 5 -> 3.
function flaggedGroup() {
  return [{
    base_currency: 'USDC',
    max_total_pct: 100,
    overweight_tolerance_pct: 5,
    enabled: true,
    adaptive_enabled: false,
    deal_exchange_enabled: true,
    bots: [
      {
        id: 11,
        name: 'Alpha',
        is_active: true,
        budget_percentage: 10,
        bot_rebalancer_enabled: true,
        bot_rebalancer_target_pct: 10,
        rebalancer_bot_overweight: false,
        quote_currency: 'USDC',
        open_positions_count: 11,
        configured_max_deals: 10,
        effective_max_deals: 12,
        deal_exchange_net_slots: 2,
        deal_exchange_points_gained: 6.4,
        deal_exchange_points_surrendered: 0,
        deal_exchange_dust_balance: 0,
        deal_exchange_effective_pct: 16.4,
      },
      {
        id: 12,
        name: 'NightOwl',
        is_active: false,
        budget_percentage: 20,
        bot_rebalancer_enabled: true,
        bot_rebalancer_target_pct: 20,
        rebalancer_bot_overweight: false,
        quote_currency: 'USDC',
        open_positions_count: 3,
        configured_max_deals: 5,
        effective_max_deals: 3,
        deal_exchange_net_slots: -2,
        deal_exchange_points_gained: 0,
        deal_exchange_points_surrendered: 6.4,
        deal_exchange_dust_balance: 0,
        deal_exchange_effective_pct: 13.6,
      },
    ],
  }]
}

function nullGroup() {
  const g = flaggedGroup()
  return [{
    ...g[0],
    bots: g[0].bots.map((b) => ({
      ...b,
      effective_max_deals: null,
      deal_exchange_net_slots: null,
      deal_exchange_points_gained: null,
      deal_exchange_points_surrendered: null,
      deal_exchange_dust_balance: null,
      deal_exchange_effective_pct: null,
    })),
  }]
}

// Newest first: give-back of event 1, then two borrows. Net open:
// NightOwl -> Alpha = 2 + 1 - 1 = 2 slots.
const LEDGER_EVENTS = [
  {
    id: 3, group_id: 7, base_currency: 'USDC', kind: 'giveback_reversal',
    cycle_key: 'cycle-3', borrower_bot_id: 11, borrower_points: 3.2,
    dust_after: 0, reverses_event_id: 1, created_at: '2026-12-20T03:00:00',
    legs: [{ lender_bot_id: 12, slots: 1, points: 3.2, dust_spent: 0, dust_created: 0 }],
  },
  {
    id: 2, group_id: 7, base_currency: 'USDC', kind: 'borrow',
    cycle_key: 'cycle-2', borrower_bot_id: 11, borrower_points: 6.4,
    dust_after: 0, reverses_event_id: null, created_at: '2026-12-20T02:00:00',
    legs: [{ lender_bot_id: 12, slots: 2, points: 6.4, dust_spent: 0, dust_created: 0 }],
  },
  {
    id: 1, group_id: 7, base_currency: 'USDC', kind: 'borrow',
    cycle_key: 'cycle-1', borrower_bot_id: 11, borrower_points: 3.2,
    dust_after: 0, reverses_event_id: null, created_at: '2026-12-20T01:00:00',
    legs: [{ lender_bot_id: 12, slots: 1, points: 3.2, dust_spent: 0, dust_created: 0 }],
  },
]

function ledgerPage(_accountId: number, limit: number, offset: number) {
  return Promise.resolve({
    events: LEDGER_EVENTS.slice(offset, offset + limit),
    total: LEDGER_EVENTS.length,
    limit,
    offset,
  })
}

// Flush the panel/relationship ledger fetches inside act so no state
// update lands outside a test's act scope (zero-warning gate).
async function flushAsync() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0))
  })
}

async function expandGroup(currency = 'USDC') {
  fireEvent.click(await screen.findByText(`${currency} Bots`))
  // Expanding a flagged group starts the audit-panel and relationship
  // ledger fetches; drain them inside act before asserting.
  await flushAsync()
}

describe('BotBudgetRebalancer deal exchange (step 1e)', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    permState.canWrite = true
    mockGetRebalancerLedger.mockImplementation(ledgerPage)
  })

  test('flagged group renders slot-first rows with the effective % derivation', async () => {
    mockGetRebalancerState.mockResolvedValue(flaggedGroup())
    render(<BotBudgetRebalancer accountId={1} />)
    await expandGroup()

    // Configured values shown read-only in the exchange context.
    expect(await screen.findByText('Configured 10.0% · max 10 deals')).toBeInTheDocument()
    expect(screen.getByText('Configured 20.0% · max 5 deals')).toBeInTheDocument()

    // Open / allowed deals (effective allowance), slot chips.
    expect(screen.getByText('11 open / 12 allowed')).toBeInTheDocument()
    expect(screen.getByText('3 open / 3 allowed')).toBeInTheDocument()
    expect(screen.getByText('+2 deals borrowed')).toBeInTheDocument()
    expect(screen.getByText('−2 deals lent')).toBeInTheDocument()

    // Effective % leads the row headline and is shown WITH its derivation.
    expect(screen.getByText('16.4%')).toBeInTheDocument()
    expect(screen.getByText(
      'Effective 16.4% = 10 configured + 6.4 pts gained − 0 pts surrendered · Dust: 0 pts'
    )).toBeInTheDocument()
    expect(screen.getByText(
      'Effective 13.6% = 20 configured + 0 pts gained − 6.4 pts surrendered · Dust: 0 pts'
    )).toBeInTheDocument()

    // The flag is a real switch (step 1f), checked for a flagged group.
    const toggle = screen.getByRole('switch', { name: /deal exchange/i })
    expect(toggle).toBeInTheDocument()
    expect(toggle).toHaveAttribute('aria-checked', 'true')
    await flushAsync()
  })

  test('relationship lines are derived from the ledger replay', async () => {
    mockGetRebalancerState.mockResolvedValue(flaggedGroup())
    render(<BotBudgetRebalancer accountId={1} />)
    await expandGroup()

    expect(await screen.findByText('borrowed 2 slots from NightOwl')).toBeInTheDocument()
    expect(screen.getByText('lent 2 slots to Alpha')).toBeInTheDocument()
    await flushAsync()
  })

  test('null derived figures render as "not computable", never as numbers', async () => {
    mockGetRebalancerState.mockResolvedValue(nullGroup())
    render(<BotBudgetRebalancer accountId={1} />)
    await expandGroup()

    expect((await screen.findAllByText('Deal exchange figures not computable'))).toHaveLength(2)
    expect(screen.getAllByText('Effective % not computable')).toHaveLength(2)
    expect(screen.queryByText(/open \/ \d+ allowed/)).not.toBeInTheDocument()
    expect(screen.queryByText(/deals borrowed|deals lent/)).not.toBeInTheDocument()
    // Configured values are still the user's own and still shown.
    expect(screen.getByText('Configured 10.0% · max 10 deals')).toBeInTheDocument()
    await flushAsync()
  })

  test('unflagged group renders exactly as before and never fetches the ledger', async () => {
    const g = flaggedGroup()
    mockGetRebalancerState.mockResolvedValue([{ ...g[0], deal_exchange_enabled: false }])
    render(<BotBudgetRebalancer accountId={1} />)
    await expandGroup()

    // The toggle is present but off (step 1f) — the group can be flagged
    // on from the panel; nothing exchange-specific renders until it is.
    const toggle = screen.getByRole('switch', { name: /deal exchange/i })
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    expect(screen.queryByText(/Configured .* max .* deals/)).not.toBeInTheDocument()
    expect(screen.queryByText(/Deal exchange audit/)).not.toBeInTheDocument()
    expect(mockGetRebalancerLedger).not.toHaveBeenCalled()
    // Headline stays the configured target, as today.
    expect(screen.getByText('10.0%')).toBeInTheDocument()
    await flushAsync()
  })

  test('audit panel lists ledger events newest first and pages with the endpoint', async () => {
    mockGetRebalancerState.mockResolvedValue(flaggedGroup())
    // Page size is 25 in the panel; emulate a 2-event first page by total.
    mockGetRebalancerLedger.mockImplementation((_a: number, limit: number, offset: number) => {
      const pageSize = offset === 0 ? 2 : limit
      return Promise.resolve({
        events: LEDGER_EVENTS.slice(offset, offset + pageSize),
        total: LEDGER_EVENTS.length,
        limit,
        offset,
      })
    })
    render(<BotBudgetRebalancer accountId={1} />)
    await expandGroup()

    expect(await screen.findByText('Deal exchange audit — USDC')).toBeInTheDocument()
    expect(await screen.findByText(/Give-back reversal/)).toBeInTheDocument()
    expect(screen.getByText(/Reverses event #1/)).toBeInTheDocument()
    expect(screen.getByText(/NightOwl — 1 slot, 3.2 pts/)).toBeInTheDocument()
    // Third (oldest) event is on the next page only.
    expect(screen.queryByText(/cycle-1/)).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Load more' }))
    expect(await screen.findByText(/cycle-1/)).toBeInTheDocument()
    expect(screen.getByText(/NightOwl — 2 slots, 6.4 pts/)).toBeInTheDocument()
    await waitFor(() =>
      expect(mockGetRebalancerLedger).toHaveBeenCalledWith(1, 25, 2)
    )
    // Fully paged: no further Load more.
    expect(screen.queryByRole('button', { name: 'Load more' })).not.toBeInTheDocument()
    await flushAsync()
  })

  test('saving a flagged group sends deal_exchange_enabled: true (step 1f)', async () => {
    mockGetRebalancerState.mockResolvedValue(flaggedGroup())
    mockSaveRebalancerGroup.mockResolvedValue([])
    render(<BotBudgetRebalancer accountId={1} />)
    await expandGroup()

    fireEvent.click(await screen.findByRole('button', { name: 'Save USDC Group' }))
    await waitFor(() => expect(mockSaveRebalancerGroup).toHaveBeenCalledTimes(1))
    const payload = mockSaveRebalancerGroup.mock.calls[0][0] as Record<string, unknown>
    expect(payload.deal_exchange_enabled).toBe(true)
    await flushAsync()
  })

  test('toggling a flagged group off sends deal_exchange_enabled: false on save', async () => {
    mockGetRebalancerState.mockResolvedValue(flaggedGroup())
    mockSaveRebalancerGroup.mockResolvedValue([])
    render(<BotBudgetRebalancer accountId={1} />)
    await expandGroup()

    const toggle = screen.getByRole('switch', { name: /deal exchange/i })
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-checked', 'false')

    fireEvent.click(await screen.findByRole('button', { name: 'Save USDC Group' }))
    await waitFor(() => expect(mockSaveRebalancerGroup).toHaveBeenCalledTimes(1))
    const payload = mockSaveRebalancerGroup.mock.calls[0][0] as Record<string, unknown>
    expect(payload.deal_exchange_enabled).toBe(false)
    await flushAsync()
  })

  test('an unflagged group can be flagged on from the panel and saved', async () => {
    const g = flaggedGroup()
    mockGetRebalancerState.mockResolvedValue([{ ...g[0], deal_exchange_enabled: false }])
    mockSaveRebalancerGroup.mockResolvedValue([])
    render(<BotBudgetRebalancer accountId={1} />)
    await expandGroup()

    const toggle = screen.getByRole('switch', { name: /deal exchange/i })
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-checked', 'true')

    fireEvent.click(await screen.findByRole('button', { name: 'Save USDC Group' }))
    await waitFor(() => expect(mockSaveRebalancerGroup).toHaveBeenCalledTimes(1))
    const payload = mockSaveRebalancerGroup.mock.calls[0][0] as Record<string, unknown>
    expect(payload.deal_exchange_enabled).toBe(true)
    await flushAsync()
  })
})

describe('deriveRelationships', () => {
  const nameOf = (id: number) => ({ 11: 'Alpha', 12: 'NightOwl' } as Record<number, string>)[id] ?? `Bot #${id}`

  test('replays borrows minus give-backs into open relationship lines', () => {
    const lines = deriveRelationships(LEDGER_EVENTS, nameOf)
    expect(lines.get(11)).toEqual(['borrowed 2 slots from NightOwl'])
    expect(lines.get(12)).toEqual(['lent 2 slots to Alpha'])
  })

  test('a fully returned borrow leaves no lines', () => {
    const lines = deriveRelationships([LEDGER_EVENTS[0], LEDGER_EVENTS[2]], nameOf)
    expect(lines.size).toBe(0)
  })
})
