import { describe, test, expect, afterEach, beforeEach, vi } from 'vitest'
import { render, screen, cleanup } from '@testing-library/react'
import { PriceBar } from './PriceBar'

const putImageData = vi.fn()

const makePosition = (extra: object = {}) =>
  ({
    average_buy_price: 100,
    safety_orders_deployed: 0,
    direction: 'long',
    product_id: 'BASED1-USD',
    strategy_config_snapshot: {},
    tp_min_profit_price: 102.5,
    ...extra,
  }) as never

const strategyConfig = {
  max_safety_orders: 4,
  price_deviation: 2.5,
  safety_order_step_scale: 1.0,
  take_profit_percentage: 2,
}

const props = (price: number, extra: object = {}) => ({
  position: makePosition(extra),
  currentPrice: price,
  pnl: { currentPrice: price, percent: price - 100 } as never,
  strategyConfig,
})
const enable = () => localStorage.setItem('pricebar-effects', JSON.stringify({ enabled: true }))

// jsdom has no canvas renderer. Exercise the real pixel simulation in memory.
beforeEach(() => {
  putImageData.mockClear()
  const context = {
    createImageData: (width: number, height: number) => ({
      width, height, data: new Uint8ClampedArray(width * height * 4),
    }),
    putImageData,
  }
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext')
    .mockReturnValue(context as unknown as CanvasRenderingContext2D)
})

afterEach(() => {
  vi.restoreAllMocks()
  cleanup()
  localStorage.clear()
})

describe('PriceBar advanced effects', () => {
  test('master OFF: no canvas, classic fill classes', () => {
    const { container } = render(<PriceBar {...props(110)} />)
    expect(screen.queryByTestId('price-bar-fx')).toBeNull()
    expect(container.querySelector('.bg-green-500')).toBeTruthy()
    cleanup()
    const loss = render(<PriceBar {...props(97)} />)
    expect(loss.container.querySelector('.bg-red-500')).toBeTruthy()
    expect(screen.queryByTestId('price-bar-fx')).toBeNull()
  })

  test('ON, deep profit: canvas in the track, classic fill hidden, headroom >= 24px', () => {
    enable()
    const { container } = render(<PriceBar {...props(110)} />)
    const canvas = screen.getByTestId('price-bar-fx')
    expect(putImageData).toHaveBeenCalled()
    expect(canvas.className).toContain('pointer-events-none')
    expect(container.querySelector('.bg-green-500')).toBeNull()
    const wrap = container.querySelector('.relative.w-full') as HTMLElement
    expect(parseInt(wrap.style.paddingTop, 10)).toBeGreaterThanOrEqual(24)
    expect(parseInt(wrap.style.paddingBottom, 10)).toBeGreaterThanOrEqual(24)
  })

  test('ON, tiny profit stays classic (no canvas)', () => {
    enable()
    render(<PriceBar {...props(100.2)} />)
    expect(screen.queryByTestId('price-bar-fx')).toBeNull()
  })

  test('glow/flame start only once the backend TP gate price is cleared', () => {
    enable()
    render(<PriceBar {...props(102.49)} />)
    expect(screen.queryByTestId('price-bar-fx')).toBeNull()
    cleanup()
    render(<PriceBar {...props(102.8)} />)
    expect(screen.getByTestId('price-bar-fx')).toBeTruthy()
  })

  test('unknown gate price (null): profit never glows, even deep in profit', () => {
    enable()
    render(<PriceBar {...props(110, { tp_min_profit_price: null })} />)
    expect(screen.queryByTestId('price-bar-fx')).toBeNull()
  })

  test('ON, loss: canvas present', () => {
    enable()
    render(<PriceBar {...props(96)} />)
    expect(screen.getByTestId('price-bar-fx')).toBeTruthy()
  })

  test('no price data: nothing rendered; exit pending: no canvas', () => {
    enable()
    const { container } = render(<PriceBar {...props(110)} pnl={null} />)
    expect(container.firstChild).toBeNull()
    cleanup()
    render(<PriceBar {...props(110, { closing_via_limit: true })} />)
    expect(screen.queryByTestId('price-bar-fx')).toBeNull()
  })

  test('canvas lives inside the gray track element, never replaces it', () => {
    enable()
    render(<PriceBar {...props(110)} />)
    const track = screen.getByTestId('price-bar-fx').parentElement as HTMLElement
    expect(track.className).toContain('bg-slate-700')
  })
})

describe('PriceBar effects on a real in-the-bag deal (AERO-USDC)', () => {
  test('ON, +6.7% past the backend gate: canvas renders', () => {
    enable()
    const p = props(0.8329, {
      average_buy_price: 0.7803100000000001,
      product_id: 'AERO-USDC',
      tp_min_profit_price: 0.8073537650837538,
    })
    render(<PriceBar {...p} strategyConfig={{ ...strategyConfig, take_profit_percentage: 2.23 }} />)
    expect(screen.getByTestId('price-bar-fx')).toBeTruthy()
  })
})

describe('PriceBar fx glow is independent of the primed-glow toggle', () => {
  test('primed glow OFF, past the gate: canvas still renders', () => {
    enable()
    localStorage.setItem('pricebar-primed-glow', 'off')
    render(<PriceBar {...props(103)} />)
    expect(screen.getByTestId('price-bar-fx')).toBeTruthy()
  })
})
