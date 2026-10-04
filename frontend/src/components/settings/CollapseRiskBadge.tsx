import type { CollapseRiskEntry } from '../../services/api'

/**
 * "Collapse risk N" badge with the contributing signals in its tooltip.
 * Red when the coin is blocked from NEW deals (score >= block score, 5), amber
 * for a watch-list score (3-4). Renders nothing for coins without a stored score.
 */
export function CollapseRiskBadge({ risk }: { risk?: CollapseRiskEntry }) {
  if (!risk) return null
  const detail = risk.reasons.length ? risk.reasons.join('; ') : risk.signals.join(', ')
  const title = `Collapse risk ${risk.score} (${risk.signals.join(', ')}): ${detail}${
    risk.blocking ? ' — no new deals; open deals unaffected' : ''
  }`
  const cls = risk.blocking
    ? 'bg-red-600/20 border-red-600/50 text-red-400'
    : 'bg-amber-600/20 border-amber-600/50 text-amber-400'
  return (
    <span
      data-testid="collapse-risk-badge"
      title={title}
      className={`shrink-0 mr-2 px-1.5 py-0.5 text-xs rounded border ${cls}`}
    >
      Collapse risk {risk.score}
    </span>
  )
}
