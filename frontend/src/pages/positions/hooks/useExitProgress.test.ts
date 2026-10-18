import { describe, test, expect, vi, beforeEach } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createElement } from 'react'
import type { ReactNode } from 'react'
import { positionsApi } from '../../../services/api'
import { useExitProgress, EXIT_PROGRESS_REFETCH_INTERVAL_MS } from './useExitProgress'

vi.mock('../../../services/api', () => ({
  positionsApi: {
    getExitProgress: vi.fn().mockResolvedValue({}),
  },
}))

function makeWrapper(queryClient: QueryClient) {
  return ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client: queryClient }, children)
}

describe('useExitProgress', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(positionsApi.getExitProgress).mockResolvedValue({})
  })

  test('returns progress keyed by position id', async () => {
    vi.mocked(positionsApi.getExitProgress).mockResolvedValue({
      7: {
        sold_base: 10,
        chunks: 1,
        avg_price: 2,
        remaining_base: 90,
        started_at: '2026-01-01T12:00:00',
        last_chunk_at: '2026-01-01T13:00:00',
      },
    })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
    const { result } = renderHook(
      () => useExitProgress({ selectedAccountId: 42 }),
      { wrapper: makeWrapper(qc) },
    )
    await waitFor(() => {
      expect(result.current.exitProgressByPosition[7]?.chunks).toBe(1)
    })
    expect(positionsApi.getExitProgress).toHaveBeenCalledWith(42)
  })

  test('does not fetch while account selection is loading', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
    renderHook(
      () => useExitProgress({ selectedAccountId: null }),
      { wrapper: makeWrapper(qc) },
    )
    await Promise.resolve()
    expect(positionsApi.getExitProgress).not.toHaveBeenCalled()
  })

  test('polls on a 30s loop without background refetch', () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
    renderHook(
      () => useExitProgress({ selectedAccountId: 42 }),
      { wrapper: makeWrapper(qc) },
    )
    const query = qc.getQueryCache().find({ queryKey: ['positions-exit-progress', 42] })
    const options = query?.observers[0]?.options as {
      refetchInterval?: unknown
      refetchIntervalInBackground?: unknown
      refetchOnWindowFocus?: unknown
    }
    expect(options.refetchInterval).toBe(EXIT_PROGRESS_REFETCH_INTERVAL_MS)
    expect(options.refetchInterval).toBe(30000)
    expect(options.refetchIntervalInBackground).toBe(false)
    expect(options.refetchOnWindowFocus).toBe(false)
  })
})
