import React from 'react'
import { render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { describe, expect, test, vi } from 'vitest'

vi.mock('../../services/api', () => ({
  authFetch: vi.fn(),
}))

import { authFetch } from '../../services/api'
import { measurePlotGeom } from './softBlock'
import { useSoftBlock } from './useSoftBlock'

const mockedFetch = vi.mocked(authFetch)

function mockRect(el: Element, left: number, width: number) {
  vi.spyOn(el, 'getBoundingClientRect').mockReturnValue({
    left, width, right: left + width, top: 0, bottom: 100, height: 100, x: left, y: 0,
    toJSON: () => ({}),
  } as DOMRect)
}

function softState() {
  return {
    ok: true,
    json: async () => ({
      account_id: 1, enabled: false, n: 0, window_days: 30, pairs: [],
    }),
  }
}

function Providers({ children }: { children: React.ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>
}

describe('measurePlotGeom scoping (jsdom-honest, rects mocked)', () => {
  test('queries the grid INSIDE the by-pair wrap, not a foreign document-wide grid', () => {
    const wrap = document.createElement('div')
    const inner = document.createElementNS('http://www.w3.org/2000/svg', 'g')
    inner.setAttribute('class', 'recharts-cartesian-grid')
    wrap.appendChild(inner)
    document.body.appendChild(wrap)
    // Foreign grid (e.g. the by-day chart): must never win.
    const foreign = document.createElementNS('http://www.w3.org/2000/svg', 'g')
    foreign.setAttribute('class', 'recharts-cartesian-grid')
    document.body.appendChild(foreign)
    try {
      mockRect(wrap, 10, 600)
      mockRect(inner, 90, 430)
      mockRect(foreign, 0, 5)
      expect(measurePlotGeom(wrap)).toEqual({ left: 80, width: 430 })
    } finally {
      wrap.remove()
      foreign.remove()
    }
  })

  test('null when unmeasurable: no grid, zero-width wrap, zero-width grid', () => {
    const wrap = document.createElement('div')
    document.body.appendChild(wrap)
    try {
      mockRect(wrap, 0, 600)
      expect(measurePlotGeom(wrap)).toBeNull()
      const grid = document.createElementNS('http://www.w3.org/2000/svg', 'g')
      grid.setAttribute('class', 'recharts-cartesian-grid')
      wrap.appendChild(grid)
      mockRect(grid, 80, 0)
      expect(measurePlotGeom(wrap)).toBeNull()
    } finally {
      wrap.remove()
    }
  })
})

describe('useSoftBlock re-measures after the chart lays out', () => {
  test('plotGeom engages when the grid appears after mount (recharts async layout)', async () => {
    mockedFetch.mockResolvedValue(softState() as unknown as Response)

    function Probe() {
      const sb = useSoftBlock(1, 4)
      return (
        <div ref={sb.plotWrapRef} data-testid="wrap">
          <span data-testid="geom">
            {sb.plotGeom ? `${sb.plotGeom.left},${sb.plotGeom.width}` : 'null'}
          </span>
        </div>
      )
    }
    render(<Providers><Probe /></Providers>)
    const wrap = screen.getByTestId('wrap')
    // Let the mount-time measure pass (immediate + setTimeout(0)) elapse
    // with no grid present, as in prod where ResponsiveContainer lays out
    // after the hook's first pass.
    await new Promise((r) => setTimeout(r, 50))
    expect(screen.getByTestId('geom').textContent).toBe('null')

    // Recharts inserts the SVG grid after ResponsiveContainer measures.
    mockRect(wrap, 10, 600)
    const grid = document.createElementNS('http://www.w3.org/2000/svg', 'g')
    grid.setAttribute('class', 'recharts-cartesian-grid')
    mockRect(grid, 90, 430)
    wrap.appendChild(grid)

    await waitFor(() => {
      expect(screen.getByTestId('geom').textContent).toBe('80,430')
    })
  })
})

/** Assign a node to a ref-shaped value: callback ref or ref object. */
function setRefLike(ref: unknown, node: HTMLDivElement | null) {
  if (typeof ref === 'function') (ref as (n: HTMLDivElement | null) => void)(node)
  else (ref as React.MutableRefObject<HTMLDivElement | null>).current = node
}

// The by-pair wrapper div mounts late (chartMounted deferral) and remounts
// on tab switches, with NO pairCount change. The measure effect must engage
// on every (re)mount — not just when pairCount changes — or plotGeom stays
// null/stale and the handle falls back to the axis-blind margin calc.
function RemountProbe({ show, gridLeft, gridWidth }: {
  show: boolean
  gridLeft: number
  gridWidth: number
}) {
  const sb = useSoftBlock(1, 4)
  const setRefs = React.useCallback((n: HTMLDivElement | null) => {
    setRefLike(sb.plotWrapRef, n)
    if (n) {
      mockRect(n, 10, 600)
      const g = n.querySelector('.recharts-cartesian-grid')
      if (g) mockRect(g, gridLeft, gridWidth)
    }
  }, [sb.plotWrapRef, gridLeft, gridWidth])
  return (
    <>
      {show && (
        <div ref={setRefs} data-testid="wrap">
          <svg><g className="recharts-cartesian-grid" /></svg>
        </div>
      )}
      <span data-testid="geom">
        {sb.plotGeom ? `${sb.plotGeom.left},${sb.plotGeom.width}` : 'null'}
      </span>
    </>
  )
}

function renderRemountProbe(props: { show: boolean; gridLeft: number; gridWidth: number }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  mockedFetch.mockResolvedValue(softState() as unknown as Response)
  return render(
    <QueryClientProvider client={client}>
      <RemountProbe {...props} />
    </QueryClientProvider>,
  )
}

describe('useSoftBlock measures across wrapper (re)mounts', () => {
  test('measures a wrapper that mounts AFTER the hook effect first ran (chartMounted deferral)', async () => {
    const r = renderRemountProbe({ show: false, gridLeft: 90, gridWidth: 430 })
    expect(screen.getByTestId('geom').textContent).toBe('null')
    r.rerender(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <RemountProbe show gridLeft={90} gridWidth={430} />
      </QueryClientProvider>,
    )
    await waitFor(() => {
      expect(screen.getByTestId('geom').textContent).toBe('80,430')
    })
  })

  test('re-measures when the wrapper remounts (tab switch swaps the node), keeping last geom meanwhile', async () => {
    const r = renderRemountProbe({ show: true, gridLeft: 90, gridWidth: 430 })
    await waitFor(() => {
      expect(screen.getByTestId('geom').textContent).toBe('80,430')
    })
    // New node, new layout: geom must follow the live node, not the detached one.
    r.rerender(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <RemountProbe show={false} gridLeft={90} gridWidth={430} />
      </QueryClientProvider>,
    )
    // Detached gap: last good geom is kept (marker stays placed, never hidden).
    expect(screen.getByTestId('geom').textContent).toBe('80,430')
    r.rerender(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <RemountProbe show gridLeft={150} gridWidth={300} />
      </QueryClientProvider>,
    )
    await waitFor(() => {
      expect(screen.getByTestId('geom').textContent).toBe('140,300')
    })
  })
})
