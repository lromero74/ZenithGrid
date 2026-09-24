import { describe, test, expect, vi, beforeAll, afterAll, beforeEach } from 'vitest'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import {
  createGame, update, computeAutoInput, setGameRngStreams, resetGameRng,
  type GameState,
} from 'shared-games/engines/dino-runner'
import { createSeededRandom } from '../../../utils/seededRandom'
import { renderDinoState } from './dinoRunnerRender'
import { DinoRunnerHelp } from './DinoRunnerHelp'

// One log for the visible canvas and the cached offscreen sprite canvas (the
// renderer keeps its offscreen context at module level across frames).
const log: string[] = []

function fmt(v: unknown): string {
  if (typeof v === 'number') return v.toFixed(2)
  if (v !== null && typeof v === 'object') return '[obj]'
  return String(v)
}

/** Canvas 2D stand-in: records calls and writes; calls return itself (gradients). */
function recordingContext(prefix: string): CanvasRenderingContext2D {
  const target: Record<string, unknown> = {}
  const proxy: unknown = new Proxy(target, {
    get(_t, prop) {
      if (typeof prop === 'symbol') return undefined
      if (prop === 'toString') return () => '[ctx]'
      if (prop in target) return target[prop]
      if (prop === 'measureText') return (s: string) => ({ width: s.length * 6 })
      return (...args: unknown[]) => {
        log.push(`${prefix}${prop}(${args.map(fmt).join(',')})`)
        return proxy
      }
    },
    set(_t, prop, value) {
      if (typeof prop === 'symbol') return true
      target[prop] = value
      log.push(`${prefix}${prop}=${fmt(value)}`)
      return true
    },
  })
  return proxy as CanvasRenderingContext2D
}

/** Order-sensitive 32-bit FNV-1a over the draw log — pins exact rendering. */
function fingerprint(lines: string[]): string {
  let h = 0x811c9dc5
  for (const ch of lines.join('\n')) {
    h ^= ch.charCodeAt(0)
    h = Math.imul(h, 0x01000193) >>> 0
  }
  return h.toString(16)
}

/** Seeded auto-played run: frames at fixed ticks cover obstacles, weather, night. */
function seededFrames(ticks: number[]): GameState[] {
  setGameRngStreams({
    obstacle: createSeededRandom(42),
    weather: createSeededRandom(43),
    cosmetic: createSeededRandom(44),
  })
  let state = createGame(0)
  const frames: GameState[] = []
  const last = Math.max(...ticks)
  for (let t = 0; t <= last; t++) {
    if (ticks.includes(t)) frames.push(structuredClone(state))
    state = update(state, computeAutoInput(state))
  }
  return frames
}

/** Deterministic variants of a seeded frame that reach night and every weather path. */
function weatherVariants(base: GameState): GameState[] {
  const particle = { x: 120, y: 60, vx: -3, vy: 5, size: 2, depth: 1 }
  const variant = (patch: (s: GameState) => void) => {
    const s = structuredClone(base)
    patch(s)
    return s
  }
  return [
    variant((s) => { s.nightTransition = 1 }),
    variant((s) => {
      Object.assign(s.weather, { type: 'rain', intensity: 1, windStrength: 1, particles: [particle] })
    }),
    variant((s) => {
      Object.assign(s.weather, {
        type: 'thunderstorm', intensity: 1, lightning: 12, windStrength: 0.6, particles: [particle],
        stormClouds: [{ x: 200, y: 20, w: 60, h: 20, speed: 1, spriteIndex: 0 }],
      })
    }),
    variant((s) => {
      s.nightTransition = 0.8
      Object.assign(s.weather, {
        type: 'meteor-shower', intensity: 1, particles: [particle],
        impacts: [{ x: 300, y: 150, age: 2, maxAge: 10, size: 6 }],
      })
    }),
    variant((s) => {
      Object.assign(s.weather, { type: 'sandstorm', intensity: 0.7, windStrength: 0.8, particles: [particle] })
    }),
    variant((s) => {
      Object.assign(s.weather, { type: 'snowstorm', intensity: 0.9, particles: [particle] })
    }),
  ]
}

beforeAll(() => {
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(
    (() => recordingContext('off:')) as unknown as HTMLCanvasElement['getContext'],
  )
})

afterAll(() => {
  vi.restoreAllMocks()
  resetGameRng()
})

beforeEach(() => {
  log.length = 0
})

describe('dinoRunnerRender', () => {
  test('renders a seeded run identically (pinned draw log)', () => {
    const ctx = recordingContext('')
    for (const frame of seededFrames([0, 150, 300, 600, 900])) renderDinoState(ctx, frame)
    expect(fingerprint(log)).toBe(PINNED_SEEDED_RUN_HASH)
  })

  test('renders night and every weather type identically (pinned draw log)', () => {
    const ctx = recordingContext('')
    for (const frame of weatherVariants(seededFrames([300])[0])) renderDinoState(ctx, frame)
    expect(fingerprint(log)).toBe(PINNED_WEATHER_HASH)
  })

  test('draws the offscreen sprite canvas onto the main canvas in wind', () => {
    const ctx = recordingContext('')
    renderDinoState(ctx, weatherVariants(seededFrames([300])[0])[1])
    expect(log.some((l) => l.startsWith('off:'))).toBe(true)
    expect(log.some((l) => l.startsWith('drawImage('))).toBe(true)
  })
})

describe('DinoRunnerHelp', () => {
  test('renders the rules and closes', async () => {
    const onClose = vi.fn()
    const user = userEvent.setup()
    render(<DinoRunnerHelp onClose={onClose} />)
    await user.click(screen.getByRole('button', { name: /close rules/i }))
    expect(onClose).toHaveBeenCalled()
  })
})

describe('DinoRunner.tsx wiring', () => {
  const source = readFileSync(join(dirname(fileURLToPath(import.meta.url)), 'DinoRunner.tsx'), 'utf8')

  test.each(['DinoRunnerHelp', 'renderDinoState', 'getSkyColor', 'drawSprite', 'getLeanCanvas'])(
    '%s is defined once, in its extracted module',
    (name) => {
      expect(source).not.toMatch(new RegExp(`function ${name}\\b`))
    },
  )

  test('imports the extracted modules', () => {
    expect(source).toMatch(/from '\.\/dinoRunnerRender'/)
    expect(source).toMatch(/from '\.\/DinoRunnerHelp'/)
  })
})

const PINNED_SEEDED_RUN_HASH = '29eb8d96'
const PINNED_WEATHER_HASH = '3042a9be'
