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
