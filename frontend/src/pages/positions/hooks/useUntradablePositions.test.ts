import { describe, test, expect, vi, beforeEach } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createElement } from 'react'
import type { ReactNode } from 'react'
import { positionsApi } from '../../../services/api'
import { useUntradablePositions } from './useUntradablePositions'

vi.mock('../../../services/api', () => ({
  positionsApi: {
    getUntradablePositions: vi.fn().mockResolvedValue([]),
  },
}))

function makeWrapper(queryClient: QueryClient) {
  return ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client: queryClient }, children)
}

describe('useUntradablePositions', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(positionsApi.getUntradablePositions).mockResolvedValue([])
  })

  test('returns API flags by position id', async () => {
    vi.mocked(positionsApi.getUntradablePositions).mockResolvedValue([
      { position_id: 7, product_id: 'GRT-BTC', reason: 'Coinbase no longer lists GRT-BTC.', kind: 'dead' },
    ])
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
    const { result } = renderHook(
      () => useUntradablePositions({ hasOpenPositions: true }),
      { wrapper: makeWrapper(qc) },
    )

    await waitFor(() => expect(result.current.untradablePositionsById.has(7)).toBe(true))
    expect(result.current.untradablePositionsById.get(7)).toEqual({
      position_id: 7,
      product_id: 'GRT-BTC',
      reason: 'Coinbase no longer lists GRT-BTC.',
      kind: 'dead',
    })
    expect(positionsApi.getUntradablePositions).toHaveBeenCalledOnce()
  })

  test('matches active and idle positions polling cadence', () => {
    const activeClient = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
    const idleClient = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
    renderHook(() => useUntradablePositions({ hasOpenPositions: true }), { wrapper: makeWrapper(activeClient) })
    renderHook(() => useUntradablePositions({ hasOpenPositions: false }), { wrapper: makeWrapper(idleClient) })
    const active = activeClient.getQueryCache().find({ queryKey: ['positions-untradable'] })
    const idle = idleClient.getQueryCache().find({ queryKey: ['positions-untradable'] })
    expect(active?.observers[0]?.options.refetchInterval).toBe(10000)
    expect(idle?.observers[0]?.options.refetchInterval).toBe(30000)
  })
})
