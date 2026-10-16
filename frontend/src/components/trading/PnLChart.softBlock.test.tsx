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
import { CustomTooltip, PnLChart } from './PnLChart'
import { softBlockReason } from './softBlock'

function reasonFor(productId: string, pnlUsd: number, rank: number) {
  return softBlockReason({ product_id: productId, pnl_usd: pnlUsd, rank, blocked: true }, 4, 30)
}

// Recent closes so the 30d ranking window includes the fixture data.
const RECENT_DAY = new Date(Date.now() - 5 * 86400_000).toISOString().slice(0, 10)
const RECENT_TS = new Date(Date.now() - 5 * 86400_000).toISOString().slice(0, 19)

function close(productId: string, profitUsd: number) {
  return {
    timestamp: RECENT_TS,
    date: RECENT_DAY,
    cumulative_pnl_usd: profitUsd,
    cumulative_pnl_btc: 0.0000008,
    profit_usd: profitUsd,
    profit_btc: 0.0000008,
    product_id: productId,
    bot_id: 41,
    bot_name: 'RSI OVERSOLD (USD)',
  }
}

const SOFT_BLOCK_OK = {
  account_id: 1,
  enabled: true,
  n: 2,
  window_days: 30,
  pairs: [
    { product_id: 'D-USD', pnl_usd: -120.5, rank: 1, blocked: true },
    { product_id: 'C-USD', pnl_usd: -50, rank: 2, blocked: true },
    { product_id: 'B-USD', pnl_usd: 10, rank: 3, blocked: false },
    { product_id: 'A-USD', pnl_usd: 100, rank: 4, blocked: false },
  ],
}

function mockHttp(softBlock = SOFT_BLOCK_OK) {
  vi.mocked(authFetch).mockImplementation(async (url: string) => {
    if (typeof url === 'string' && url.includes('by_pair=1')) {
      return { ok: true, json: async () => softBlock } as Response
    }
    if (typeof url === 'string' && url.includes('soft-block-config')) {
      return { ok: true, json: async () => ({ account_id: 1, enabled: true, n: 2 }) } as Response
    }
    return {
      ok: true,
      json: async () => ({
        summary: [close('A-USD', 100), close('B-USD', 10), close('C-USD', -50), close('D-USD', -120.5)],
        by_day: [],
        by_pair: [],
        active_trades: 0,
        most_profitable_bot: null,
      }),
    } as Response
  })
}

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

function mockPlotRect() {
  window.Element.prototype.getBoundingClientRect = vi.fn(() => ({
    x: 0, y: 0, left: 0, top: 0, right: 600, bottom: 300,
    width: 600, height: 300, toJSON: () => {},
  })) as unknown as DOMRect
}

describe('PnLChart soft-block losers', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    mockHttp()
    mockPlotRect()
  })

  test('blocked flags shade the worst bars, unblocked bars stay solid', async () => {
    const { container } = renderChart()
    fireEvent.click(await screen.findByRole('button', { name: 'PnL by pair' }))
    // USD-only display has no Legend (Legend suppresses bar layout in
    // jsdom); the single-Bar branch uses the same Cell shade wiring.
    fireEvent.click(await screen.findByRole('button', { name: 'USD' }))
    await waitFor(() => {
      // 2 blocked pairs x 1 bar each
      expect(container.querySelectorAll('path[fill-opacity="0.35"]').length).toBe(2)
    })
    // unblocked bars render without an opacity override
    expect(container.querySelectorAll('path.recharts-rectangle:not([fill-opacity])').length).toBe(2)
    // shade keeps the existing loss/profit fills (both blocked pairs lost)
    const dimmedFills = new Set(
      [...container.querySelectorAll('path[fill-opacity="0.35"]')].map((p) => p.getAttribute('fill')),
    )
    expect(dimmedFills).toEqual(new Set(['#ef4444']))
  })

  test('disabled config renders a static unshaded chart with no handle', async () => {
    mockHttp({ ...SOFT_BLOCK_OK, enabled: false, n: 0 })
    const { container } = renderChart()
    fireEvent.click(await screen.findByRole('button', { name: 'PnL by pair' }))
    await screen.findByRole('button', { name: 'PnL by pair' })
    await waitFor(() => {
      expect(container.querySelectorAll('path[fill-opacity]').length).toBe(0)
    })
    expect(screen.queryByTestId('soft-block-handle')).not.toBeInTheDocument()
  })

  test('tooltip shows the per-bar blocked reason', () => {
    render(
      <CustomTooltip
        active
        payload={[{ payload: {
          pair: 'D-USD',
          total_pnl_usd: -120.5,
          softBlocked: true,
          softBlockReason: reasonFor('D-USD', -120.5, 1),
        } }]}
        label="D-USD"
      />,
    )
    expect(screen.getByText(/#1 of 4/)).toBeInTheDocument()
    expect(screen.getByText(/new deals only/i)).toBeInTheDocument()
  })

  test('backend flags win over rank<=n: only the flagged bar shades', async () => {
    // n=2 would shade ranks 1-2 by rank math, but the backend flags only
    // rank 3 — the display follows the flags.
    mockHttp({
      ...SOFT_BLOCK_OK,
      n: 2,
      pairs: [
        { product_id: 'D-USD', pnl_usd: -120.5, rank: 1, blocked: false },
        { product_id: 'C-USD', pnl_usd: -50, rank: 2, blocked: false },
        { product_id: 'B-USD', pnl_usd: 10, rank: 3, blocked: true },
        { product_id: 'A-USD', pnl_usd: 100, rank: 4, blocked: false },
      ],
    })
    const { container } = renderChart()
    fireEvent.click(await screen.findByRole('button', { name: 'PnL by pair' }))
    fireEvent.click(await screen.findByRole('button', { name: 'USD' }))
    await waitFor(() => {
      expect(container.querySelectorAll('path[fill-opacity="0.35"]').length).toBe(1)
    })
  })

  test('entering by_pair while enabled forces the 30d window; shade is the rightmost region', async () => {
    const { container } = renderChart()
    fireEvent.click(await screen.findByRole('button', { name: 'PnL by pair' }))
    fireEvent.click(await screen.findByRole('button', { name: 'USD' }))
    const allPill = await screen.findByRole('button', { name: 'All' })
    await waitFor(() => {
      // Tab entry forced 30d: All is no longer the active range.
      expect(allPill.className).not.toMatch(/bg-emerald-500/)
    })
    // Best->worst order A,B,C,D; backend bottom-2 flags shade the
    // rightmost (worst) bars.
    await waitFor(() => {
      const bars = [...container.querySelectorAll('path.recharts-rectangle')]
      expect(bars.length).toBe(4)
      expect(bars.map((b) => b.getAttribute('fill-opacity'))).toEqual(
        [null, null, '0.35', '0.35'],
      )
    })
  })

  test('enabling forces 30d; leaving 30d hides shade+handle and shows the window note', async () => {
    mockHttp({ ...SOFT_BLOCK_OK, enabled: false, n: 0 })
    const { container } = renderChart()
    fireEvent.click(await screen.findByRole('button', { name: 'PnL by pair' }))
    const allPill = await screen.findByRole('button', { name: 'All' })
    expect(allPill.className).toMatch(/bg-emerald-500/)

    fireEvent.click(await screen.findByRole('button', { name: 'Soft-block' }))
    await waitFor(() => {
      expect(allPill.className).not.toMatch(/bg-emerald-500/)
    })
    expect(await screen.findByTestId('soft-block-handle')).toBeInTheDocument()
    expect(screen.queryByText(/reflects the 30d ranking/i)).not.toBeInTheDocument()

    fireEvent.click(allPill)
    await waitFor(() => {
      expect(screen.getByText(/reflects the 30d ranking/i)).toBeInTheDocument()
    })
    expect(screen.queryByTestId('soft-block-handle')).not.toBeInTheDocument()
    expect(container.querySelectorAll('path[fill-opacity]').length).toBe(0)
  })

  test('two-way binding: N input moves the handle', async () => {
    renderChart()
    fireEvent.click(await screen.findByRole('button', { name: 'PnL by pair' }))
    const input = await screen.findByLabelText(/soft-block N/i) as HTMLInputElement
    const handle = await screen.findByTestId('soft-block-handle')
    const before = handle.style.left
    fireEvent.change(input, { target: { value: '1' } })
    await waitFor(() => expect(handle.style.left).not.toBe(before))
  })

  test('two-way binding: drag updates N state, persist happens only on release', async () => {
    renderChart()
    fireEvent.click(await screen.findByRole('button', { name: 'PnL by pair' }))
    const handle = await screen.findByTestId('soft-block-handle')
    const input = await screen.findByLabelText(/soft-block N/i) as HTMLInputElement
    expect(input.value).toBe('2')

    const putCalls = () =>
      vi.mocked(authFetch).mock.calls.filter((c) => String(c[0]).includes('soft-block-config'))

    // far-left drag => N snaps to K=4 bars
    fireEvent.pointerDown(handle, { clientX: 300, pointerId: 1 })
    fireEvent.pointerMove(handle, { clientX: 20, pointerId: 1 })
    await waitFor(() => expect(input.value).toBe('4'))
    expect(putCalls().length).toBe(0)

    fireEvent.pointerUp(handle, { clientX: 20, pointerId: 1 })
    await waitFor(() => expect(putCalls().length).toBe(1))
    const [, opts] = putCalls()[0] as [string, RequestInit]
    expect(opts.method).toBe('PUT')
    expect(JSON.parse(String(opts.body))).toEqual({ enabled: true, n: 4 })
  })

  test('house index renders from the existing soft-block cache, no new fetch', async () => {
    const { container } = renderChart()
    fireEvent.click(await screen.findByRole('button', { name: 'PnL by pair' }))
    await screen.findByTestId('house-index')
    expect(screen.getByText(/2 of 4 green/)).toBeTruthy()
    expect(screen.getByText(/blocked cohort/)).toBeTruthy()
    // Only the page's own queries fire: pnl-timeseries + the by_pair=1
    // soft-block query. No new endpoint, no new polling interval.
    const urls = vi.mocked(authFetch).mock.calls.map((c) => String(c[0]))
    expect(urls.some((u) => u.includes('by_pair=1'))).toBe(true)
    expect(urls.every((u) => u.includes('pnl-timeseries') || u.includes('realized-pnl'))).toBe(true)
    expect(container.querySelector('[data-testid="house-index-sparkline"]')).not.toBeNull()
  })

  test('house index shows nothing when the by-pair payload is empty', async () => {
    mockHttp({ ...SOFT_BLOCK_OK, pairs: [] })
    renderChart()
    fireEvent.click(await screen.findByRole('button', { name: 'PnL by pair' }))
    await screen.findByRole('button', { name: 'PnL by pair' })
    await waitFor(() => {
      expect(vi.mocked(authFetch).mock.calls.some((c) => String(c[0]).includes('by_pair=1'))).toBe(true)
    })
    expect(screen.queryByTestId('house-index')).not.toBeInTheDocument()
  })
})
