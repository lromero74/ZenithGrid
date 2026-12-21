import { describe, test, expect, vi, beforeEach } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createElement } from 'react'
import type { ReactNode } from 'react'
import { systemApi } from '../services/api'
import { useMaintenanceWindow } from './useMaintenanceWindow'

vi.mock('../services/api', () => ({
  systemApi: {
    getMaintenanceWindow: vi.fn().mockResolvedValue({ active: false, started_at: null }),
  },
}))

function makeWrapper(queryClient: QueryClient) {
  return ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client: queryClient }, children)
}

describe('useMaintenanceWindow', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(systemApi.getMaintenanceWindow).mockResolvedValue({ active: false, started_at: null })
  })

  test('reports inactive until the status arrives', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
    const { result } = renderHook(() => useMaintenanceWindow(), { wrapper: makeWrapper(qc) })

    expect(result.current).toEqual({ active: false, startedAt: null })
    await waitFor(() => expect(systemApi.getMaintenanceWindow).toHaveBeenCalledOnce())
    expect(result.current).toEqual({ active: false, startedAt: null })
  })

  test('surfaces an active episode with its start', async () => {
    vi.mocked(systemApi.getMaintenanceWindow).mockResolvedValue({
      active: true,
      started_at: '2026-12-19T15:00:00+00:00',
    })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
    const { result } = renderHook(() => useMaintenanceWindow(), { wrapper: makeWrapper(qc) })

    await waitFor(() => expect(result.current.active).toBe(true))
    expect(result.current.startedAt).toBe('2026-12-19T15:00:00+00:00')
  })
})
