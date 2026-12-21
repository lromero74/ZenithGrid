import { describe, test, expect, vi, beforeEach } from 'vitest'
import type { MatchResult } from 'shared-games/protocol'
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
