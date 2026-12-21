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
    YAxis: (props: Record<string, unknown>) => {
      const axis = props as {
        yAxisId?: string
        domain?: unknown
        ticks?: number[]
        tickFormatter?: (value: number) => string
      }
      const labels = (axis.ticks ?? []).map((tick) => axis.tickFormatter?.(tick) ?? String(tick))
      return React.createElement(
        React.Fragment,
        null,
        React.createElement('output', {
          'data-testid': `axis-${axis.yAxisId ?? 'default'}`,
          'data-domain': JSON.stringify(axis.domain),
          'data-labels': JSON.stringify(labels),
        }),
        React.createElement(actual.YAxis as React.ComponentType<Record<string, unknown>>, props),
      )
    },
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

  test('prefers backend range_stats over the client-side summary computation', async () => {
    localStorage.clear()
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
        by_day: [],
        by_pair: [],
        active_trades: 0,
        most_profitable_bot: null,
        // Deliberately different from anything the summary rows sum to:
        // the stat cards must show the backend aggregate verbatim.
        range_stats: {
          range: '30d',
          total_pnl_usd: 999.5,
          total_pnl_btc: 0.01,
          closed_trades: 42,
          by_pair: [{ pair: 'FORTH-USD', total_pnl_usd: 999.5, total_pnl_btc: 0.01 }],
          most_profitable_bot: { bot_id: 41, bot_name: 'RSI OVERSOLD (USD)', total_pnl_usd: 999.5, total_pnl_btc: 0.01 },
        },
      }),
    } as Response)

    renderChart()

    // 999.50 shows in the total, best-pair, and most-profitable-bot cards —
    // none of which the summary rows (0.05) could produce.
    expect((await screen.findAllByText(/999\.50/)).length).toBeGreaterThanOrEqual(2)
    expect(screen.getByText('42')).toBeInTheDocument()
    // The request carries the selected range for the backend aggregate.
    expect(vi.mocked(authFetch).mock.calls[0][0]).toContain('range_key=')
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
            cumulative_pnl_usd: 80,
            cumulative_pnl_btc: 0.002,
            profit_usd: 80,
            profit_btc: 0.002,
            product_id: 'AKT-USD',
            bot_id: 41,
            bot_name: 'USD bot',
          },
          {
            timestamp: '2026-06-18T05:35:55',
            date: '2026-06-18',
            cumulative_pnl_usd: -80,
            cumulative_pnl_btc: -0.002,
            profit_usd: -80,
            profit_btc: -0.002,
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
    await waitFor(() => {
      const ticks = Array.from(container.querySelectorAll('.recharts-cartesian-axis-tick-value'))
      const btcZero = ticks
        .find((tick) => tick.textContent === '0.000000')
      const usdZero = ticks
        .find((tick) => tick.textContent === '$0')

      expect(btcZero).toBeDefined()
      expect(usdZero).toBeDefined()
      expect(btcZero?.getAttribute('y')).toBe(usdZero?.getAttribute('y'))
      const btcAxis = screen.getByTestId('axis-left')
      const usdAxis = screen.getByTestId('axis-right')
      expect(JSON.parse(btcAxis.getAttribute('data-domain') ?? 'null')).toEqual([-1, 1])
      expect(JSON.parse(usdAxis.getAttribute('data-domain') ?? 'null')).toEqual([-1, 1])
      expect(JSON.parse(btcAxis.getAttribute('data-labels') ?? '[]')).toContain('0.001000')
      expect(JSON.parse(usdAxis.getAttribute('data-labels') ?? '[]')).toContain('$40')
    })
  })

  test('log scale keeps both normalized currency axes aligned and formats inverse ticks', async () => {
    localStorage.clear()
    vi.mocked(authFetch).mockResolvedValue({
      ok: true,
      json: async () => ({
        summary: [
          {
            timestamp: '2026-06-18T05:35:55',
            date: '2026-06-18',
            cumulative_pnl_usd: 80,
            cumulative_pnl_btc: 0.002,
            profit_usd: 80,
            profit_btc: 0.002,
            product_id: 'AKT-USD',
            bot_id: 41,
            bot_name: 'USD bot',
          },
          {
            timestamp: '2026-06-18T05:35:55',
            date: '2026-06-18',
            cumulative_pnl_usd: -80,
            cumulative_pnl_btc: -0.002,
            profit_usd: -80,
            profit_btc: -0.002,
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

    renderChart()
    fireEvent.click(await screen.findByRole('button', { name: 'PnL by pair' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Log scale' }))

    await waitFor(() => {
      const btcAxis = screen.getByTestId('axis-left')
      const usdAxis = screen.getByTestId('axis-right')
      expect(JSON.parse(btcAxis.getAttribute('data-domain') ?? 'null')).toEqual([-1, 1])
      expect(JSON.parse(usdAxis.getAttribute('data-domain') ?? 'null')).toEqual([-1, 1])
      const btcLabels = JSON.parse(btcAxis.getAttribute('data-labels') ?? '[]') as string[]
      const usdLabels = JSON.parse(usdAxis.getAttribute('data-labels') ?? '[]') as string[]
      expect(btcLabels).toEqual(['-0.002000', '-0.000044', '0.000000', '0.000044', '0.002000'])
      expect(usdLabels).toEqual(['$-80', '$-8', '$0', '$8', '$80'])
    })
  })
})
