import React from 'react'
import { render, screen } from '@testing-library/react'
import { describe, expect, test, vi } from 'vitest'
import { SoftBlockHandle } from './SoftBlockOverlay'
import { nToHandleFrac, type SoftBlockPlotGeom } from './softBlock'
import type { SoftBlockController } from './useSoftBlock'

// Prod geometry behind the v3.62.21 screenshot: by-pair BarChart in a 600px
// wrapper, margin {left:20,right:30}, plus recharts' own YAxis widths
// (~60px left, ~60px right in both-mode) that the margin constants ignore.
// True plot area = [80, 510].
const WRAP_W = 600
const TRUE_PLOT: SoftBlockPlotGeom = { left: 80, width: 430 }
const PLOT_MIN = TRUE_PLOT.left
const PLOT_MAX = TRUE_PLOT.left + TRUE_PLOT.width

function stubSb(n: number, k: number): SoftBlockController {
  const noop = vi.fn()
  return {
    effectiveEnabled: true,
    effectiveN: n,
    softPairs: [],
    handleFrac: nToHandleFrac(n, k),
    plotGeom: { ...TRUE_PLOT },
    handleRef: React.createRef(),
    dragging: false,
    prefersReducedMotion: true,
    onHandlePointerDown: noop,
    onHandlePointerMove: noop,
    endHandleDrag: noop,
    onHandleKeyDown: noop,
  } as unknown as SoftBlockController
}

/** Resolve the handle's style.left to px against a wrapper width. */
function leftPx(el: HTMLElement, wrapW: number): number {
  const v = el.style.left.trim()
  const px = v.match(/^([\d.]+)px$/)
  if (px) return parseFloat(px[1])
  const calc = v.match(/^calc\(([\d.]+)px \+ ([\d.]+) \* \(100% - ([\d.]+)px\)\)$/)
  if (!calc) throw new Error(`unresolvable left: ${v}`)
  return parseFloat(calc[1]) + parseFloat(calc[2]) * (wrapW - parseFloat(calc[3]))
}

describe('SoftBlockHandle placement vs true recharts plot geometry', () => {
  test('N=0 (drag-to-start affordance) lands on the plot right edge, not outside it', () => {
    render(<SoftBlockHandle sb={stubSb(0, 4)} pairCount={4} />)
    const handle = screen.getByTestId('soft-block-handle')
    const x = leftPx(handle, WRAP_W)
    expect(x).toBeGreaterThanOrEqual(PLOT_MIN)
    expect(x).toBeLessThanOrEqual(PLOT_MAX)
    expect(x).toBe(PLOT_MAX)
  })

  test('N=K lands on the plot left edge, not outside it', () => {
    render(<SoftBlockHandle sb={stubSb(4, 4)} pairCount={4} />)
    const handle = screen.getByTestId('soft-block-handle')
    const x = leftPx(handle, WRAP_W)
    expect(x).toBeGreaterThanOrEqual(PLOT_MIN)
    expect(x).toBeLessThanOrEqual(PLOT_MAX)
    expect(x).toBe(PLOT_MIN)
  })

  test('N=2 of K=4 sits exactly on the boundary between bar 1 and bar 2', () => {
    render(<SoftBlockHandle sb={stubSb(2, 4)} pairCount={4} />)
    const handle = screen.getByTestId('soft-block-handle')
    expect(leftPx(handle, WRAP_W)).toBe(TRUE_PLOT.left + (0.5 * TRUE_PLOT.width))
  })

  test('N=0 keeps the drag-left affordance title', () => {
    render(<SoftBlockHandle sb={stubSb(0, 4)} pairCount={4} />)
    expect(screen.getByTestId('soft-block-handle').getAttribute('title')).toMatch(/drag left/i)
  })
})

function stubSbNullGeom(n: number, k: number): SoftBlockController {
  const sb = stubSb(n, k)
  return { ...sb, plotGeom: null }
}

describe('SoftBlockHandle unmeasurable fallback (plotGeom null)', () => {
  test('never hides the marker: slider renders with the margin fallback', () => {
    const { unmount } = render(<SoftBlockHandle sb={stubSbNullGeom(6, 110)} pairCount={110} />)
    const handle = screen.getByTestId('soft-block-handle')
    expect(handle.getAttribute('role')).toBe('slider')
    const x = leftPx(handle, 1200)
    expect(x).toBeGreaterThanOrEqual(0)
    expect(x).toBeLessThanOrEqual(1200)
    unmount()
  })

  test('fallback stays wrapper-bounded across the full N range (never off-chart)', () => {
    for (const n of [0, 3, 6, 55, 109, 110]) {
      const { unmount } = render(<SoftBlockHandle sb={stubSbNullGeom(n, 110)} pairCount={110} />)
      const x = leftPx(screen.getByTestId('soft-block-handle'), 1200)
      expect(x).toBeGreaterThanOrEqual(0)
      expect(x).toBeLessThanOrEqual(1200)
      unmount()
    }
  })

  // The static fallback cannot see recharts YAxis widths (layout-internal
  // until the grid renders), so against modeled both-mode axes (~60px each
  // side in a 1200px wrapper) it stays within one axis width of the true
  // plot position — an honest approximation, never a misplacement.
  test('fallback given modeled axis widths stays within one axis width of true plot', () => {
    const trueLeft = 80
    const trueWidth = 1200 - 80 - 90
    for (const n of [0, 6, 55, 110]) {
      const frac = nToHandleFrac(n, 110)
      const { unmount } = render(<SoftBlockHandle sb={stubSbNullGeom(n, 110)} pairCount={110} />)
      const x = leftPx(screen.getByTestId('soft-block-handle'), 1200)
      expect(Math.abs(x - (trueLeft + frac * trueWidth))).toBeLessThanOrEqual(60.001)
      unmount()
    }
  })
})
