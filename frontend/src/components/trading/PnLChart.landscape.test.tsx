import React from 'react'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest'

// Regression test for T-pnl-landscape: on a mobile device in landscape the
// "PnL by pair" bars could stay missing indefinitely — the chart region
// rendered EMPTY (no chart at all, not merely zero-size bars) with the tab
// active and no recovery path.
//
// Root cause: the by_day/by_pair charts only mount behind a ONE-SHOT
// double-requestAnimationFrame gate (`chartMounted` in PnLChart.tsx). When
// animation frames stall around mount (observed in a real browser engine at
// a landscape-mobile viewport: the tab active, region present with 0
// children, no recovery after 6s+), the gate never fires and the region
// stays empty forever — there is no fallback.
//
// This test strands that same gate while retaining real Recharts components
// and matchMedia/ResizeObserver. ResponsiveContainer gets fixed positive
// dimensions because jsdom has no layout engine; only frame scheduling is
// stranded:
// requestAnimationFrame is blocked so the double-rAF gate can never fire,
// exactly like the stalled-frames field condition. Network is stubbed at
// the existing authFetch API boundary (same as the other PnLChart suites);
// lightweight-charts is stubbed for the summary tab only (jsdom has no
// canvas), which the by-pair path never touches.

vi.mock('../../services/api', () => ({
  authFetch: vi.fn(),
}))

vi.mock('recharts', async (importOriginal) => {
  const actual = await importOriginal<typeof import('recharts')>()
  return {
    ...actual,
    ResponsiveContainer: ({ children }: { children: React.ReactElement }) => (
      <actual.ResponsiveContainer width={600} height={300}>{children}</actual.ResponsiveContainer>
    ),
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

function mockHttp() {
  vi.mocked(authFetch).mockImplementation(async (url: string) => {
    if (typeof url === 'string' && url.includes('by_pair=1')) {
      return {
        ok: true,
        json: async () => ({ account_id: 1, enabled: false, n: 0, window_days: 30, pairs: [] }),
      } as Response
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

describe('PnLChart landscape-mobile mount (T-pnl-landscape)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    mockHttp()
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  test('by-pair chart still mounts when animation frames stall (fallback)', async () => {
    // Stranded-frames field condition: the double-rAF gate can never fire.
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation(() => 0)
    renderChart()

    fireEvent.click(await screen.findByRole('button', { name: 'PnL by pair' }))
    const region = screen.getByTestId('pnl-chart-region')

    // The real Recharts BarChart must mount even with zero frames delivered.
    await waitFor(
      () => {
        expect(region.querySelector('svg.recharts-surface')).not.toBeNull()
      },
      { timeout: 3000 },
    )
    expect(region.childElementCount).toBeGreaterThan(0)
  })

  test('by-pair chart mounts promptly on the normal frame-driven path', async () => {
    // Control: with frames flowing, the chart mounts (passes before and
    // after the fix — guards that the fallback does not disturb the
    // normal portrait/desktop mount path).
    renderChart()

    fireEvent.click(await screen.findByRole('button', { name: 'PnL by pair' }))
    const region = screen.getByTestId('pnl-chart-region')

    await waitFor(
      () => {
        expect(region.querySelector('svg.recharts-surface')).not.toBeNull()
      },
      { timeout: 3000 },
    )
  })
})
