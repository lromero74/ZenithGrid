import { describe, test, expect, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { loadLevel } from 'shared-games/engines/lode-runner'
import { renderLodeRunnerState } from './lodeRunnerRender'
import { LodeRunnerHelp } from './LodeRunnerHelp'

/** Canvas 2D stand-in that records every method call and property write. */
function recordingContext() {
  const log: string[] = []
  const target: Record<string, unknown> = {}
  const ctx = new Proxy(target, {
    get(_t, prop: string) {
      if (prop in target) return target[prop]
      if (prop === 'measureText') return (s: string) => ({ width: s.length * 6 })
      return (...args: unknown[]) => {
        log.push(`${prop}(${args.map((a) => (typeof a === 'number' ? a.toFixed(2) : String(a))).join(',')})`)
      }
    },
    set(_t, prop: string, value: unknown) {
      target[prop] = value
      log.push(`${prop}=${String(value)}`)
      return true
    },
  })
  return { ctx: ctx as unknown as CanvasRenderingContext2D, log }
}

/** Order-sensitive 32-bit FNV-1a over the draw log — pins exact rendering. */
function fingerprint(log: string[]): string {
  let h = 0x811c9dc5
  for (const ch of log.join('\n')) {
    h ^= ch.charCodeAt(0)
    h = Math.imul(h, 0x01000193) >>> 0
  }
  return h.toString(16)
}

describe('lodeRunnerRender', () => {
  test('renders a level frame identically (pinned draw log)', () => {
    const gs = loadLevel(1)
    const { ctx, log } = recordingContext()
    renderLodeRunnerState(ctx, gs)
    expect(log.length).toBe(PINNED_LEVEL1_CALLS)
    expect(fingerprint(log)).toBe(PINNED_LEVEL1_HASH)
  })

  test('renders the first ten levels identically (covers every tile type)', () => {
    const { ctx, log } = recordingContext()
    for (let level = 1; level <= 10; level++) renderLodeRunnerState(ctx, loadLevel(level))
    expect(fingerprint(log)).toBe(PINNED_LEVELS_1_TO_10_HASH)
  })

  test('draws dig projectiles on top of the level', () => {
    const gs = loadLevel(1)
    gs.digProjectiles.push({ col: 2, row: 3, fromLeft: true, timer: 0.1 } as (typeof gs.digProjectiles)[number])
    const { ctx, log } = recordingContext()
    renderLodeRunnerState(ctx, gs)
    expect(log).toContain('strokeStyle=#fbbf24')
    expect(log.length).toBeGreaterThan(PINNED_LEVEL1_CALLS)
  })
})

describe('LodeRunnerHelp', () => {
  test('explains the goal and closes', async () => {
    const onClose = vi.fn()
    const user = userEvent.setup()
    render(<LodeRunnerHelp onClose={onClose} />)
    expect(screen.getByText(/how to play lode runner/i)).toBeTruthy()
    await user.click(screen.getByRole('button', { name: /close rules/i }))
    expect(onClose).toHaveBeenCalled()
  })
})

describe('LodeRunner.tsx wiring', () => {
  const source = readFileSync(join(dirname(fileURLToPath(import.meta.url)), 'LodeRunner.tsx'), 'utf8')

  test.each(['LodeRunnerHelp', 'drawTiles', 'drawPlayer', 'drawHUD', 'renderLodeRunnerState'])(
    '%s is defined once, in its extracted module',
    (name) => {
      expect(source).not.toMatch(new RegExp(`function ${name}\\b`))
    },
  )

  test('imports the extracted modules', () => {
    expect(source).toMatch(/from '\.\/lodeRunnerRender'/)
    expect(source).toMatch(/from '\.\/LodeRunnerHelp'/)
  })
})

const PINNED_LEVEL1_CALLS = 4581
const PINNED_LEVEL1_HASH = '6e5fee2a'
const PINNED_LEVELS_1_TO_10_HASH = '4c0b9591'
