/**
 * Tests for useAccountPortfolio — the single shared portfolio query.
 *
 * Portfolio data was previously fetched by three page-level queries with
 * mismatched keys/endpoints (Portfolio, Bots, Charts), tripling the API load.
 * This hook gives every consumer one cache entry per account (plus an
 * isolated 'live' flavor for the Portfolio page's force-fresh view).
 */

import { describe, test, expect, beforeEach, vi } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import React from 'react'

vi.mock('../services/api', () => ({
  authFetch: vi.fn(),
}))

import { authFetch } from '../services/api'
import { useAccountPortfolio } from './useAccountPortfolio'

const mockPortfolio = { total_btc_value: 2.5, total_usd_value: 150000, holdings: [] }

function createWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return React.createElement(QueryClientProvider, { client: queryClient }, children)
  }
}

function mockFetchOk() {
  vi.mocked(authFetch).mockResolvedValue({
    ok: true,
    json: async () => mockPortfolio,
  } as unknown as Response)
}

beforeEach(() => {
  vi.clearAllMocks()
  mockFetchOk()
})

describe('useAccountPortfolio', () => {
  test('fetches the account-scoped endpoint and returns data', async () => {
    const wrapper = createWrapper()
    const { result } = renderHook(() => useAccountPortfolio(7), { wrapper })

    await waitFor(() => expect(result.current.data).toEqual(mockPortfolio))
    expect(authFetch).toHaveBeenCalledWith('/api/accounts/7/portfolio')
  })

  test('two consumers share ONE fetch (deduplicated cache entry)', async () => {
    const wrapper = createWrapper()
    const first = renderHook(() => useAccountPortfolio(7), { wrapper })
    const second = renderHook(() => useAccountPortfolio(7), { wrapper })

    await waitFor(() => expect(first.result.current.data).toEqual(mockPortfolio))
    await waitFor(() => expect(second.result.current.data).toEqual(mockPortfolio))

    expect(vi.mocked(authFetch)).toHaveBeenCalledTimes(1)
  })

  test('live flavor forces fresh data and uses an isolated cache entry', async () => {
    const wrapper = createWrapper()
    const cached = renderHook(() => useAccountPortfolio(7), { wrapper })
    const live = renderHook(() => useAccountPortfolio(7, { live: true }), { wrapper })

    await waitFor(() => expect(cached.result.current.data).toEqual(mockPortfolio))
    await waitFor(() => expect(live.result.current.data).toEqual(mockPortfolio))

    const urls = vi.mocked(authFetch).mock.calls.map((c) => c[0])
    expect(urls).toContain('/api/accounts/7/portfolio')
    expect(urls).toContain('/api/accounts/7/portfolio?force_fresh=true')
    expect(urls).toHaveLength(2)
  })

  test('falls back to the default-account endpoint in legacy undefined mode', async () => {
    const wrapper = createWrapper()
    const { result } = renderHook(() => useAccountPortfolio(undefined), { wrapper })

    await waitFor(() => expect(result.current.data).toEqual(mockPortfolio))
    expect(authFetch).toHaveBeenCalledWith('/api/account/portfolio')
  })

  test('does not expose the previous account portfolio after an account switch', async () => {
    const portfolioB = { total_btc_value: 0.5, total_usd_value: 9000, holdings: [] }
    let resolveB!: (value: Response) => void
    const pendingB = new Promise<Response>((res) => {
      resolveB = res
    })
    vi.mocked(authFetch).mockImplementation(async (url: string) => {
      if (url === '/api/accounts/8/portfolio') return pendingB
      return {
        ok: true,
        json: async () => mockPortfolio,
      } as unknown as Response
    })

    const wrapper = createWrapper()
    const { result, rerender } = renderHook(
      ({ accountId }: { accountId: number }) => useAccountPortfolio(accountId),
      { wrapper, initialProps: { accountId: 7 } },
    )
    await waitFor(() => expect(result.current.data).toEqual(mockPortfolio))

    // While account 8's portfolio is in flight, account 7's must not render
    // as account 8's (cross-account contamination).
    rerender({ accountId: 8 })
    expect(result.current.data).toBeUndefined()

    resolveB({
      ok: true,
      json: async () => portfolioB,
    } as unknown as Response)
    await waitFor(() => expect(result.current.data).toEqual(portfolioB))
  })

  test('failed response surfaces as an error', async () => {
    vi.mocked(authFetch).mockResolvedValue({
      ok: false,
      json: async () => ({}),
    } as unknown as Response)

    const wrapper = createWrapper()
    const { result } = renderHook(() => useAccountPortfolio(7), { wrapper })

    await waitFor(() => expect(result.current.isError).toBe(true))
  })
})
