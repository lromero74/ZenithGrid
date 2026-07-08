import type { Position } from '../../types'

/**
 * Coin-category badge (APPROVED / BORDERLINE / QUESTIONABLE / MEME / BLACKLISTED)
 * with a hover tooltip showing the blacklist reason. Single source of truth —
 * used on both the open-deals cards and the closed-position history. Renders
 * nothing when the coin has no category.
 */
export function CoinCategoryBadge({ position }: { position: Position }) {
  if (!position.is_blacklisted) return null

  const reason = position.blacklist_reason || ''
  const isApproved = reason.startsWith('[APPROVED]')
  const isBorderline = reason.startsWith('[BORDERLINE]')
  const isQuestionable = reason.startsWith('[QUESTIONABLE]')
  const isMeme = reason.startsWith('[MEME]')
  const isDelistRisk = reason.startsWith('[DELIST_RISK]')
  const displayReason = reason.replace(/^\[(APPROVED|BORDERLINE|QUESTIONABLE|MEME|DELIST_RISK)\]\s*/, '')

  let badgeClass = 'bg-red-600/20 border-red-600/50 text-red-400'
  let label = 'BLACKLISTED'
  let fallback = 'Blacklisted coin'
  let tooltipReason = reason

  if (isDelistRisk) {
    badgeClass = 'bg-amber-600/20 border-amber-600/50 text-amber-400'
    label = 'DELIST RISK'
    fallback = 'At risk of Coinbase delisting (thin liquidity/volume)'
    tooltipReason = displayReason
  } else if (isApproved) {
    badgeClass = 'bg-green-600/20 border-green-600/50 text-green-400'
    label = 'APPROVED'
    fallback = 'Approved coin'
    tooltipReason = displayReason
  } else if (isBorderline) {
    badgeClass = 'bg-yellow-600/20 border-yellow-600/50 text-yellow-400'
    label = 'BORDERLINE'
    fallback = 'Borderline coin'
    tooltipReason = displayReason
  } else if (isQuestionable) {
    badgeClass = 'bg-orange-600/20 border-orange-600/50 text-orange-400'
    label = 'QUESTIONABLE'
    fallback = 'Questionable coin'
    tooltipReason = displayReason
  } else if (isMeme) {
    badgeClass = 'bg-purple-600/20 border-purple-600/50 text-purple-400'
    label = 'MEME'
    fallback = 'Meme coin'
    tooltipReason = displayReason
  }

  return (
    <div className="group/badge relative">
      <span className={`px-1.5 py-0.5 rounded text-[10px] font-medium border cursor-help ${badgeClass}`}>
        {label}
      </span>
      <div className="absolute bottom-full left-1/2 -translate-x-1/2 mb-1.5 px-2 py-1 bg-slate-900 border border-slate-600 rounded shadow-xl text-[11px] text-slate-200 whitespace-nowrap opacity-0 invisible group-hover/badge:opacity-100 group-hover/badge:visible transition-all duration-150 delay-[250ms] z-50 pointer-events-none">
        <div className="absolute bottom-0 left-1/2 -translate-x-1/2 translate-y-1/2 rotate-45 w-2 h-2 bg-slate-900 border-r border-b border-slate-600" />
        {tooltipReason || fallback}
      </div>
    </div>
  )
}
