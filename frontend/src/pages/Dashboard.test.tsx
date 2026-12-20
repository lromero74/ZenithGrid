import { describe, test, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, waitFor, screen, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import React from 'react'
import { MemoryRouter } from 'react-router-dom'

import Dashboard from './Dashboard'

vi.mock('../services/api', () => ({
  botsApi: {
    getAll: vi.fn(),
    getStats: vi.fn(),
    stop: vi.fn(),
    start: vi.fn(),
  },
  positionsApi: {
    getAll: vi.fn(),
    getCompletedStats: vi.fn(),
  },
  authFetch: vi.fn(),
  accountValueApi: { getHistory: vi.fn() },
  transfersApi: {
    getRecentSummary: vi.fn(),
    getSummary: vi.fn(),
  },
}))

vi.mock('../contexts/AccountContext', () => ({
  useAccount: vi.fn(),
  getChainName: vi.fn(() => 'Ethereum'),
}))

vi.mock('../contexts/NotificationContext', () => ({
  useNotifications: vi.fn(() => ({
    addToast: vi.fn(),
  })),
}))

vi.mock('../hooks/usePermission', () => ({
  usePermission: vi.fn(() => true),
}))

vi.mock('../hooks/useAccountValueSummary', () => ({
  useAccountValueSummary: vi.fn(() => ({
    summary: {
      account_id: 7,
      total_usd_value: 1234.56,
      total_btc_value: 0.012345,
      is_stale: false,
      is_refreshing: false,
    },
  })),
}))

vi.mock('../components/trading/AccountValueChart', () => ({
  AccountValueChart: ({ onTimeRangeChange }: { onTimeRangeChange?: (r: string) => void }) =>
    React.createElement('div', null, 'Account Value Chart',
      React.createElement('button', { onClick: () => onTimeRangeChange?.('30d') }, 'range-30d')),
}))

vi.mock('../components/trading/MarketSentimentCards', () => ({
  MarketSentimentCards: () => React.createElement('div', null, 'Market Sentiment'),
}))

import { botsApi, positionsApi, authFetch, transfersApi, accountValueApi } from '../services/api'
import { useAccount } from '../contexts/AccountContext'
import { useAccountValueSummary } from '../hooks/useAccountValueSummary'

function createWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })

  return function Wrapper({ children }: { children: React.ReactNode }) {
    return React.createElement(
      MemoryRouter,
      undefined,
      React.createElement(QueryClientProvider, { client: queryClient }, children),
    )
  }
}

describe('Dashboard startup query deferral', () => {
  beforeEach(() => {
    vi.useRealTimers()
    vi.clearAllMocks()
    localStorage.removeItem('zenith-bots-projection-basis')

    vi.mocked(useAccount).mockReturnValue({
      selectedAccount: {
        id: 7,
        name: 'Paper',
        type: 'cex',
        is_paper_trading: true,
      },
    } as unknown as ReturnType<typeof useAccount>)

    vi.mocked(accountValueApi.getHistory).mockResolvedValue(
      [{ date: '2026-01-01', timestamp: '2026-01-01T00:00:00Z', total_value_usd: 600, total_value_btc: 0.01 }] as never)
    vi.mocked(botsApi.getAll).mockResolvedValue([
      {
        id: 101,
        name: 'Momentum Bot',
        is_active: true,
        account_id: 7,
        product_id: 'ETH-USD',
        strategy_type: 'grid',
      },
    ] as unknown as Awaited<ReturnType<typeof botsApi.getAll>>)
    vi.mocked(botsApi.getStats).mockResolvedValue({
      open_positions: 1,
      max_concurrent_deals: 3,
      total_profit_quote: 12.34,
      quote_currency: 'USD',
    } as unknown as Awaited<ReturnType<typeof botsApi.getStats>>)
    vi.mocked(positionsApi.getAll).mockImplementation(async (status?: string) => {
      if (status === 'open') {
        return [
          {
            id: 1,
            account_id: 7,
            status: 'open',
            opened_at: '2026-04-22T00:00:00Z',
            total_quote_spent: 100,
            product_id: 'ETH-USD',
          },
        ] as unknown as Awaited<ReturnType<typeof positionsApi.getAll>>
      }
      return [
        {
          id: 2,
          account_id: 7,
          status: 'closed',
          opened_at: '2026-04-21T00:00:00Z',
          profit_usd: 10,
          profit_quote: 10,
          profit_percentage: 10,
          total_quote_spent: 100,
          product_id: 'ETH-USD',
        },
      ] as unknown as Awaited<ReturnType<typeof positionsApi.getAll>>
    })
    vi.mocked(positionsApi.getCompletedStats).mockResolvedValue({
      total_profit_btc: 0,
      total_profit_usd: 10,
      win_rate: 100,
      total_trades: 1,
      winning_trades: 1,
      losing_trades: 0,
      average_profit_usd: 10,
    })
    vi.mocked(authFetch).mockResolvedValue({
      ok: true,
      json: () => Promise.resolve({ reserved_usd: 0, reserved_btc: 0 }),
    } as unknown as Awaited<ReturnType<typeof authFetch>>)
    vi.mocked(transfersApi.getRecentSummary).mockResolvedValue({
      last_30d_net_deposits_usd: 0,
    } as unknown as Awaited<ReturnType<typeof transfersApi.getRecentSummary>>)
    vi.mocked(transfersApi.getSummary).mockResolvedValue({
      net_deposits_usd: 0,
    } as unknown as Awaited<ReturnType<typeof transfersApi.getSummary>>)
  })

  afterEach(() => {
    vi.clearAllMocks()
  })

  test('keeps non-critical dashboard queries off the first render critical path', async () => {
    render(<Dashboard onNavigate={vi.fn()} />, { wrapper: createWrapper() })

    await waitFor(() => {
      expect(botsApi.getAll).toHaveBeenCalledWith('7d', 7)
      expect(positionsApi.getAll).toHaveBeenCalledWith('open', 100, 7)
      expect(positionsApi.getAll).toHaveBeenCalledWith('closed', 100, 7)
      expect(positionsApi.getCompletedStats).toHaveBeenCalledWith(7)
    })

    expect(transfersApi.getRecentSummary).not.toHaveBeenCalled()
    expect(authFetch).not.toHaveBeenCalledWith('/api/account-value/reservations?account_id=7')
    expect(botsApi.getStats).not.toHaveBeenCalled()
  })

  test('starts deferred dashboard queries shortly after first paint', async () => {
    render(<Dashboard onNavigate={vi.fn()} />, { wrapper: createWrapper() })

    await waitFor(() => {
      expect(screen.getByText('Momentum Bot')).toBeInTheDocument()
    })

    await waitFor(() => {
      expect(transfersApi.getRecentSummary).toHaveBeenCalled()
      expect(authFetch).toHaveBeenCalledWith('/api/account-value/reservations?account_id=7')
      expect(botsApi.getStats).toHaveBeenCalledWith(101)
    }, { timeout: 4000 })
  }, 5000)

  test('recent deposit summary is requested for the selected account and refetched on switch', async () => {
    const liveAccount = (id: number) => ({
      selectedAccount: { id, name: `Live ${id}`, type: 'cex', is_paper_trading: false },
    }) as unknown as ReturnType<typeof useAccount>
    vi.mocked(useAccount).mockReturnValue(liveAccount(7))

    const wrapper = createWrapper()
    const { rerender } = render(<Dashboard onNavigate={vi.fn()} />, { wrapper })

    await waitFor(() => {
      expect(transfersApi.getRecentSummary).toHaveBeenCalledWith(7)
    }, { timeout: 4000 })

    vi.mocked(useAccount).mockReturnValue(liveAccount(8))
    rerender(<Dashboard onNavigate={vi.fn()} />)

    await waitFor(() => {
      expect(transfersApi.getRecentSummary).toHaveBeenCalledWith(8)
    }, { timeout: 4000 })
  }, 10000)

  test('does not show account A deposit note after switching to account B', async () => {
    const liveAccount = (id: number) => ({
      selectedAccount: { id, name: `Live ${id}`, type: 'cex', is_paper_trading: false },
    }) as unknown as ReturnType<typeof useAccount>
    vi.mocked(transfersApi.getRecentSummary).mockImplementation((async (accountId?: number) => ({
      last_30d_net_deposits_usd: accountId === 7 ? 1234 : 0,
    })) as never)
    vi.mocked(useAccount).mockReturnValue(liveAccount(7))

    const wrapper = createWrapper()
    const { rerender } = render(<Dashboard onNavigate={vi.fn()} />, { wrapper })
    await waitFor(() => {
      expect(screen.getByText(/1,234\.00 deposited/)).toBeInTheDocument()
    }, { timeout: 4000 })

    vi.mocked(useAccount).mockReturnValue(liveAccount(8))
    rerender(<Dashboard onNavigate={vi.fn()} />)

    await waitFor(() => {
      expect(screen.queryByText(/1,234\.00 deposited/)).not.toBeInTheDocument()
    }, { timeout: 4000 })
  }, 10000)

  test('keeps prop guard status deferred and gated to prop-firm accounts', async () => {
    vi.mocked(useAccount).mockReturnValue({
      selectedAccount: {
        id: 7,
        name: 'Paper',
        type: 'cex',
        is_paper_trading: true,
        prop_firm: null,
      },
    } as unknown as ReturnType<typeof useAccount>)

    render(<Dashboard onNavigate={vi.fn()} />, { wrapper: createWrapper() })

    await waitFor(() => {
      expect(transfersApi.getRecentSummary).toHaveBeenCalled()
    }, { timeout: 4000 })

    expect(authFetch).not.toHaveBeenCalledWith('/api/propguard/7/status')
  }, 5000)

  test('rate toggle: basis = window-start value + in-window transfers; compounded follows the basis', async () => {
    vi.mocked(botsApi.getAll).mockResolvedValue([
      {
        id: 101, name: 'Momentum Bot', is_active: true, account_id: 7,
        product_id: 'ETH-USD', strategy_type: 'grid', avg_daily_pnl_usd: 10,
      },
    ] as unknown as Awaited<ReturnType<typeof botsApi.getAll>>)
    const transfers = (n: number) => ({ net_deposits_usd: n }) as
      unknown as Awaited<ReturnType<typeof transfersApi.getSummary>>
    vi.mocked(transfersApi.getSummary).mockResolvedValue(transfers(400))

    const v = 1234.56
    const monthlyOnBasis = 1000 * (Math.pow(1 + 10 / 1000, 30) - 1)
    const monthlyOnValue = v * (Math.pow(1 + 10 / v, 30) - 1)

    const { unmount } = render(<Dashboard onNavigate={vi.fn()} />, { wrapper: createWrapper() })
    // default basis: start 600 + transfers 400 = 1000 -> 10/1000 = 1.00% on both rows (T-compound-basis)
    expect((await screen.findAllByText('(+1.00%)', undefined, { timeout: 4000 })).length).toBeGreaterThanOrEqual(2)
    expect(transfersApi.getSummary).toHaveBeenCalledWith({ account_id: 7, start: '2026-01-01' })
    expect(screen.getByText(`+$${monthlyOnBasis.toFixed(2)}`)).toBeInTheDocument()
    expect(screen.getByText(`(+${((monthlyOnBasis / 1000) * 100).toFixed(2)}%)`)).toBeInTheDocument()

    // current value (1234.56) -> 0.81% on both rows; compounded follows the basis
    fireEvent.change(screen.getByLabelText('Rate based on'), { target: { value: 'current_value' } })
    expect((await screen.findAllByText('(+0.81%)')).length).toBe(2) // projected + compounded daily (both on current value)
    expect(screen.getByText(`+$${monthlyOnValue.toFixed(2)}`)).toBeInTheDocument()

    // changing the chart range re-queries history for that window and updates the basis
    vi.mocked(accountValueApi.getHistory).mockResolvedValue(
      [{ date: '2026-09-01', timestamp: '2026-09-01T00:00:00Z', total_value_usd: 2000, total_value_btc: 0.02 }] as never)
    fireEvent.change(screen.getByLabelText('Rate based on'), { target: { value: 'net_deposits' } })
    fireEvent.click(screen.getByText('range-30d'))
    // 2000 + 400 = 2400 -> 10/2400 = 0.42% on both rows
    expect((await screen.findAllByText('(+0.42%)', undefined, { timeout: 4000 })).length).toBeGreaterThanOrEqual(2)
    expect(accountValueApi.getHistory).toHaveBeenCalledWith(30, true, 7)
    expect(transfersApi.getSummary).toHaveBeenCalledWith({ account_id: 7, start: '2026-09-01' })
    unmount()
  }, 15000)

  test('withdrawals exceed deposits in window but positive start value keeps a positive basis', async () => {
    vi.mocked(botsApi.getAll).mockResolvedValue([
      {
        id: 101, name: 'Momentum Bot', is_active: true, account_id: 7,
        product_id: 'ETH-USD', strategy_type: 'grid', avg_daily_pnl_usd: 10,
      },
    ] as unknown as Awaited<ReturnType<typeof botsApi.getAll>>)
    vi.mocked(transfersApi.getSummary).mockResolvedValue(
      { net_deposits_usd: -100 } as unknown as Awaited<ReturnType<typeof transfersApi.getSummary>>)
    localStorage.setItem('zenith-projected-rate-basis', 'net_deposits')
    render(<Dashboard onNavigate={vi.fn()} />, { wrapper: createWrapper() })
    // 600 - 100 = 500 -> 2.00% on both rows
    expect((await screen.findAllByText('(+2.00%)', undefined, { timeout: 4000 })).length).toBeGreaterThanOrEqual(2)
    localStorage.removeItem('zenith-projected-rate-basis')
  }, 8000)

  test('basis <= 0 shows a dash with a neutral tooltip on both rows (T-compound-basis)', async () => {
    vi.mocked(botsApi.getAll).mockResolvedValue([
      {
        id: 101, name: 'Momentum Bot', is_active: true, account_id: 7,
        product_id: 'ETH-USD', strategy_type: 'grid', avg_daily_pnl_usd: 10,
      },
    ] as unknown as Awaited<ReturnType<typeof botsApi.getAll>>)
    vi.mocked(transfersApi.getSummary).mockResolvedValue(
      { net_deposits_usd: -1809.73 } as unknown as Awaited<ReturnType<typeof transfersApi.getSummary>>)
    localStorage.setItem('zenith-projected-rate-basis', 'net_deposits')
    render(<Dashboard onNavigate={vi.fn()} />, { wrapper: createWrapper() })
    const dashes = await screen.findAllByTitle(/Not computable: capital basis .*\(start value .* \+ net transfers .*\) is \u2264 0; check Transfers/,
      undefined, { timeout: 4000 })
    expect(dashes.length).toBe(14) // 7 straight + 7 compounded cells, one shared tooltip
    localStorage.removeItem('zenith-projected-rate-basis')
  }, 8000)

  test('current-value rate shows an em dash while the new summary loads', async () => {
    vi.mocked(botsApi.getAll).mockResolvedValue([
      {
        id: 101, name: 'Momentum Bot', is_active: true, account_id: 7,
        product_id: 'ETH-USD', strategy_type: 'grid', avg_daily_pnl_usd: 10,
      },
    ] as unknown as Awaited<ReturnType<typeof botsApi.getAll>>)
    // the hook withholds the previous account's summary during a switch (see its own test)
    vi.mocked(useAccountValueSummary).mockReturnValue(
      { summary: undefined, isLoading: true } as unknown as ReturnType<typeof useAccountValueSummary>,
    )
    localStorage.setItem('zenith-projected-rate-basis', 'current_value')
    render(<Dashboard onNavigate={vi.fn()} />, { wrapper: createWrapper() })
    await waitFor(() => {
      expect(screen.getAllByText('(\u2014%)').length).toBeGreaterThan(0)
    }, { timeout: 4000 })
    expect(screen.queryByText('(+0.81%)')).not.toBeInTheDocument()
    localStorage.removeItem('zenith-projected-rate-basis')
  }, 8000)

  test('stop toggle invalidates the dashboard-bots list so it refetches without the 30s poll (T2)', async () => {
    vi.mocked(botsApi.stop).mockResolvedValue(undefined as never)
    render(<Dashboard onNavigate={vi.fn()} />, { wrapper: createWrapper() })
    const stopButton = await screen.findByRole('button', { name: /Stop/ })
    await waitFor(() => {
      expect(botsApi.getAll).toHaveBeenCalledTimes(1)
    })
    fireEvent.click(stopButton)
    await waitFor(() => {
      expect(botsApi.stop).toHaveBeenCalledWith(101)
      expect(botsApi.getAll).toHaveBeenCalledTimes(2)
    }, { timeout: 4000 })
  }, 8000)

  test('garbage stored projectionBasis falls back to 7d; a valid stored value is kept (T2)', async () => {
    localStorage.setItem('zenith-bots-projection-basis', 'garbage')
    render(<Dashboard onNavigate={vi.fn()} />, { wrapper: createWrapper() })
    await waitFor(() => {
      expect(botsApi.getAll).toHaveBeenCalledWith('7d', 7)
    })
    expect(botsApi.getAll).not.toHaveBeenCalledWith('garbage', 7)
  })

  test('valid stored projectionBasis is preserved (T2)', async () => {
    localStorage.setItem('zenith-bots-projection-basis', '30d')
    render(<Dashboard onNavigate={vi.fn()} />, { wrapper: createWrapper() })
    await waitFor(() => {
      expect(botsApi.getAll).toHaveBeenCalledWith('30d', 7)
    })
  })
})
