/**
 * Pixel fire / ice simulation for the price bar. Canvas-free: it fills an RGBA
 * buffer, so the maths is unit-testable. All painting is clipped to the filled
 * span [cx0, cx1] (never over the gray track), except flames/frost/icicles which
 * rise above / hang below the bar rows.
 */
import { FIRE, GREEN, ICE, RED, bayerThreshold, mixColor, pick } from './palettes'
import type { Rgb } from './palettes'
import { clamp, iceMix } from './ramps'
import type { FxIntensities } from './ramps'
import type { PriceBarEffects } from '../priceBarEffects'
import { personalityFor } from './personality'
import type { Personality } from './personality'

/** Simulation steps per second (decoupled from display refresh). */
export const SIM_STEP_HZ = 22

export type Rng = () => number

export function hash(x: number, y: number): number {
  const s = Math.sin(x * 127.1 + y * 311.7) * 43758.5453
  return s - Math.floor(s)
}

export function noise(x: number, y: number): number {
  const ix = Math.floor(x)
  const iy = Math.floor(y)
  const fx = x - ix
  const fy = y - iy
  const ux = fx * fx * (3 - 2 * fx)
  const uy = fy * fy * (3 - 2 * fy)
  const a = hash(ix, iy)
  const b = hash(ix + 1, iy)
  const c = hash(ix, iy + 1)
  const d = hash(ix + 1, iy + 1)
  return a + (b - a) * ux + (c - a) * uy + (a - b - c + d) * ux * uy
}

/** Grid geometry for one bar: cells above / over / below the 8px track. */
export interface FxLayout {
  cols: number
  above: number
  below: number
  barRows: number
}

export function layoutFor(trackWidthPx: number, loss: boolean, fx: PriceBarEffects): FxLayout {
  const px = fx.pixelSize
  return {
    cols: Math.max(12, Math.floor(trackWidthPx / px)),
    barRows: Math.max(1, Math.round(8 / px)),
    above: loss ? 2 : fx.flameHeight,
    below: loss ? fx.iceLength + 4 : 0,
  }
}

/** Headroom (px) above / below the track, never below the 24px of the classic layout. */
export function fxHeadroom(fx: PriceBarEffects, loss: boolean): { top: number; bottom: number } {
  const above = loss ? 2 : fx.flameHeight
  const below = loss ? fx.iceLength + 4 : 0
  return { top: Math.max(24, above * fx.pixelSize + 4), bottom: Math.max(24, below * fx.pixelSize + 4) }
}

export interface FxFrame {
  /** first / last filled cell (inclusive) */
  cx0: number
  cx1: number
  intensity: FxIntensities
  /** stable per-bar value that scatters frost/icicles/cracks */
  seed: number
}

interface Ember { x: number; y: number; vx: number; vy: number; life: number }
interface Glint { x: number; y: number; life: number }
interface Drop { x: number; y: number; v: number }
interface Mote { x0: number; y: number; vy: number; phase: number }

/** Snow flake column: falls straight down x0, swinging gently about it (never drifts away). */
export function snowSwayX(x0: number, y: number, phase: number): number {
  return x0 + 0.75 * Math.sin(y * 0.9 + phase)
}

export class FxSim {
  cols = 0
  rows = 0
  above = 0
  barRows = 1
  clock = 0
  private acc = 0
  private heat = new Float32Array(0)
  private embers: Ember[] = []
  private glints: Glint[] = []
  private drops: Drop[] = []
  private motes: Mote[] = []
  private nextFlash = 3
  private pers: Personality = personalityFor(5)

  constructor(private readonly rng: Rng = Math.random) {}

  /** Apply a layout; reallocates (and clears particles) only when the grid changes. */
  configure(l: FxLayout): void {
    const rows = l.above + l.barRows + l.below
    this.above = l.above
    this.barRows = l.barRows
    if (l.cols !== this.cols || rows !== this.rows) {
      this.cols = l.cols
      this.rows = rows
      this.heat = new Float32Array(l.cols * rows)
      this.reset()
    }
  }

  reset(): void {
    this.embers = []
    this.glints = []
    this.drops = []
    this.motes = []
    this.heat.fill(0)
    this.acc = 0
  }

  /** Advance simulated time by dt seconds scaled by the speed knob. Returns whole fire steps due. */
  tick(dtSeconds: number, speed: number): number {
    const dt = Math.min(0.1, Math.max(0, dtSeconds)) * speed
    this.clock += dt
    this.acc += dt
    let n = 0
    while (this.acc >= 1 / SIM_STEP_HZ && n < 4) {
      this.acc -= 1 / SIM_STEP_HZ
      n++
    }
    return n
  }

  /** Paint a full frame into `d` (RGBA, cols x rows). `warmSteps` pre-runs the fire (still frames). */
  paint(d: Uint8ClampedArray, f: FxFrame, fx: PriceBarEffects, fireSteps: number, warmSteps = 0): void {
    d.fill(0)
    this.pers = personalityFor(f.seed)
    const i = f.intensity
    if (i.loss) {
      this.fireCool()
      this.renderIce(this.clock, d, f, fx)
      return
    }
    const { cx0, cx1 } = f
    for (let y = this.above; y < this.above + this.barRows; y++) {
      for (let x = cx0; x <= cx1; x++) this.put(d, x, y, GREEN)
    }
    if (i.fire > 0.01) {
      const H = Math.max(0.05, i.heat)
      const tip = fx.tipHeat / 100
      for (let k = 0; k < warmSteps; k++) this.fireStep(k * 0.045, cx0, cx1, H, tip, i.fire)
      for (let k = 0; k < fireSteps; k++) this.fireStep(this.clock, cx0, cx1, H, tip, i.fire)
      this.fireRender(d, cx0, cx1, H, tip, i.fire)
    } else {
      this.fireCool()
    }
  }

  private fireCool(): void {
    if (this.embers.length) this.embers = []
    this.heat.fill(0)
  }

  private put(d: Uint8ClampedArray, x: number, y: number, c: Rgb): void {
    if (x < 0 || x >= this.cols || y < 0 || y >= this.rows) return
    const o = (y * this.cols + x) * 4
    d[o] = c[0]
    d[o + 1] = c[1]
    d[o + 2] = c[2]
    d[o + 3] = 255
  }

  fireStep(t: number, cx0: number, cx1: number, H: number, tip: number, F: number): void {
    const { cols, above: top, barRows, heat, rng } = this
    for (let y = top; y < top + barRows; y++) {
      for (let x = 0; x < cols; x++) {
        const base = x >= cx0 && x <= cx1 ? 1 : 0 // fire only burns where there is fill
        const f = noise(x * this.pers.tongueScale + t * 2.2 + this.pers.noiseOff, y * 0.9 + t * 4 + this.pers.noiseOff)
        const w = x <= cx0 ? 0 : x >= cx1 ? 1 : (x - cx0) / Math.max(1, cx1 - cx0)
        const tf = 1 - tip * (0.62 - 0.62 * Math.pow(w, 1.3))
        // per-bar hot spots: bumps of extra heat along the fill (different on every deal)
        let hot = 1
        for (const hs of this.pers.hotSpots) hot += hs.amp * Math.exp(-(((w - hs.at) / hs.width) ** 2))
        heat[y * cols + x] = base * (0.62 + 0.38 * f) * (0.6 + 0.4 * H) * tf * hot * F
      }
    }
    const cool = ((1.5 - H * 0.75) / 4) * this.pers.coolMul
    for (let y = top - 1; y >= 0; y--) {
      for (let x = 0; x < cols; x++) {
        const r = rng()
        const dx = r < 0.2 ? -1 : r < 0.62 ? 0 : 1
        const sx = clamp(x - dx, 0, cols - 1)
        const v = heat[(y + 1) * cols + sx] - cool * (0.35 + rng() * 1.1)
        heat[y * cols + x] = v > 0 ? v : 0
      }
    }
    const want = Math.round(((H * F * F * (cx1 - cx0)) / 9) * this.pers.emberMul)
    while (this.embers.length < want && rng() < 0.6) {
      this.embers.push({
        x: cx0 + rng() * (cx1 - cx0),
        y: top - 1 - rng() * 2,
        vx: 0.15 + rng() * 0.4,
        vy: -(0.25 + rng() * 0.5),
        life: 0.6 + rng() * 0.4,
      })
    }
    for (let e = this.embers.length - 1; e >= 0; e--) {
      const m = this.embers[e]
      m.x += m.vx
      m.y += m.vy
      m.life -= 0.045
      if (m.life <= 0 || m.y < 0 || m.x > cx1 || m.x < cx0) this.embers.splice(e, 1)
    }
  }

  private fireRender(d: Uint8ClampedArray, cx0: number, cx1: number, H: number, tip: number, F: number): void {
    const { cols, rows, above: top, barRows, heat } = this
    for (let y = 0; y < rows; y++) {
      for (let x = 0; x < cols; x++) {
        let v = heat[y * cols + x]
        const th = bayerThreshold(x, y, 0.2)
        let c: Rgb
        if (y >= top && y < top + barRows) {
          if (x < cx0 || x > cx1) continue
          const wr = x <= cx0 ? 0 : x >= cx1 ? 1 : (x - cx0) / Math.max(1, cx1 - cx0)
          v += tip * Math.pow(wr, 2.2) * 0.4 * F
          // plain green cross-fades into fire
          c = mixColor(GREEN, pick(FIRE, 0.4 + 0.6 * v * (0.8 + H * 0.4), th), F)
        } else if (y < top) {
          if (x < cx0 || x > cx1 || v + th * 0.6 < 0.07) continue
          c = pick(FIRE, v * (0.85 + H * 0.5), th)
        } else continue
        this.put(d, x, y, c)
      }
    }
    for (const em of this.embers) {
      const ex = Math.floor(em.x)
      const ey = Math.floor(em.y)
      this.put(d, ex, ey, FIRE[Math.max(5, Math.min(8, Math.round(4 + em.life * 5)))])
    }
  }

  /** Ice is procedural: shimmer, glints, frost, icicles, drips, snow, cracks. */
  private renderIce(t: number, d: Uint8ClampedArray, f: FxFrame, fx: PriceBarEffects): void {
    const { cx0, cx1, seed } = f
    const dep = f.intensity.depth
    const { above: top, barRows, rows, rng } = this
    const bot = top + barRows
    const tipc = fx.tipHeat / 100
    const len = fx.iceLength
    const pers = this.pers
    const fillSpan = Math.max(1, cx1 - cx0)
    const cm = iceMix(dep) // red cross-fades into ice over the first stretch of loss
    const frostAmt = clamp((dep - 0.25) / 0.5, 0, 1)
    const iceAmt = clamp((dep - 0.42) / 0.58, 0, 1)
    const snowAmt = clamp((dep - 0.65) / 0.35, 0, 1)
    const crackAmt = dep > 0.9 ? 1 : 0
    // 0 at the cost-basis end (right) -> 1 at the cold price tip (left)
    const cw = (x: number): number => Math.pow(clamp((cx1 - x) / fillSpan, 0, 1), pers.tipExp)

    for (let y = top; y < bot; y++) {
      for (let x = cx0; x <= cx1; x++) {
        const w = clamp((cx1 - x) / fillSpan, 0, 1)
        const th = bayerThreshold(x, y, 0.18)
        let v = 0.34 + 0.16 * Math.sin(x * 0.2 - t * 1.0 + y * 0.9 + pers.phase) + 0.14 * (noise(x * 0.3 - t * 0.6 + pers.noiseOff, y * 0.8 + pers.noiseOff) - 0.5)
        v += tipc * Math.pow(w, 2) * 0.26 * (0.4 + dep)
        v *= 0.8 + 0.45 * dep
        v += 0.08
        this.put(d, x, y, cm >= 1 ? pick(ICE, v, th) : mixColor(RED, pick(ICE, v, th), cm))
      }
    }
    // glints, clipped to the fill
    const wantG = Math.round(((cx1 - cx0) / 22) * (0.4 + dep))
    while (this.glints.length < wantG && rng() < 0.5) {
      this.glints.push({
        x: cx1 - Math.floor(Math.pow(rng(), 0.45) * fillSpan),
        y: top + Math.floor(rng() * barRows),
        life: 1,
      })
    }
    for (let g = this.glints.length - 1; g >= 0; g--) {
      const gl = this.glints[g]
      gl.life -= 0.06
      if (gl.life <= 0) {
        this.glints.splice(g, 1)
        continue
      }
      this.put(d, gl.x, gl.y, ICE[gl.life > 0.5 ? 7 : 6])
    }
    // frost along the top edge
    if (frostAmt > 0) {
      for (let x = cx0; x <= cx1; x++) {
        const h = Math.floor((frostAmt * 2 * cw(x) + hash(x, seed) * 0.9 * cw(x)) * pers.frostBias)
        for (let k = 1; k <= h && k <= top; k++) {
          if (hash(x + k * 3, seed + 1) < 0.18 * (3 - k)) continue
          this.put(d, x, top - k, ICE[k === 1 ? 5 : 7])
        }
      }
    }
    // icicles
    const tips: { x: number; y: number }[] = []
    if (iceAmt > 0) {
      for (let x = cx0; x <= cx1; x++) {
        const c = cw(x)
        if (c < 0.12 || hash(x * 1.7, seed + 2) > (0.1 + 0.28 * c) * pers.icicleDensity) continue
        const L = Math.max(1, Math.floor(iceAmt * len * pers.icicleLen * c * (0.45 + 0.55 * hash(x, seed + 3))))
        for (let j = 0; j < L; j++) {
          const shade = j === L - 1 ? 7 : clamp(2 + Math.round((j / Math.max(1, L - 1)) * 4), 2, 6)
          this.put(d, x, bot + j, ICE[shade])
          if (j === 0 && iceAmt > 0.5 && L >= 3 && x + 1 <= cx1) this.put(d, x + 1, bot, ICE[3])
        }
        tips.push({ x, y: bot + L })
      }
    }
    // drips
    if (fx.drips && tips.length && iceAmt > 0.4 && rng() < 0.025 + 0.03 * iceAmt) {
      const tp = tips[Math.floor(rng() * tips.length)]
      this.drops.push({ x: tp.x, y: tp.y, v: 0.1 })
    }
    for (let i = this.drops.length - 1; i >= 0; i--) {
      const dr = this.drops[i]
      dr.v += 0.05
      dr.y += dr.v
      if (dr.y >= rows) {
        this.drops.splice(i, 1)
        continue
      }
      this.put(d, dr.x, Math.floor(dr.y), ICE[clamp(7 - Math.floor((dr.y - bot) / 3), 4, 7)])
    }
    // snow motes, kept inside the fill
    if (fx.snow && snowAmt > 0) {
      const wantS = Math.round((snowAmt * fillSpan) / 28)
      const spawnX = (): number => cx1 - Math.pow(rng(), 0.45) * fillSpan
      while (this.motes.length < wantS) {
        this.motes.push({ x0: spawnX(), y: rng() * rows, vy: 0.04 + rng() * 0.08, phase: rng() * 2 * Math.PI })
      }
      for (const mo of this.motes) {
        mo.y += mo.vy
        if (mo.y >= rows || mo.x0 < cx0 || mo.x0 > cx1) {
          mo.y = 0
          mo.x0 = spawnX()
        }
        const px = clamp(Math.floor(snowSwayX(mo.x0, mo.y, mo.phase)), cx0, cx1)
        this.put(d, px, Math.floor(mo.y), ICE[6])
      }
    } else if (this.motes.length) this.motes = []
    // cracks, with an occasional bright flash
    if (fx.cracks && crackAmt) {
      if (t > this.nextFlash) this.nextFlash = t + 3 + rng() * 2
      const flash = t - (this.nextFlash - 3) < 0.18
      // Thin bright hairlines that step one row every two columns (not a checkerboard);
      // the count, spot and length vary per bar.
      for (let c = 0; c < pers.crackCount; c++) {
        const sx = cx0 + 1 + Math.floor(pers.crackAt[c] * Math.max(1, fillSpan * 0.4 - 9))
        for (let i = 0; i < pers.crackLen; i++) {
          if (sx + i > cx1) break
          this.put(d, sx + i, top + ((Math.floor(i / 2) + c) % barRows), flash ? ICE[7] : ICE[6])
        }
      }
    }
  }
}

/** CSS drop-shadow for the canvas: the glow (profit) or cold halo (loss). */
export function canvasFilter(i: FxIntensities, pulse: number, clock: number): string {
  if (i.loss) {
    const cm = iceMix(i.depth)
    const blur = (2 + i.depth * 7 + Math.sin(clock * 1.6) * 1.5) * cm
    const alpha = (0.3 + i.depth * 0.4) * cm
    return blur < 0.2 ? 'none' : `drop-shadow(0 0 ${blur.toFixed(1)}px rgba(103,190,230,${alpha.toFixed(2)}))`
  }
  const blur = i.glow * (4 + 8 * pulse) + i.fire * i.heat * 5
  const alpha = i.glow * (0.55 + 0.35 * pulse) + i.fire * (0.1 + i.heat * 0.15)
  return blur < 0.2 ? 'none' : `drop-shadow(0 0 ${blur.toFixed(1)}px rgba(34,197,94,${clamp(alpha, 0, 1).toFixed(2)}))`
}
