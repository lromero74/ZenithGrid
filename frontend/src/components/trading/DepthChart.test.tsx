/**
 * Tests for DepthChart (limit-close price picker).
 *
 * Regression coverage for the cross-product stale-book bug: the order book
 * was never cleared on product change, fetches had no generation/abort
 * guard, and the 3s poll had no in-flight guard — so a stale book from the
 * previous product could render (and be clicked into a limit order) and
 * out-of-order responses could overwrite newer ones.
 */

import { describe, test, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, render, screen } from '@testing-library/react'

vi.mock('../../services/api', () => ({
  api: { get: vi.fn() },
}))

import { api } from '../../services/api'
import { DepthChart } from './DepthChart'
import { formatPriceForQuote } from '../positions/positionUtils'

const BOOK_A = { bids: [[100, 1], [99, 2]], asks: [[101, 1], [102, 2]] }
const BOOK_B = { bids: [[200, 1], [199, 2]], asks: [[201, 1], [202, 2]] }

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (err: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

const fmt = (n: number) => formatPriceForQuote(n, 'USD')

beforeEach(() => {
  vi.clearAllMocks()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('DepthChart', () => {
  test('clears the previous product book on product change until the new book lands', async () => {
    const bookB = deferred<{ data: typeof BOOK_B }>()
    vi.mocked(api.get)
      .mockResolvedValueOnce({ data: BOOK_A })
      .mockReturnValueOnce(bookB.promise as never)

    const { rerender } = render(<DepthChart productId="BTC-USD" quoteCurrency="USD" />)

    expect(await screen.findByText(fmt(100))).toBeInTheDocument()

    rerender(<DepthChart productId="ETH-USD" quoteCurrency="USD" />)

    // The BTC book must not stay on screen (or clickable) under ETH.
    expect(screen.queryByText(fmt(100))).not.toBeInTheDocument()
    expect(screen.queryByText(fmt(101))).not.toBeInTheDocument()

    await act(async () => {
      bookB.resolve({ data: BOOK_B })
    })
    expect(await screen.findByText(fmt(200))).toBeInTheDocument()
  })

  test('drops an out-of-order response from the previous product', async () => {
    const bookA = deferred<{ data: typeof BOOK_A }>()
    vi.mocked(api.get)
      .mockReturnValueOnce(bookA.promise as never)
      .mockResolvedValueOnce({ data: BOOK_B })

    const { rerender } = render(<DepthChart productId="BTC-USD" quoteCurrency="USD" />)
    rerender(<DepthChart productId="ETH-USD" quoteCurrency="USD" />)

    expect(await screen.findByText(fmt(200))).toBeInTheDocument()

    // The stale BTC fetch resolves late; its book must never appear.
    await act(async () => {
      bookA.resolve({ data: BOOK_A })
    })
    expect(screen.queryByText(fmt(100))).not.toBeInTheDocument()
    expect(screen.getByText(fmt(200))).toBeInTheDocument()
  })

  test('does not overlap polls while a fetch is in flight', async () => {
    vi.useFakeTimers()
    const slow = deferred<{ data: typeof BOOK_A }>()
    vi.mocked(api.get).mockReturnValue(slow.promise as never)

    render(<DepthChart productId="BTC-USD" quoteCurrency="USD" />)
    expect(vi.mocked(api.get)).toHaveBeenCalledTimes(1)

    // Two poll ticks fire while the first fetch is still in flight.
    await act(async () => {
      vi.advanceTimersByTime(6000)
    })
    expect(vi.mocked(api.get)).toHaveBeenCalledTimes(1)

    await act(async () => {
      slow.resolve({ data: BOOK_A })
    })
    await act(async () => {
      vi.advanceTimersByTime(3000)
    })
    expect(vi.mocked(api.get)).toHaveBeenCalledTimes(2)
  })
})
