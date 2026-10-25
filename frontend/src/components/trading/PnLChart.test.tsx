import React from 'react'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, test, vi } from 'vitest'

vi.mock('../../services/api', () => ({
  authFetch: vi.fn(),
}))

vi.mock('recharts', async (importOriginal) => {
  const actual = await importOriginal<typeof import('recharts')>()
  return {
    ...actual,
    // jsdom has no layout; give charts a fixed size so recharts doesn't warn about 0x0
    ResponsiveContainer: ({ children }: { children: React.ReactElement }) =>
      React.cloneElement(children, { width: 600, height: 300 } as object),
  }
})

const setData = vi.fn()
const remove = vi.fn()
const fitContent = vi.fn()

vi.mock('lightweight-charts', () => ({
  ColorType: { Solid: 'Solid' },
  createChart: vi.fn(() => ({
    addLineSeries: vi.fn(() => ({ setData })),
    applyOptions: vi.fn(),
    remove,
    timeScale: vi.fn(() => ({ fitContent })),
  })),
}))

import { authFetch } from '../../services/api'
import { PnLChart } from './PnLChart'

function renderChart() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })

  return render(
    <QueryClientProvider client={queryClient}>
      <PnLChart accountId={1} />
    </QueryClientProvider>,
  )
}

describe('PnLChart layout', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(authFetch).mockResolvedValue({
      ok: true,
      json: async () => ({
        summary: [{
          timestamp: '2026-06-18T05:35:55',
          date: '2026-06-18',
          cumulative_pnl_usd: 0.05,
          cumulative_pnl_btc: 0.0000008,
          profit_usd: 0.05,
          profit_btc: 0.0000008,
          product_id: 'FORTH-USD',
          bot_id: 41,
          bot_name: 'RSI OVERSOLD (USD)',
        }],
        by_day: [{
          date: '2026-06-18',
          daily_pnl_usd: 0.05,
          daily_pnl_btc: 0.0000008,
          cumulative_pnl_usd: 0.05,
          cumulative_pnl_btc: 0.0000008,
        }],
        by_pair: [{
          pair: 'FORTH-USD',
          total_pnl_usd: 0.05,
          total_pnl_btc: 0.0000008,
        }],
        active_trades: 0,
        most_profitable_bot: null,
      }),
    } as Response)
  })

  test('keeps a fixed mobile height while restoring flexible desktop height', async () => {
    renderChart()

    await screen.findByRole('button', { name: 'Summary PnL' })
    const region = screen.getByTestId('pnl-chart-region')

    expect(region).toHaveClass('h-[300px]', 'min-h-[300px]', 'flex-none')
    expect(region).toHaveClass('lg:h-auto', 'lg:min-h-0', 'lg:flex-1')
    await waitFor(() => expect(setData).toHaveBeenCalled())
  })

  test('log scale toggle is shown on by-pair tab, defaults off, and persists', async () => {
    localStorage.clear()
    renderChart()
    fireEvent.click(await screen.findByRole('button', { name: 'PnL by pair' }))
    const toggle = await screen.findByRole('button', { name: 'Log scale' })
    expect(toggle).toHaveAttribute('aria-pressed', 'false')
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-pressed', 'true')
    expect(localStorage.getItem('zenith-bots-pnl-log-scale')).toBe('1')
  })

  test('BTC and USD PnL axes place zero on the same horizontal line', async () => {
    localStorage.clear()
    vi.mocked(authFetch).mockResolvedValue({
      ok: true,
      json: async () => ({
        summary: [
          {
            timestamp: '2026-06-18T05:35:55',
            date: '2026-06-18',
            cumulative_pnl_usd: 0.74,
            cumulative_pnl_btc: 0.0000002,
            profit_usd: 0.74,
            profit_btc: 0.0000002,
            product_id: 'AKT-USD',
            bot_id: 41,
            bot_name: 'USD bot',
          },
          {
            timestamp: '2026-06-18T05:35:55',
            date: '2026-06-18',
            cumulative_pnl_usd: -0.2,
            cumulative_pnl_btc: -0.000009,
            profit_usd: -0.2,
            profit_btc: -0.000009,
            product_id: 'DRIFT-USD',
            bot_id: 42,
            bot_name: 'BTC bot',
          },
        ],
        by_day: [],
        by_pair: [],
        active_trades: 0,
        most_profitable_bot: null,
      }),
    } as Response)

    const { container } = renderChart()
    fireEvent.click(await screen.findByRole('button', { name: 'PnL by pair' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Log scale' }))

    await waitFor(() => {
      const ticks = Array.from(container.querySelectorAll('.recharts-cartesian-axis-tick-value'))
      const btcZero = ticks
        .find((tick) => tick.textContent === '0.000000')
      const usdZero = ticks
        .find((tick) => tick.textContent === '$0')

      expect(btcZero).toBeDefined()
      expect(usdZero).toBeDefined()
      expect(btcZero?.getAttribute('y')).toBe(usdZero?.getAttribute('y'))
    })
  })
})
