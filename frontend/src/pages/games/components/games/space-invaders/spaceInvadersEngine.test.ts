import { describe, test, expect } from 'vitest'
import {
  createInitialState,
  firePlayerBullet,
  updateGame,
} from './spaceInvadersEngine'

describe('updateGame', () => {
  test('advances the simulation: player moves and timers tick', () => {
    const state = createInitialState()
    const x0 = state.player.x
    const next = updateGame(state, 0.016, 1)
    expect(next.player.x).toBeGreaterThan(x0)
    expect(next.moveTimer).toBeGreaterThan(0)
  })

  test('mutates in place and returns the same object (no per-tick clone)', () => {
    const state = createInitialState()
    const next = updateGame(state, 0.016, 0)
    expect(next).toBe(state)
  })

  test('player bullets travel upward each tick', () => {
    let state = createInitialState()
    state = firePlayerBullet(state)
    expect(state.playerBullets).toHaveLength(1)
    const y0 = state.playerBullets[0].y
    const next = updateGame(state, 0.1, 0)
    expect(next.playerBullets[0].y).toBeLessThan(y0)
  })

  test('game-over state is returned untouched', () => {
    const state = { ...createInitialState(), gameOver: true, score: 123 }
    const next = updateGame(state, 1, 1)
    expect(next).toBe(state)
    expect(next.score).toBe(123)
  })

  test('player is clamped inside the arena', () => {
    const state = createInitialState()
    updateGame(state, 10, -1)
    expect(state.player.x).toBeGreaterThanOrEqual(0)
    updateGame(state, 10, 1)
    expect(state.player.x).toBeLessThanOrEqual(480 - state.player.width)
  })
})
