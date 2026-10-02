/**
 * Thin canvas layer for the price-bar fire / ice effects. Lives inside the 8px
 * track (position: relative), paints only over the filled span, and never takes
 * pointer events. All drawing is driven by the shared loop in fxLoop.ts.
 */
import { useEffect, useRef } from 'react'
import type { PriceBarEffects } from '../priceBarEffects'
import { prefersReducedMotion, registerFxInstance } from './fxLoop'
import type { FxInstance } from './fxLoop'
import { priorityOf } from './ramps'
import type { FxIntensities } from './ramps'
import { FxSim, canvasFilter, layoutFor } from './sim'

const TRACK_PX = 8
const WARM_STEPS = 24
const STILL_NOW_MS = 1200

interface Props {
  /** fill start / width as percent of the track (already clamped 0..100) */
  fillStartPct: number
  fillWidthPct: number
  intensity: FxIntensities
  fx: PriceBarEffects
  seed: number
}

export function PriceBarFx({ fillStartPct, fillWidthPct, intensity, fx, seed }: Props) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const simRef = useRef<FxSim | null>(null)
  const propsRef = useRef<Props>({ fillStartPct, fillWidthPct, intensity, fx, seed })
  const visibleRef = useRef(true)
  const lastNowRef = useRef(0)
  const paintedRef = useRef(false)
  const imgRef = useRef<ImageData | null>(null)
  const renderRef = useRef<((nowMs: number, animate: boolean) => void) | null>(null)

  useEffect(() => {
    propsRef.current = { fillStartPct, fillWidthPct, intensity, fx, seed }
  })

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const sim = (simRef.current ??= new FxSim())
    const reduced = prefersReducedMotion()

    const render = (now: number, animate: boolean): void => {
      const ctx = canvas.getContext('2d')
      const p = propsRef.current
      if (!ctx) return
      const trackW = canvas.parentElement?.clientWidth ?? 0
      const layout = layoutFor(trackW, p.intensity.loss, p.fx)
      sim.configure(layout)
      const rows = sim.rows
      if (!imgRef.current || imgRef.current.width !== sim.cols || imgRef.current.height !== rows) {
        imgRef.current = ctx.createImageData(sim.cols, rows)
        canvas.width = sim.cols
        canvas.height = rows
        paintedRef.current = false
      }
      const px = p.fx.pixelSize
      canvas.style.width = `${sim.cols * px}px`
      canvas.style.height = `${rows * px}px`
      canvas.style.top = `${-sim.above * px + (TRACK_PX - sim.barRows * px) / 2}px`

      const cx0 = Math.floor((sim.cols * p.fillStartPct) / 100)
      const cx1 = Math.max(cx0, Math.floor((sim.cols * (p.fillStartPct + p.fillWidthPct)) / 100))
      const dt = lastNowRef.current ? (now - lastNowRef.current) / 1000 : 0
      lastNowRef.current = now
      const steps = animate ? sim.tick(dt, p.fx.speed) : 0
      const warm = !paintedRef.current || reduced ? WARM_STEPS : 0
      const img = imgRef.current
      sim.paint(img.data, { cx0, cx1, intensity: p.intensity, seed: p.seed }, p.fx, steps, warm)
      ctx.putImageData(img, 0, 0)
      paintedRef.current = true
      const pulse = 0.5 - 0.5 * Math.cos((now / 1600) * 2 * Math.PI)
      canvas.style.filter = canvasFilter(p.intensity, pulse, sim.clock)
    }

    renderRef.current = render
    if (reduced) return () => { renderRef.current = null }

    const inst: FxInstance = {
      get visible() {
        return visibleRef.current
      },
      priority: () => priorityOf(propsRef.current.intensity),
      render,
    }
    const unregister = registerFxInstance(inst)
    let observer: IntersectionObserver | null = null
    if (typeof IntersectionObserver !== 'undefined' && canvas.parentElement) {
      observer = new IntersectionObserver((entries) => {
        for (const e of entries) visibleRef.current = e.isIntersecting
      })
      observer.observe(canvas.parentElement)
    }
    return () => {
      renderRef.current = null
      unregister()
      observer?.disconnect()
    }
    // Registered once per mount; live props are read via propsRef.
  }, [])

  // Props changed (or first mount): always paint one frame, even when paused.
  useEffect(() => {
    const reduced = prefersReducedMotion()
    renderRef.current?.(reduced ? STILL_NOW_MS : performance.now(), false)
  }, [fillStartPct, fillWidthPct, intensity, fx, seed])

  return (
    <canvas
      ref={canvasRef}
      data-testid="price-bar-fx"
      aria-hidden="true"
      className="absolute left-0 z-0 pointer-events-none"
      style={{ imageRendering: 'pixelated' }}
    />
  )
}
