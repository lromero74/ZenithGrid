import { describe, test, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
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
      account_id: 1,
      total_usd_value: 204.57,
      total_btc_value: 0.012345,
      is_stale: false,
      is_refreshing: false,
    },
  })),
}))

vi.mock('../components/trading/AccountValueChart', () => ({
  AccountValueChart: ({ onTimeRangeChange }: { onTimeRangeChange?: (r: string) => void }) =>
    React.createElement('div', null, 'Account Value Chart',
      React.createElement('button', { onClick: () => onTimeRangeChange?.('7d') }, 'range-7d'),
      React.createElement('button', { onClick: () => onTimeRangeChange?.('30d') }, 'range-30d')),
}))

vi.mock('../components/trading/MarketSentimentCards', () => ({
  MarketSentimentCards: () => React.createElement('div', null, 'Market Sentiment'),
}))

import { botsApi, positionsApi, authFetch, transfersApi, accountValueApi } from '../services/api'
import { useAccount } from '../contexts/AccountContext'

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


const HIST = [{
  date: '2026-09-28', timestamp: '2026-09-28T00:00:00', total_value_btc: 0.0023754109476082064,
  total_value_usd: 199.83848906100002, usd_portion_usd: 139.19646263820007, btc_portion_btc: 0.0006775103679434581,
}]
const DAYS7 = ['2026-09-28', '2026-09-29', '2026-09-30', '2026-10-01', '2026-10-02', '2026-10-03', '2026-10-04']
const HIST7 = DAYS7.map((d) => ({ ...HIST[0], date: d, timestamp: `${d}T00:00:00` }))
const DAILY = 0.6
const sum = (n: number) => ({ net_deposits_usd: n, total_deposits_usd: 50.18, total_withdrawals_usd: 37.0, deposit_count: 3, withdrawal_count: 2 })

function setup(netDeposits = 13.18) {
  localStorage.setItem('zenith-projected-rate-basis', 'net_deposits')
  vi.mocked(useAccount).mockReturnValue({
    selectedAccount: { id: 1, name: 'Coinbase', type: 'cex', is_paper_trading: false },
  } as unknown as ReturnType<typeof useAccount>)
  vi.mocked(accountValueApi.getHistory).mockResolvedValue(HIST7 as never)
  vi.mocked(transfersApi.getSummary).mockResolvedValue(sum(netDeposits) as never)
  vi.mocked(transfersApi.getRecentSummary).mockResolvedValue({ last_30d_net_deposits_usd: 0 } as never)
  vi.mocked(botsApi.getAll).mockResolvedValue([{
    id: 101, name: 'Bot', is_active: true, account_id: 1, product_id: 'ETH-USD', strategy_type: 'grid', avg_daily_pnl_usd: DAILY,
  }] as never)
  vi.mocked(botsApi.getStats).mockResolvedValue({ open_positions: 0, max_concurrent_deals: 1, total_profit_quote: 0, quote_currency: 'USD' } as never)
  vi.mocked(positionsApi.getAll).mockResolvedValue([] as never)
  vi.mocked(authFetch).mockResolvedValue({ ok: true, json: () => Promise.resolve({ reserved_usd: 0, reserved_btc: 0 }) } as never)
}
const pct = (pnl: number, d: number) => `(+${((pnl / d) * 100).toFixed(2)}%)`
const comp = (days: number, v = 204.57) => v * (Math.pow(1 + DAILY / v, days) - 1)
const compOnBasis = (days: number, d: number) => d * (Math.pow(1 + DAILY / d, days) - 1)

describe('Dashboard projected rate basis (real-account fixture, chart range 7d)', () => {
  beforeEach(() => { vi.clearAllMocks(); localStorage.clear(); setup() })
  afterEach(() => { localStorage.clear() })

  test('Projected row shows numeric % for every column; compounded Daily shows $ and %', async () => {
    render(<Dashboard onNavigate={vi.fn()} />, { wrapper: createWrapper() })
    fireEvent.click(await screen.findByText('range-7d'))
    const d = 199.83848906100002 + 13.18
    for (const days of [7, 30, 365]) {
      expect(await screen.findByText(pct(DAILY * days, d), undefined, { timeout: 4000 })).toBeInTheDocument()
    }
    expect(transfersApi.getSummary).toHaveBeenCalledWith({ account_id: 1, start: '2026-09-28' })
    expect(screen.getAllByText(`+$${comp(1).toFixed(2)}`).length).toBeGreaterThan(1) // projected + compounded daily
    // Both rows divide by the selected basis now (T-compound-basis): daily cells coincide
    expect((await screen.findAllByText(pct(DAILY, d), undefined, { timeout: 4000 })).length).toBeGreaterThanOrEqual(2)
  }, 15000)

  test('REGRESSION (T-compound-basis): same-basis compounded % never below straight %', async () => {
    // Louis screenshot: account value (204.57) above the net-deposits basis
    // (193.48) inverted the rows — compounded divided by current value while
    // straight divided by the basis. Both rows must honor the selected basis.
    setup(-6.36)
    render(<Dashboard onNavigate={vi.fn()} />, { wrapper: createWrapper() })
    fireEvent.click(await screen.findByText('range-7d'))
    const d = 199.83848906100002 - 6.36
    for (const days of [7, 30, 365]) {
      expect(await screen.findByText(pct(compOnBasis(days, d), d), undefined, { timeout: 4000 })).toBeInTheDocument()
    }
    // Daily cells coincide on the same basis (compounding one day is identity)
    expect((await screen.findAllByText(pct(DAILY, d), undefined, { timeout: 4000 })).length).toBeGreaterThanOrEqual(2)
  }, 15000)

  test('Quarterly, 2-Year and 5-Year columns compute like the existing periods', async () => {
    render(<Dashboard onNavigate={vi.fn()} />, { wrapper: createWrapper() })
    fireEvent.click(await screen.findByText('range-7d'))
    const d = 199.83848906100002 + 13.18
    for (const days of [90, 730, 1825]) {
      // Straight row: daily PnL x days, as % of the basis
      expect(await screen.findByText(pct(DAILY * days, d), undefined, { timeout: 4000 })).toBeInTheDocument()
      // Compounded row: same basis, compounded over the same day counts
      expect(await screen.findByText(pct(compOnBasis(days, d), d), undefined, { timeout: 4000 })).toBeInTheDocument()
      expect(screen.getAllByText(`+$${compOnBasis(days, d).toFixed(2)}`).length).toBeGreaterThanOrEqual(1)
    }
    for (const label of ['Quarterly', '2-Year', '5-Year']) {
      expect(screen.getByRole('columnheader', { name: label })).toBeInTheDocument()
    }
  }, 15000)

  test('basis selects sit in a header line above the table, not inside it', async () => {
    render(<Dashboard onNavigate={vi.fn()} />, { wrapper: createWrapper() })
    fireEvent.click(await screen.findByText('range-7d'))
    const table = (await screen.findByText('Projected PnL')).closest('table')
    expect(table).not.toBeNull()
    const basisSelect = screen.getByTitle('Projection basis period')
    const rateSelect = screen.getByLabelText('Rate based on')
    expect(basisSelect.closest('table')).toBeNull()
    expect(rateSelect.closest('table')).toBeNull()
    // Both selects precede the table in document order (the header line above it)
    expect(basisSelect.compareDocumentPosition(table as Node) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(rateSelect.compareDocumentPosition(table as Node) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  }, 15000)

  test('switching chart range updates the basis', async () => {
    render(<Dashboard onNavigate={vi.fn()} />, { wrapper: createWrapper() })
    fireEvent.click(await screen.findByText('range-7d'))
    // Daily straight + compounded cells coincide on the same basis now
    expect((await screen.findAllByText(pct(DAILY, 199.83848906100002 + 13.18), undefined, { timeout: 4000 })).length).toBeGreaterThanOrEqual(2)
    vi.mocked(accountValueApi.getHistory).mockResolvedValue([{ ...HIST[0], date: '2026-09-01', timestamp: '2026-09-01T00:00:00', total_value_usd: 300 }] as never)
    fireEvent.click(screen.getByText('range-30d'))
    expect((await screen.findAllByText(pct(DAILY, 313.18), undefined, { timeout: 4000 })).length).toBeGreaterThanOrEqual(2)
  }, 15000)

  test('compounded follows the basis: dash when basis unavailable (T-compound-basis)', async () => {
    // Old v3.59.6 design showed compounded numbers here (current value known);
    // honoring the basis means dash, like the straight row — Louis's call.
    setup(-1000)
    render(<Dashboard onNavigate={vi.fn()} />, { wrapper: createWrapper() })
    fireEvent.click(await screen.findByText('range-7d'))
    const dashes = await screen.findAllByTitle(/Not computable: capital basis .*start value .*net transfers/, undefined, { timeout: 4000 })
    expect(dashes.length).toBe(14) // 7 straight + 7 compounded cells, one shared tooltip
  }, 15000)

  test('basis <= 0 still shows the explanatory dash', async () => {
    setup(-1000)
    render(<Dashboard onNavigate={vi.fn()} />, { wrapper: createWrapper() })
    fireEvent.click(await screen.findByText('range-7d'))
    const dashes = await screen.findAllByTitle(/Not computable: capital basis .*start value .*net transfers/, undefined, { timeout: 4000 })
    expect(dashes.length).toBeGreaterThan(0)
  }, 15000)

  test('start value positive with NEGATIVE in-window net transfers: basis 193.48, numeric %', async () => {
    setup(-6.36)
    render(<Dashboard onNavigate={vi.fn()} />, { wrapper: createWrapper() })
    fireEvent.click(await screen.findByText('range-7d'))
    const d = 199.83848906100002 - 6.36
    for (const days of [7, 30, 365]) {
      expect(await screen.findByText(pct(DAILY * days, d), undefined, { timeout: 4000 })).toBeInTheDocument()
    }
    expect((await screen.findAllByText(pct(DAILY, d), undefined, { timeout: 4000 })).length).toBeGreaterThanOrEqual(2)
  }, 15000)

  test('a zero-valued earliest snapshot is not used as the period start', async () => {
    setup(-6.36)
    vi.mocked(accountValueApi.getHistory).mockResolvedValue(
      [{ ...HIST[0], date: '2026-09-27', timestamp: '2026-09-27T00:00:00', total_value_usd: 0 }, ...HIST7] as never)
    render(<Dashboard onNavigate={vi.fn()} />, { wrapper: createWrapper() })
    fireEvent.click(await screen.findByText('range-7d'))
    expect((await screen.findAllByText(pct(DAILY, 199.83848906100002 - 6.36), undefined, { timeout: 4000 })).length).toBeGreaterThanOrEqual(2)
    expect(transfersApi.getSummary).toHaveBeenCalledWith({ account_id: 1, start: '2026-09-28' })
  }, 15000)
})
