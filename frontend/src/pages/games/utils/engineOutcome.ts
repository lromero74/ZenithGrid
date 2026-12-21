/**
 * Single host-side mapping from the SharedGames outcome contract
 * (docs/HOST_CONTRACT.md in the shared-games package: canonical
 * MatchResult with engine-owned gameId, placement as the scoring signal,
 * shell/host-stamped routing facts) into ZenithGrid's existing sinks.
 *
 * Rules, per the contract host checklist:
 * - dedupe by dealId (at-most-once per deal),
 * - score placement, ignore score except for display/high-score,
 * - shared 1st place is no-win-no-loss (a draw), never a loss.
 */

import type { MatchResult } from 'shared-games/protocol'

export const ZENITHGRID_APP_ID = 'zenithgrid'

export type EngineOutcome = 'win' | 'loss' | 'draw'

/**
 * Host-generated per-deal id (routing fact, same recipe as the Table Lab
 * shell): unique per deal, used for at-most-once dedupe. Hosts stamp it;
 * engines never see it.
 */
export function newDealId(): string {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

/** Deal ids already reported this session. Never cleared except in tests. */
const reportedDealIds = new Set<string>()

/** Test-only reset for the at-most-once registry. */
export function __resetReportedDealsForTests(): void {
  reportedDealIds.clear()
}

export interface LocalOutcome {
  outcome: EngineOutcome
  score: number
}

/**
 * Derive the local player's outcome from a canonical MatchResult.
 * In team games, teammates share the local placement: pass their refs so
 * a team win is not mistaken for a shared-first draw. Only a
 * non-teammate sharing 1st place (a genuine tie) is a draw.
 * Throws when the local seat is absent: recording a wrong result
 * (e.g. a loss for a win) is worse than failing loudly.
 */
export function localOutcome(
  match: MatchResult,
  localRef = 'seat:0',
  teammates: string[] = [],
): LocalOutcome {
  const local = match.seats.find((s) => s.ref === localRef)
  if (!local) {
    throw new Error(
      `engineOutcome: local seat ${localRef} missing from MatchResult for ${match.gameId}`,
    )
  }
  if (local.placement === 1) {
    const shared = match.seats.some(
      (s) =>
        s.ref !== localRef &&
        !teammates.includes(s.ref) &&
        s.placement === 1,
    )
    return { outcome: shared ? 'draw' : 'win', score: local.score }
  }
  return { outcome: 'loss', score: local.score }
}

export interface ReportEngineOutcomeArgs {
  /** ZenithGrid game id for the score sink (e.g. 'war'). */
  gameId: string
  /** Shell/host-generated per-deal id; repeats are swallowed. */
  dealId: string
  match: MatchResult
  localRef?: string
  /** Teammate seat refs sharing the local placement (team games). */
  teammates?: string[]
  saveScore: (gameId: string, score: number) => void
}

/**
 * Record one engine outcome: persist the local score through the
 * existing high-score sink and return win/loss/draw for display and
 * race/room flows. Returns null when this deal already reported.
 * The deal is marked only after the outcome derives cleanly, so a
 * throw never consumes the id.
 */
export function reportEngineOutcome({
  gameId,
  dealId,
  match,
  localRef,
  teammates,
  saveScore,
}: ReportEngineOutcomeArgs): EngineOutcome | null {
  if (reportedDealIds.has(dealId)) {
    return null
  }
  const { outcome, score } = localOutcome(match, localRef, teammates)
  reportedDealIds.add(dealId)
  saveScore(gameId, score)
  return outcome
}
