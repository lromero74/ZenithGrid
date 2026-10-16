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
