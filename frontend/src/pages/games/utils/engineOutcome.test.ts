import { describe, test, expect, vi, beforeEach } from 'vitest'
import type { MatchResult } from 'shared-games/protocol'
import {
  buildMatchResult as buildWarResult,
  createWarGame,
} from 'shared-games/engines/war'
import {
  buildMatchResult as buildSpadesResult,
  createSpadesGame,
} from 'shared-games/engines/spades'
import {
  ZENITHGRID_APP_ID,
  localOutcome,
  reportEngineOutcome,
  __resetReportedDealsForTests,
} from './engineOutcome'

function match(seats: MatchResult['seats']): MatchResult {
  return {
    gameId: 'war',
    rulesVersion: 1,
    appId: ZENITHGRID_APP_ID,
    seats,
    variantFlags: [],
  }
}

beforeEach(() => {
  __resetReportedDealsForTests()
})

describe('localOutcome', () => {
  test('sole first place is a win with the local score', () => {
    const result = localOutcome(
      match([
        { ref: 'seat:0', kind: 'human', placement: 1, score: 30 },
        { ref: 'seat:1', kind: 'ai', placement: 2, score: 22 },
      ]),
    )
    expect(result).toEqual({ outcome: 'win', score: 30 })
  })

  test('shared first place is a draw, never a loss', () => {
    const result = localOutcome(
      match([
        { ref: 'seat:0', kind: 'human', placement: 1, score: 26 },
        { ref: 'seat:1', kind: 'ai', placement: 1, score: 26 },
      ]),
    )
    expect(result).toEqual({ outcome: 'draw', score: 26 })
  })

  test('worse placement is a loss with the local score', () => {
    const result = localOutcome(
      match([
        { ref: 'seat:0', kind: 'human', placement: 2, score: 18 },
        { ref: 'seat:1', kind: 'ai', placement: 1, score: 34 },
      ]),
    )
    expect(result).toEqual({ outcome: 'loss', score: 18 })
  })

  test('missing local seat throws instead of recording a wrong result', () => {
    expect(() =>
      localOutcome(
        match([{ ref: 'seat:1', kind: 'ai', placement: 1, score: 34 }]),
        'seat:0',
      ),
    ).toThrow(/seat:0/)
  })
})

describe('reportEngineOutcome', () => {
  test('reports once per deal: score saved, outcome returned', () => {
    const saveScore = vi.fn()
    const outcome = reportEngineOutcome({
      gameId: 'war',
      dealId: 'deal-1',
      match: match([
        { ref: 'seat:0', kind: 'human', placement: 1, score: 30 },
        { ref: 'seat:1', kind: 'ai', placement: 2, score: 22 },
      ]),
      saveScore,
    })
    expect(outcome).toBe('win')
    expect(saveScore).toHaveBeenCalledTimes(1)
    expect(saveScore).toHaveBeenCalledWith('war', 30)
  })

  test('second report for the same deal is swallowed (at-most-once)', () => {
    const saveScore = vi.fn()
    const args = {
      gameId: 'war',
      dealId: 'deal-9',
      match: match([
        { ref: 'seat:0', kind: 'human', placement: 1, score: 30 },
        { ref: 'seat:1', kind: 'ai', placement: 2, score: 22 },
      ]),
      saveScore,
    }
    expect(reportEngineOutcome(args)).toBe('win')
    expect(reportEngineOutcome(args)).toBeNull()
    expect(saveScore).toHaveBeenCalledTimes(1)
  })

  test('a throw does not consume the deal id', () => {
    const saveScore = vi.fn()
    const bad = {
      gameId: 'war',
      dealId: 'deal-retry',
      match: match([{ ref: 'seat:1', kind: 'ai', placement: 1, score: 34 }]),
      saveScore,
    }
    expect(() => reportEngineOutcome(bad)).toThrow(/seat:0/)
    const good = {
      ...bad,
      match: match([
        { ref: 'seat:0', kind: 'human', placement: 1, score: 30 },
        { ref: 'seat:1', kind: 'ai', placement: 2, score: 22 },
      ]),
    }
    expect(reportEngineOutcome(good)).toBe('win')
    expect(saveScore).toHaveBeenCalledTimes(1)
  })

  test('a new deal reports again', () => {
    const saveScore = vi.fn()
    const base = {
      gameId: 'war',
      match: match([
        { ref: 'seat:0', kind: 'human', placement: 2, score: 18 },
        { ref: 'seat:1', kind: 'ai', placement: 1, score: 34 },
      ]),
      saveScore,
    }
    expect(reportEngineOutcome({ ...base, dealId: 'deal-a' })).toBe('loss')
    expect(reportEngineOutcome({ ...base, dealId: 'deal-b' })).toBe('loss')
    expect(saveScore).toHaveBeenCalledTimes(2)
  })
})

describe('real engine integration', () => {
  const warSeats = [
    { ref: 'seat:0', kind: 'human' as const },
    { ref: 'seat:1', kind: 'ai' as const },
  ]
  const spadesSeats = [
    { ref: 'seat:0', kind: 'human' as const },
    { ref: 'seat:1', kind: 'ai' as const },
    { ref: 'seat:2', kind: 'ai' as const },
    { ref: 'seat:3', kind: 'ai' as const },
  ]

  test('war engine win reports win with banked cards', () => {
    const saveScore = vi.fn()
    const state = {
      ...createWarGame(),
      phase: 'gameOver' as const,
      winner: 'player' as const,
      playerScore: 30,
      aiScore: 22,
    }
    const outcome = reportEngineOutcome({
      gameId: 'war',
      dealId: 'war-int-win',
      match: buildWarResult(state, ZENITHGRID_APP_ID, warSeats),
      saveScore,
    })
    expect(outcome).toBe('win')
    expect(saveScore).toHaveBeenCalledWith('war', 30)
  })

  test('war engine draw reports draw, never a loss', () => {
    const saveScore = vi.fn()
    const state = {
      ...createWarGame(),
      phase: 'gameOver' as const,
      winner: 'draw' as const,
      playerScore: 26,
      aiScore: 26,
    }
    const outcome = reportEngineOutcome({
      gameId: 'war',
      dealId: 'war-int-draw',
      match: buildWarResult(state, ZENITHGRID_APP_ID, warSeats),
      saveScore,
    })
    expect(outcome).toBe('draw')
  })

  test('spades team win reports win, not draw', () => {
    const saveScore = vi.fn()
    const state = { ...createSpadesGame(), phase: 'gameOver' as const, teamScores: [540, 120] as [number, number] }
    const outcome = reportEngineOutcome({
      gameId: 'spades',
      dealId: 'spades-int-win',
      match: buildSpadesResult(state, ZENITHGRID_APP_ID, spadesSeats),
      teammates: ['seat:2'],
      saveScore,
    })
    expect(outcome).toBe('win')
    expect(saveScore).toHaveBeenCalledWith('spades', 540)
  })

  test('spades tied final score reports draw', () => {
    const saveScore = vi.fn()
    const state = { ...createSpadesGame(), phase: 'gameOver' as const, teamScores: [300, 300] as [number, number] }
    const outcome = reportEngineOutcome({
      gameId: 'spades',
      dealId: 'spades-int-tie',
      match: buildSpadesResult(state, ZENITHGRID_APP_ID, spadesSeats),
      teammates: ['seat:2'],
      saveScore,
    })
    expect(outcome).toBe('draw')
  })

  test('spades team loss reports loss', () => {
    const saveScore = vi.fn()
    const state = { ...createSpadesGame(), phase: 'gameOver' as const, teamScores: [120, 540] as [number, number] }
    const outcome = reportEngineOutcome({
      gameId: 'spades',
      dealId: 'spades-int-loss',
      match: buildSpadesResult(state, ZENITHGRID_APP_ID, spadesSeats),
      teammates: ['seat:2'],
      saveScore,
    })
    expect(outcome).toBe('loss')
  })
})
