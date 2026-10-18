import { describe, test, expect, vi, beforeEach } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createElement } from 'react'
import type { ReactNode } from 'react'
import { positionsApi } from '../../../services/api'
import { useBlacklistedPositions, BLACKLISTED_POSITIONS_REFETCH_INTERVAL_MS } from './useBlacklistedPositions'

vi.mock('../../../services/api', () => ({
  positionsApi: {
    getBlacklistedByAccount: vi.fn().mockResolvedValue({ position_ids: [] }),
  },
}))

function makeWrapper(queryClient: QueryClient) {
  return ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client: queryClient }, children)
}

describe('useBlacklistedPositions', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(positionsApi.getBlacklistedByAccount).mockResolvedValue({ position_ids: [] })
  })

  test('returns blacklisted ids as a Set', async () => {
    vi.mocked(positionsApi.getBlacklistedByAccount).mockResolvedValue({ position_ids: [7, 9] })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
    const { result } = renderHook(
      () => useBlacklistedPositions({ selectedAccountId: 42 }),
      { wrapper: makeWrapper(qc) },
    )
    await waitFor(() => {
      expect(result.current.blacklistedPositionIds.has(7)).toBe(true)
    })
    expect(result.current.blacklistedPositionIds.has(9)).toBe(true)
    expect(result.current.blacklistedPositionIds.has(8)).toBe(false)
    expect(positionsApi.getBlacklistedByAccount).toHaveBeenCalledWith(42)
  })

  test('does not fetch while account selection is loading', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
    renderHook(
      () => useBlacklistedPositions({ selectedAccountId: null }),
      { wrapper: makeWrapper(qc) },
    )
    await Promise.resolve()
    expect(positionsApi.getBlacklistedByAccount).not.toHaveBeenCalled()
  })

  test('polls on a 60s loop without background refetch', () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
    renderHook(
      () => useBlacklistedPositions({ selectedAccountId: 42 }),
      { wrapper: makeWrapper(qc) },
    )
    const query = qc.getQueryCache().find({ queryKey: ['positions-blacklisted', 42] })
    const options = query?.observers[0]?.options as {
      refetchInterval?: unknown
      refetchIntervalInBackground?: unknown
      refetchOnWindowFocus?: unknown
    }
    expect(options.refetchInterval).toBe(BLACKLISTED_POSITIONS_REFETCH_INTERVAL_MS)
    expect(options.refetchInterval).toBe(60000)
    expect(options.refetchIntervalInBackground).toBe(false)
    expect(options.refetchOnWindowFocus).toBe(false)
  })
})
