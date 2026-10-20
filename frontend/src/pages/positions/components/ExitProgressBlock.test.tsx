import { describe, test, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ExitProgressBlock } from './ExitProgressBlock'
import { buildExitProgressLabel } from './exitProgressLabel'
import { positionsApi, type ExitProgress } from '../../../services/api'
import type { Position, Trade } from '../../../types'

vi.mock('../../../services/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../services/api')>()
  return {
    ...actual,
    positionsApi: {
      ...actual.positionsApi,
      getTrades: vi.fn(),
    },
  }
})

const progress: ExitProgress = {
  sold_base: 1234,
  chunks: 3,
  avg_price: 0.351,
  remaining_base: 15151,
  started_at: '2026-01-01T12:00:00',
  last_chunk_at: '2026-01-01T14:00:00',
}

const position = {
  id: 7,
  product_id: 'AVT-USD',
} as Position

const chunkTrades = [
  {
    id: 11,
    position_id: 7,
    timestamp: '2026-01-01T13:00:00',
    side: 'sell',
    quote_amount: 140.4,
    base_amount: 400,
    price: 0.351,
    trade_type: 'partial_sell',
    order_id: null,
  },
  {
    id: 12,
    position_id: 7,
    timestamp: '2026-01-01T14:00:00',
    side: 'sell',
    quote_amount: 292.68,
    base_amount: 834,
    price: 0.351,
    trade_type: 'partial_sell',
    order_id: null,
  },
  {
    id: 13,
    position_id: 7,
    timestamp: '2026-01-01T12:30:00',
    side: 'buy',
    quote_amount: 100,
    base_amount: 100,
    price: 1,
    trade_type: 'initial',
    order_id: null,
  },
] as Trade[]

function renderBlock(props: { trades?: Trade[] } = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <ExitProgressBlock position={position} progress={progress} trades={props.trades} />
    </QueryClientProvider>,
  )
}

describe('buildExitProgressLabel', () => {
  test('matches the 3Commas-style sold/chunks/avg shape', () => {
    expect(buildExitProgressLabel(progress, 'AVT-USD')).toBe(
      '1,234 of 16,385 AVT sold (7.5%) - 3 chunks - avg $0.351',
    )
  })

  test('singular chunk and zero-total guard', () => {
    const single: ExitProgress = { ...progress, sold_base: 10, remaining_base: 90, chunks: 1 }
    expect(buildExitProgressLabel(single, 'AVT-USD')).toContain('1 chunk -')
    expect(buildExitProgressLabel({ ...progress, sold_base: 0, remaining_base: 0 }, 'AVT-USD'))
      .toContain('(0.0%)')
  })
})

const ladderOnly: ExitProgress = {
  sold_base: 0,
  chunks: 0,
  avg_price: 0,
  remaining_base: 300,
  started_at: '2026-01-01T12:00:00',
  last_chunk_at: '2026-01-01T12:00:00',
  ladder_steps: [
    { price: 1.005, base_size: 100, filled_base: 100, status: 'filled' },
    { price: 1.01, base_size: 100, filled_base: 0, status: 'placed' },
    { price: 1.015, base_size: 100, filled_base: 0, status: 'cancelled' },
  ],
}

function renderWith(p: ExitProgress) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <ExitProgressBlock position={position} progress={p} />
    </QueryClientProvider>,
  )
}

describe('ExitProgressBlock limit steps', () => {
  test('renders the Limit steps table with price, qty and status', () => {
    renderWith(ladderOnly)
    expect(screen.getByText('Sale in progress')).toBeTruthy()
    expect(screen.getByText('Limit steps')).toBeTruthy()
    expect(screen.getByText('Placed')).toBeTruthy()
    expect(screen.getByText('Filled')).toBeTruthy()
    expect(screen.getByText('Cancelled')).toBeTruthy()
    expect(screen.getAllByText(/\(33%\)/)).toHaveLength(3)
    expect(screen.getByText('Price')).toBeTruthy()
    expect(screen.getByText('Qty')).toBeTruthy()
  })

  test('ladder-only progress labels resting steps and hides the chunks expander', () => {
    renderWith(ladderOnly)
    expect(screen.getByText('300 AVT on resting limit steps - waiting for fills')).toBeTruthy()
    expect(screen.queryByRole('button', { name: /chunks/ })).toBeNull()
  })

  test('no Limit steps table when the position has no ladder', () => {
    renderBlock({ trades: chunkTrades })
    expect(screen.queryByText('Limit steps')).toBeNull()
  })

  test('chunks and ladder steps render together', () => {
    renderWith({ ...progress, ladder_steps: ladderOnly.ladder_steps })
    expect(screen.getByText('Limit steps')).toBeTruthy()
    expect(screen.getByRole('button', { name: /View chunks \(3\)/ })).toBeTruthy()
  })
})

describe('ExitProgressBlock', () => {
  beforeEach(() => {
    vi.mocked(positionsApi.getTrades).mockReset()
  })

  test('badge, label and progress bar render', () => {
    renderBlock({ trades: chunkTrades })
    expect(screen.getByText('Sale in progress')).toBeTruthy()
    expect(screen.getByText('1,234 of 16,385 AVT sold (7.5%) - 3 chunks - avg $0.351')).toBeTruthy()
    const bar = screen.getByRole('progressbar')
    expect(bar.getAttribute('aria-valuenow')).toBe('7.5')
  })

  test('expander lists partial-sell chunks, newest last, buys excluded', async () => {
    renderBlock({ trades: chunkTrades })
    fireEvent.click(screen.getByRole('button', { name: /View chunks \(3\)/ }))
    await waitFor(() => expect(screen.getByText('400.000000 AVT')).toBeTruthy())
    expect(screen.getByText('834.000000 AVT')).toBeTruthy()
    expect(screen.queryByText('100.000000 AVT')).toBeNull()
    expect(positionsApi.getTrades).not.toHaveBeenCalled()
  })

  test('expander lazy-loads trades when none are provided', async () => {
    vi.mocked(positionsApi.getTrades).mockResolvedValue(chunkTrades)
    renderBlock()
    fireEvent.click(screen.getByRole('button', { name: /View chunks \(3\)/ }))
    await waitFor(() => expect(positionsApi.getTrades).toHaveBeenCalledWith(7))
    await waitFor(() => expect(screen.getByText('400.000000 AVT')).toBeTruthy())
  })
})
