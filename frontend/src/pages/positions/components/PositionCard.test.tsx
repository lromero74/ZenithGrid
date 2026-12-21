/**
 * Tests for PositionCard closing UX: a pending exit (closing_via_limit or a
 * live exit order) swaps the PriceBar for a "Closing…" strip and disables
 * close/cancel actions, while dust remnants show their real sub-cent value.
 */
import { afterAll, beforeAll, describe, test, expect, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ConfirmContext } from '../../../contexts/ConfirmContext'
import { NotificationContext, type NotificationContextType } from '../../../contexts/NotificationContext'
import { PositionCard } from './PositionCard'
import type { PositionWithPnL } from '../helpers'
import { api } from '../../../services/api'
import { useMaintenanceWindow } from '../../../hooks/useMaintenanceWindow'

vi.mock('../../../hooks/useMaintenanceWindow', () => ({
  useMaintenanceWindow: vi.fn(() => ({ active: false, startedAt: null })),
}))

const setMaintenance = (active: boolean, startedAt: string | null = null) =>
  vi.mocked(useMaintenanceWindow).mockReturnValue({ active, startedAt })

const originalGetContext = HTMLCanvasElement.prototype.getContext
beforeAll(() => {
  HTMLCanvasElement.prototype.getContext = vi.fn(() => null) as unknown as typeof originalGetContext
})
afterAll(() => {
  HTMLCanvasElement.prototype.getContext = originalGetContext
})

const notifications: NotificationContextType = {
  addToast: () => {},
  dismissToast: () => {},
  isConnected: false,
  audioEnabled: false,
  setAudioEnabled: () => {},
  tradeSoundSettings: { base_order: true, dca_order: true, sell_order: true },
  setTradeSoundEnabled: () => {},
  suppressPaperWhenReal: false,
  setSuppressPaperWhenReal: () => {},
  setActiveAccountIsPaper: () => {},
}

const makePosition = (overrides: Record<string, unknown> = {}): PositionWithPnL =>
  ({
    id: 7,
    status: 'open',
    product_id: 'ETH-USDC',
    direction: 'long',
    max_quote_allowed: 100,
    total_quote_spent: 60,
    total_base_acquired: 0.02,
    average_buy_price: 3000,
    trade_count: 1,
    opened_at: '2024-01-01T00:00:00Z',
    strategy_config_snapshot: {
      take_profit_percentage: 2,
      max_safety_orders: 3,
      price_deviation: 2.5,
      safety_order_step_scale: 1.0,
    },
    _cachedPnL: { quote: 0, quoteCurrency: 'USDC', percent: 0, usd: 0, currentPrice: 3000 },
    ...overrides,
  }) as unknown as PositionWithPnL

const exitOrder = {
  order_kind: 'Exit',
  side: 'SELL',
  resting_side: 'ask',
  status: 'pending',
  is_post_only: false,
  limit_price: 3060,
  filled_base: 0,
  remaining_base: 0.02,
  fill_pct: 0,
}

function renderCard(
  position: PositionWithPnL,
  currentPrice = 3000,
  extraProps: Record<string, unknown> = {},
  confirmFn: (options: { title: string; message: string }) => Promise<boolean> = async () => false,
  addToast = notifications.addToast,
) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const noop = () => {}
  return render(
    <QueryClientProvider client={client}>
      <ConfirmContext.Provider value={confirmFn}>
        <NotificationContext.Provider value={{ ...notifications, addToast }}>
          <PositionCard
            position={position}
            currentPrice={currentPrice}
            bots={[]}
            btcUsdPrice={0}
            trades={[]}
            selectedPosition={null}
            onTogglePosition={noop}
            onOpenChart={noop}
            onOpenLightweightChart={noop}
            onOpenLimitClose={noop}
            onOpenLogs={noop}
            onOpenAddFunds={noop}
            onOpenEditSettings={noop}
            onOpenNotes={noop}
            onOpenTradeHistory={noop}
            onCheckSlippage={noop}
            onRefetch={noop}
            {...extraProps}
          />
        </NotificationContext.Provider>
      </ConfirmContext.Provider>
    </QueryClientProvider>
  )
}

describe('PositionCard untradable-position warning', () => {
  test('shows warning and flagged-only cancel action with exact Coinbase tooltip', () => {
    const warning = {
      position_id: 7,
      product_id: 'GRT-BTC',
      reason: 'Coinbase product status is delisted.', kind: 'dead',
    }
    const toggle = vi.fn()
    const post = vi.spyOn(api, 'post').mockResolvedValue({ data: { outcome: 'cancelled', message: 'cancelled' } } as never)
    renderCard(makePosition(), 3000, { untradablePosition: warning, onTogglePosition: toggle })
    const badge = screen.getByText('No longer tradable')
    expect(badge.getAttribute('title')).toBe(
      'Coinbase product status is delisted. Cancel it to keep the coins.',
    )
    const oldCancel = screen.getByRole('button', { name: 'Show details' })
    expect(oldCancel.className).toContain('text-red-400')
    expect(oldCancel.textContent).toContain('📋')
    expect(oldCancel.className).not.toContain('amber')
    expect(screen.getByRole('button', { name: /Cancel position \(keep coins\)/ })).toBeTruthy()

    fireEvent.click(oldCancel)
    expect(toggle).toHaveBeenCalledWith(7)
    expect(post).not.toHaveBeenCalled()
    post.mockRestore()
  })

  test('unflagged Show details still toggles the card without canceling the position', () => {
    const toggle = vi.fn()
    const post = vi.spyOn(api, 'post').mockResolvedValue({ data: { outcome: 'cancelled', message: 'cancelled' } } as never)
    renderCard(makePosition(), 3000, { onTogglePosition: toggle }, async () => true)

    fireEvent.click(screen.getByRole('button', { name: 'Show details' }))

    expect(toggle).toHaveBeenCalledWith(7)
    expect(post).not.toHaveBeenCalled()
    expect(screen.queryByRole('button', { name: /Cancel position \(keep coins\)/ })).toBeNull()
    post.mockRestore()
  })

  test('selected card says Hide details and still toggles without canceling the position', () => {
    const toggle = vi.fn()
    const post = vi.spyOn(api, 'post').mockResolvedValue({ data: { outcome: 'cancelled', message: 'cancelled' } } as never)
    renderCard(makePosition(), 3000, { selectedPosition: 7, onTogglePosition: toggle })

    fireEvent.click(screen.getByRole('button', { name: 'Hide details' }))

    expect(toggle).toHaveBeenCalledWith(7)
    expect(post).not.toHaveBeenCalled()
    expect(screen.queryByRole('button', { name: 'Show details' })).toBeNull()
    post.mockRestore()
  })

  test('flagged cancel-position button confirms, calls the existing endpoint once, and refreshes', async () => {
    const post = vi.spyOn(api, 'post').mockResolvedValue({ data: { outcome: 'cancelled', message: 'cancelled' } } as never)
    const refetch = vi.fn()
    const toggle = vi.fn()
    renderCard(
      makePosition(),
      3000,
      {
        untradablePosition: {
          position_id: 7,
          product_id: 'GRT-BTC',
          reason: 'Coinbase product status is delisted.', kind: 'dead',
        },
        onRefetch: refetch,
        onTogglePosition: toggle,
      },
      async () => true,
    )

    fireEvent.click(screen.getByRole('button', { name: /Cancel position \(keep coins\)/ }))

    await waitFor(() => expect(post).toHaveBeenCalledWith('/positions/7/cancel'))
    expect(post).toHaveBeenCalledOnce()
    expect(refetch).toHaveBeenCalledOnce()
    expect(toggle).not.toHaveBeenCalled()
    post.mockRestore()
  })

  test('already-closed response explains filled orders without claiming coins remain', async () => {
    const post = vi.spyOn(api, 'post').mockResolvedValue({
      data: { outcome: 'already_closed', message: 'Position was already closed by filled limit-ladder steps' },
    } as never)
    const refetch = vi.fn()
    const addToast = vi.fn()
    renderCard(
      makePosition(),
      3000,
      { untradablePosition: { position_id: 7, product_id: 'GRT-BTC', reason: 'delisted', kind: 'dead' }, onRefetch: refetch },
      async () => true,
      addToast,
    )

    fireEvent.click(screen.getByRole('button', { name: /Cancel position \(keep coins\)/ }))

    await waitFor(() => expect(addToast).toHaveBeenCalledWith(expect.objectContaining({
      title: 'Position Already Closed',
      message: expect.stringContaining('filled'),
    })))
    expect(addToast.mock.calls[0][0].message).not.toContain('coins remain')
    expect(refetch).toHaveBeenCalledOnce()
    expect(post).toHaveBeenCalledOnce()
    post.mockRestore()
  })

  test('cancel failure shows error and does not refetch as success', async () => {
    const post = vi.spyOn(api, 'post').mockRejectedValue(new Error('cancel not confirmed'))
    const refetch = vi.fn()
    const addToast = vi.fn()
    renderCard(
      makePosition(),
      3000,
      { untradablePosition: { position_id: 7, product_id: 'GRT-BTC', reason: 'delisted', kind: 'dead' }, onRefetch: refetch },
      async () => true,
      addToast,
    )

    fireEvent.click(screen.getByRole('button', { name: /Cancel position \(keep coins\)/ }))

    await waitFor(() => expect(addToast).toHaveBeenCalledWith(expect.objectContaining({ type: 'error' })))
    expect(refetch).not.toHaveBeenCalled()
    post.mockRestore()
  })

  test('declined flagged cancel confirmation makes no request', async () => {
    const post = vi.spyOn(api, 'post').mockResolvedValue({ data: { outcome: 'cancelled', message: 'cancelled' } } as never)
    const refetch = vi.fn()
    renderCard(
      makePosition(),
      3000,
      {
        untradablePosition: {
          position_id: 7,
          product_id: 'GRT-BTC',
          reason: 'Coinbase product status is delisted.', kind: 'dead',
        },
        onRefetch: refetch,
      },
      async () => false,
    )

    fireEvent.click(screen.getByRole('button', { name: /Cancel position \(keep coins\)/ }))

    await waitFor(() => expect(post).not.toHaveBeenCalled())
    expect(refetch).not.toHaveBeenCalled()
    post.mockRestore()
  })
})

describe('PositionCard paused-market treatment', () => {
  const paused = {
    position_id: 7,
    product_id: 'BTC-USDC',
    reason: 'Coinbase product status is offline.',
    kind: 'paused' as const,
  }

  test('shows the calm Trading paused badge and no cancel nudge', () => {
    setMaintenance(false)
    renderCard(makePosition(), 3000, { untradablePosition: paused })
    const badge = screen.getByText('Trading paused')
    expect(badge.getAttribute('title')).toContain('temporarily paused')
    expect(badge.getAttribute('title')).not.toContain('Cancel it')
    expect(badge.className).toContain('sky')
    expect(badge.className).not.toContain('amber')
    expect(screen.queryByText('No longer tradable')).toBeNull()
    expect(screen.queryByRole('button', { name: /Cancel position \(keep coins\)/ })).toBeNull()
  })

  test('disables order actions with the paused reason while details and settings stay live', () => {
    setMaintenance(false)
    renderCard(makePosition(), 3000, { untradablePosition: paused })
    for (const name of [/Close at market/, /Close at limit/, /Add funds/]) {
      const button = screen.getByRole('button', { name }) as HTMLButtonElement
      expect(button.disabled).toBe(true)
      expect(button.getAttribute('title')).toBe('Unavailable while Coinbase has paused this market')
    }
    expect((screen.getByRole('button', { name: 'Show details' }) as HTMLButtonElement).disabled).toBe(false)
    expect((screen.getByRole('button', { name: /Decision History/ }) as HTMLButtonElement).disabled).toBe(false)
    expect((screen.getByRole('button', { name: /Edit deal/ }) as HTMLButtonElement).disabled).toBe(false)
  })
})

describe('PositionCard during a Coinbase maintenance window', () => {
  test('disables order actions with the maintenance reason on an unflagged card', () => {
    setMaintenance(true, '2026-12-19T15:00:00+00:00')
    renderCard(makePosition(), 3000, {})
    for (const name of [/Close at market/, /Close at limit/, /Add funds/]) {
      const button = screen.getByRole('button', { name }) as HTMLButtonElement
      expect(button.disabled).toBe(true)
      expect(button.getAttribute('title')).toBe('Unavailable during Coinbase maintenance')
    }
    expect((screen.getByRole('button', { name: /Edit deal/ }) as HTMLButtonElement).disabled).toBe(false)
    setMaintenance(false)
  })

  test('keeps the dead badge but disables its cancel action during maintenance', () => {
    setMaintenance(true, '2026-12-19T15:00:00+00:00')
    const warning = {
      position_id: 7,
      product_id: 'GRT-BTC',
      reason: 'Coinbase confirmed GRT-BTC is no longer available (not_found).',
      kind: 'dead' as const,
    }
    renderCard(makePosition(), 3000, { untradablePosition: warning })
    expect(screen.getByText('No longer tradable')).toBeTruthy()
    const cancel = screen.getByRole('button', { name: /Cancel position \(keep coins\)/ }) as HTMLButtonElement
    expect(cancel.disabled).toBe(true)
    expect(cancel.getAttribute('title')).toBe('Unavailable during Coinbase maintenance')
    setMaintenance(false)
  })

  test('order actions are enabled again when no maintenance is active', () => {
    setMaintenance(false)
    renderCard(makePosition(), 3000, {})
    for (const name of [/Close at market/, /Close at limit/, /Add funds/]) {
      expect((screen.getByRole('button', { name }) as HTMLButtonElement).disabled).toBe(false)
    }
  })
})

describe('PositionCard closing strip', () => {
  test('closing via limit swaps the PriceBar for a Closing strip and disables Cancel', () => {
    renderCard(
      makePosition({
        closing_via_limit: true,
        limit_order_details: {
          limit_price: 3060,
          remaining_amount: 0.02,
          filled_amount: 0,
          fill_percentage: 0,
          fills: [],
          status: 'pending',
        },
      })
    )
    expect(screen.getByText(/Closing/)).toBeTruthy()
    expect(screen.queryByText('SO1')).toBeNull()
    expect(screen.getByRole('button', { name: 'Show details' })).toBeDisabled()
    // Escape hatches stay live: history + refresh.
    expect(screen.getByRole('button', { name: /Decision History/ })).toBeEnabled()
    expect(screen.getByRole('button', { name: /Refresh/ })).toBeEnabled()
  })

  test('live exit order disables market/limit close actions', () => {
    renderCard(makePosition({ live_orders: [exitOrder] }))
    expect(screen.getByText(/Closing/)).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Show details' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '💱 Close at market' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '📊 Close at limit' })).toBeDisabled()
    expect(screen.getByRole('button', { name: /Decision History/ })).toBeEnabled()
    expect(screen.getByRole('button', { name: /Refresh/ })).toBeEnabled()
  })

  test('open position keeps the bar and enabled actions', () => {
    renderCard(makePosition())
    expect(screen.queryByText(/Closing/)).toBeNull()
    expect(screen.getByText('SO1')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Show details' })).toBeEnabled()
    expect(screen.getByRole('button', { name: '💱 Close at market' })).toBeEnabled()
    expect(screen.getByRole('button', { name: '📊 Close at limit' })).toBeEnabled()
  })
})

describe('PositionCard dust chip', () => {
  test('sub-minimum remainder shows the real sub-cent value, never 0.00', () => {
    // 4e-7 ETH @ $3000 = $0.0012 remaining — below the $1 exchange minimum.
    renderCard(
      makePosition({ total_base_acquired: 0.0000004, total_quote_spent: 0.0012 }),
      3000
    )
    const chip = screen.getByText(/Dust/)
    expect(chip.textContent).toContain('0.0012')
    expect(chip.textContent).not.toContain('0.00 USDC')
    expect(screen.getByText('0.0012 USDC')).toBeTruthy()
  })

  test('normal-size position shows no dust chip', () => {
    renderCard(makePosition())
    expect(screen.queryByText(/Dust/)).toBeNull()
  })

  test('exit in flight owns the state: Closing strip, no dust chip', () => {
    renderCard(
      makePosition({
        closing_via_limit: true,
        total_base_acquired: 0.0000004,
        total_quote_spent: 0.0012,
      }),
      3000
    )
    expect(screen.getByText(/Closing/)).toBeTruthy()
    expect(screen.queryByText(/Dust/)).toBeNull()
  })
})

describe('PositionCard safety-orders column (v3.57.27)', () => {
  test('rows read Completed / Open / Max with tooltips', () => {
    renderCard(makePosition({ pending_orders_count: 2 }))
    expect(screen.getByText(/Completed:/)).toBeTruthy()
    expect(screen.getByText(/Open:/)).toBeTruthy()
    expect(screen.queryByText(/Active:/)).toBeNull()
    const openRow = screen.getByText(/Open:/).closest('div')
    expect(openRow?.getAttribute('title')).toMatch(/resting/i)
    expect(screen.getByText(/Max:/)).toBeTruthy()
  })

  test('Budget Used line still shows used/total and percent', () => {
    renderCard(makePosition())
    expect(screen.getByText(/Budget Used/)).toBeTruthy()
    expect(screen.getByText(/\(60%\)/)).toBeTruthy()
  })
})

describe('PositionCard sale-in-progress block', () => {
  const progress = {
    sold_base: 1234,
    chunks: 3,
    avg_price: 0.351,
    remaining_base: 15151,
    started_at: '2026-01-01T12:00:00',
    last_chunk_at: '2026-01-01T14:00:00',
  }

  test('shows the badge and bar only when exit progress exists', () => {
    const { rerender } = renderCard(makePosition({ product_id: 'AVT-USD' }))
    expect(screen.queryByText('Sale in progress')).toBeNull()

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const noop = () => {}
    rerender(
      <QueryClientProvider client={client}>
        <ConfirmContext.Provider value={async () => false}>
          <NotificationContext.Provider value={{ ...notifications, addToast: notifications.addToast }}>
            <PositionCard
              position={makePosition({ product_id: 'AVT-USD' })}
              currentPrice={0.4}
              bots={[]}
              btcUsdPrice={0}
              trades={[]}
              selectedPosition={null}
              onTogglePosition={noop}
              onOpenChart={noop}
              onOpenLightweightChart={noop}
              onOpenLimitClose={noop}
              onOpenLogs={noop}
              onOpenAddFunds={noop}
              onOpenEditSettings={noop}
              onOpenNotes={noop}
              onOpenTradeHistory={noop}
              onCheckSlippage={noop}
              onRefetch={noop}
              exitProgress={progress}
            />
          </NotificationContext.Provider>
        </ConfirmContext.Provider>
      </QueryClientProvider>
    )
    expect(screen.getByText('Sale in progress')).toBeTruthy()
    expect(screen.getByText(/1,234 of 16,385 AVT sold/)).toBeTruthy()
  })
})

describe('PositionCard price bar effects (AERO-USDC, in the bag)', () => {
  test('effects ON and past the backend TP gate: fx canvas renders, no plain green fill', () => {
    localStorage.setItem('pricebar-effects', JSON.stringify({ enabled: true }))
    const { container } = renderCard(
      makePosition({
        product_id: 'AERO-USDC',
        average_buy_price: 0.7803100000000001,
        tp_min_profit_price: 0.8073537650837538,
        strategy_config_snapshot: { min_profit_percentage: 2.23, max_safety_orders: 3, price_deviation: 2.5 },
        _cachedPnL: { quote: 1, quoteCurrency: 'USDC', percent: 6.74, usd: 1, currentPrice: 0.8329 },
      }),
      0.8329
    )
    expect(screen.getByTestId('price-bar-fx')).toBeTruthy()
    expect(container.querySelector('.bg-green-500')).toBeNull()
    localStorage.clear()
  })
})

describe('PositionCard blacklist halo', () => {
  test('blacklisted position renders a red halo, clean position does not', () => {
    const { container, unmount } = renderCard(makePosition(), 3000, { isBlacklisted: true })
    const halo = container.firstChild as HTMLElement
    expect(halo.className).toContain('ring-red-500')
    expect(halo.className).toContain('border-red-500')
    expect(halo.getAttribute('title')).toMatch(/blacklisted/i)
    unmount()

    const clean = renderCard(makePosition())
    const plain = clean.container.firstChild as HTMLElement
    expect(plain.className).not.toContain('ring-red-500')
    expect(plain.className).toContain('border-slate-700')
    clean.unmount()
  })
})
