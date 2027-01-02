import { useState, useEffect, useRef, memo } from 'react'
import { Bot, StrategyDefinition, MutationLike } from '../../../types'
import { Account } from '../../../contexts/AccountContext'
import { Edit, Eye, Trash2, Copy, Brain, MoreVertical, BarChart2, XCircle, DollarSign, ScanLine, ArrowRightLeft, ChevronDown, ChevronUp, Download, Clipboard, Link2, RefreshCw, Unlink } from 'lucide-react'
import { botUsesAIIndicators, botUsesBullFlagIndicator, botUsesNonAIIndicators } from '../helpers'
import { botsApi } from '../../../services/api'
import { formatUsd } from '../../../utils/numberFormat'
import { BotLinkBadge } from './BotLinkModals'
import { isBotLinked } from './botLinkUtils'
import { useNotifications } from '../../../contexts/NotificationContext'
import { useConfirm } from '../../../contexts/ConfirmContext'
import { getConfiguredMaxConcurrentDeals } from '../../../components/bots'

interface BotListItemProps {
  bot: Bot
  strategies: StrategyDefinition[]
  strategyName?: string
  botAccount?: Account
  handleOpenEdit: (bot: Bot) => void
  handleDelete: (bot: Bot) => void
  startBot: MutationLike<number>
  stopBot: MutationLike<number>
  cloneBot: MutationLike<number>
  copyToAccount: MutationLike<{ id: number; targetAccountId: number }>
  accounts: Account[]
  currentAccountId?: number
  forceRunBot: MutationLike<number>
  cancelAllPositions: MutationLike<number>
  sellAllPositions: MutationLike<number>
  openMenuId: number | null
  setOpenMenuId: (id: number | null) => void
  setAiLogsBotId: (id: number | null) => void
  setIndicatorLogsBotId: (id: number | null) => void
  setScannerLogsBotId: (id: number | null) => void
  portfolio?: unknown
  botsFetching?: boolean
  canWrite?: boolean
  onLinkBot?: (bot: Bot) => void
  onSyncBot?: (bot: Bot) => void
  onUnlinkBot?: (bot: Bot) => void
}

export const BotListItem = memo(function BotListItem({
  bot,
  strategies,
  strategyName: propStrategyName,
  botAccount: propBotAccount,
  handleOpenEdit,
  handleDelete,
  startBot,
  stopBot,
  cloneBot,
  copyToAccount,
  accounts,
  currentAccountId,
  forceRunBot: _forceRunBot,
  cancelAllPositions,
  sellAllPositions,
  openMenuId,
  setOpenMenuId,
  setAiLogsBotId,
  setIndicatorLogsBotId,
  setScannerLogsBotId,
  portfolio: _portfolio,
  botsFetching: _botsFetching,
  canWrite = true,
  onLinkBot,
  onSyncBot,
  onUnlinkBot,
}: BotListItemProps) {
  const { addToast } = useNotifications()
  const confirm = useConfirm()
  const botPairs = (bot.product_ids || [bot.product_id])
  const strategyName = propStrategyName || strategies.find((s) => s.id === bot.strategy_type)?.name || bot.strategy_type
  const botAccount = propBotAccount || accounts.find(a => a.id === bot.account_id)
  const exchangeName = botAccount?.exchange || 'coinbase'
  const aiProvider = bot.strategy_config?.ai_provider

  // Ref and position for fixed-position dropdown menu
  const menuButtonRef = useRef<HTMLButtonElement>(null)
  const [menuPosition, setMenuPosition] = useState<{ top: number; left: number } | null>(null)

  // Calculate menu position when menu opens
  useEffect(() => {
    if (openMenuId === bot.id && menuButtonRef.current) {
      const rect = menuButtonRef.current.getBoundingClientRect()
      const menuWidth = 192 // w-48 = 12rem = 192px
      const estimatedMenuHeight = 320 // reasonable estimate for menu items
      const spaceBelow = window.innerHeight - rect.bottom
      const spaceAbove = rect.top
      let top: number
      if (spaceBelow >= estimatedMenuHeight) {
        top = rect.bottom + 4 // show below button
      } else if (spaceAbove >= estimatedMenuHeight) {
        top = rect.top - estimatedMenuHeight // flip above button
      } else {
        // Not enough room either way — show below and let it scroll
        top = rect.bottom + 4
      }
      setMenuPosition({
        top,
        left: rect.right - menuWidth,
      })
    } else {
      setMenuPosition(null)
    }
  }, [openMenuId, bot.id])

  // State for projected PnL carousel
  const [currentTimeframeIndex, setCurrentTimeframeIndex] = useState(0)
  const [isPnlExpanded, setIsPnlExpanded] = useState(false)
  const [isTransitioning, setIsTransitioning] = useState(true)
  const [useActiveRate, setUseActiveRate] = useState(() => {
    try { return localStorage.getItem('zenith-pnl-use-active-rate') === 'true' } catch { return false }
  })
  const timeframes = ['day', 'week', 'month', 'year']

  // PnL carousel: auto-scrolls through timeframes using CSS translateY.
  // Items are rendered twice ([...projections, ...projections]) so that when
  // the index overshoots past the last real item, there's a duplicate set to
  // scroll into — then we snap back to index 0 without animation for seamless looping.
  useEffect(() => {
    if (isPnlExpanded) return

    const interval = setInterval(() => {
      setIsTransitioning(true)
      setCurrentTimeframeIndex((prev) => prev + 1)
    }, 5000)

    return () => clearInterval(interval)
  }, [isPnlExpanded])

  // Reset to beginning seamlessly after completing one cycle
  useEffect(() => {
    if (isPnlExpanded) return
    if (currentTimeframeIndex === timeframes.length) {
      // Wait for transition to complete, then reset without animation
      setTimeout(() => {
        setIsTransitioning(false)
        setCurrentTimeframeIndex(0)
        // Re-enable transitions on next frame
        requestAnimationFrame(() => {
          setIsTransitioning(true)
        })
      }, 500) // Match transition duration
    }
  }, [currentTimeframeIndex, isPnlExpanded, timeframes.length])

  return (
    <tr
      key={bot.id}
      className="border-b border-slate-700 hover:bg-slate-750 transition-colors"
    >
      {/* Name & Description */}
      <td className="px-1 sm:px-2 py-2">
        <div className="flex flex-col">
          <div className="flex items-center gap-1.5">
            <span className="font-medium text-white">{bot.name}</span>
            <BotLinkBadge
              bot={bot}
              fetchPreview={(id, scope) => botsApi.getBotSyncPreview(id, { scope })}
              accounts={accounts}
            />
            {exchangeName !== 'coinbase' && (
              <span className="px-1 py-0.5 text-[9px] font-medium bg-purple-500/20 text-purple-300 rounded">
                {exchangeName === 'bybit' ? 'BYBIT' : exchangeName === 'mt5_bridge' ? 'MT5' : exchangeName.toUpperCase()}
              </span>
            )}
            {bot.insufficient_funds && (
              <span
                className="text-amber-500 text-sm"
                title="Insufficient funds to open new positions"
              >
                💰
              </span>
            )}
            {bot.rebalancer_gated && (
              <span
                className="px-1 py-0.5 text-[9px] font-semibold bg-orange-500/20 text-orange-300 rounded"
                title="Rebalancer active — new base orders paused until quote currency rebalances"
              >
                ⏸ Rebalancer
              </span>
            )}
          </div>
          {bot.description && (
            <div className="text-xs text-slate-400 mt-0.5 line-clamp-1">
              {bot.description}
            </div>
          )}
        </div>
      </td>

      {/* Strategy */}
      <td className="hidden md:table-cell px-1 sm:px-2 py-2">
        <div className="flex flex-col">
          <div className="text-sm text-white">{strategyName}</div>
          {aiProvider && (
            <a
              href={
                aiProvider === 'claude' ? 'https://console.anthropic.com/settings/billing'
                : aiProvider === 'gemini' ? 'https://aistudio.google.com/app/apikey'
                : aiProvider === 'grok' ? 'https://console.x.ai/'
                : '#'
              }
              target="_blank"
              rel="noopener noreferrer"
              className="text-xs text-purple-400 hover:text-purple-300 mt-0.5 flex items-center gap-1 transition-colors cursor-pointer"
              title="View API credits/usage"
              onClick={(e) => e.stopPropagation()}
            >
              {aiProvider === 'claude' ? '🤖 Claude'
                : aiProvider === 'gemini' ? '🤖 Gemini'
                : aiProvider === 'grok' ? '🤖 Grok'
                : `🤖 ${aiProvider}`}
              <span className="text-[10px]">💳</span>
            </a>
          )}
        </div>
      </td>

      {/* Pairs */}
      <td className="hidden sm:table-cell px-1 sm:px-2 py-2">
        <div className="flex items-center gap-1">
          {botPairs.length === 1 ? (
            <span className="text-sm text-white font-mono">
              {botPairs[0]}
            </span>
          ) : (
            <span className="text-sm text-white font-mono" title={botPairs.join(', ')}>
              {botPairs[0]} +{botPairs.length - 1}
            </span>
          )}
        </div>
      </td>

      {/* Active Trades */}
      <td className="hidden sm:table-cell px-0.5 sm:px-1 py-2 w-16">
        {getConfiguredMaxConcurrentDeals(bot.strategy_config || {}) > 1 ||
        bot.strategy_config?.max_concurrent_positions ? (
          (() => {
            const configuredMax = getConfiguredMaxConcurrentDeals(bot.strategy_config || {})
            const scEnabled = !!bot.strategy_config?.enable_soft_ceiling

            // The backend computes the authoritative soft ceiling and stores it on
            // the bot.  Trust it; do not recompute with stale defaults here.
            const scMax = scEnabled
              ? bot.soft_ceiling_effective_max ?? null
              : null

            const displayMax =
              scEnabled && scMax != null && scMax < configuredMax
                ? scMax
                : configuredMax

            // Deal exchange: the denominator becomes the effective
            // allowance (configured + net borrowed slots), and the line
            // below states the borrowed/lent count against the default.
            const dxNet =
              typeof bot.deal_exchange_net_slots === 'number'
                ? bot.deal_exchange_net_slots
                : null
            const dxAllowed =
              typeof bot.effective_max_deals === 'number'
                ? bot.effective_max_deals
                : null
            const dxOpen = bot.open_positions_count ?? 0
            const dxDisplayMax = dxAllowed !== null ? dxAllowed : displayMax
            const dxTitle =
              dxNet !== null && dxAllowed !== null && dxNet !== 0
                ? dxNet > 0
                  ? `Deal exchange: borrowed ${dxNet} slot${dxNet === 1 ? '' : 's'} — allowance ${dxAllowed} (${configuredMax} default + ${dxNet}). ${
                      dxOpen >= dxAllowed
                        ? 'No spare standing by: new deals pause until a slot frees up or another borrow lands.'
                        : dxAllowed - dxOpen === 1
                          ? 'One spare standing by.'
                          : `${dxAllowed - dxOpen} spare slots standing by.`
                    } Default max is unchanged.`
                  : `Deal exchange: lent ${Math.abs(dxNet)} slot${Math.abs(dxNet) === 1 ? '' : 's'} — allowance ${dxAllowed} (${configuredMax} default − ${Math.abs(dxNet)}). ${
                      dxOpen >= dxAllowed
                        ? 'At or over the reduced allowance: new deals pause until slots come back.'
                        : `${dxAllowed - dxOpen} slot${dxAllowed - dxOpen === 1 ? '' : 's'} of headroom left.`
                    } Slots return as the borrowers hand idle slots back.`
                : undefined

            return (
              <div className="whitespace-nowrap">
                <div className="text-sm">
                  <span className="text-blue-400 font-medium">
                    {bot.open_positions_count ?? 0}
                  </span>
                  <span className="text-slate-500"> / </span>
                  <span className="text-slate-400">{dxDisplayMax}</span>
                  {scEnabled && scMax != null && scMax < configuredMax && (
                    <span
                      className="text-purple-400"
                      title={`Soft ceiling active — effective cap is ${scMax}, configured max is ${configuredMax}`}
                    >
                      {' '}(SC: Max {configuredMax})
                    </span>
                  )}
                  {scEnabled && scMax == null && (
                    <span
                      className="text-purple-400"
                      title="Soft ceiling enabled — waiting for next evaluation cycle"
                    >
                      {' '}(SC)
                    </span>
                  )}
                </div>
                {dxNet !== null && dxAllowed !== null && dxNet !== 0 && (
                  <div
                    className={`text-[11px] font-medium ${dxNet > 0 ? 'text-emerald-400' : 'text-slate-400'}`}
                    title={dxTitle}
                  >
                    {dxNet > 0
                      ? `+${dxNet} borrowed · ${configuredMax} default`
                      : `−${Math.abs(dxNet)} lent · ${configuredMax} default`}
                  </div>
                )}
              </div>
            )
          })()
        ) : (
          <span className="text-sm text-slate-500">—</span>
        )}
      </td>

      {/* Trade Stats */}
      <td className="hidden md:table-cell px-1 sm:px-2 py-2 text-right">
        <div className="flex flex-col items-end">
          <div className="text-xs text-slate-400">
            {bot.closed_positions_count || 0} closed
            {(bot.closed_today_count ?? 0) > 0 && (
              <span className="text-slate-500 ml-1">({bot.closed_today_count} today)</span>
            )}
          </div>
          <div className="text-xs text-slate-500">
            {(bot.trades_per_day || 0).toFixed(2)} trades/day
          </div>
          {(bot.aggregate_running_days ?? 0) > 0 ? (
            <div className="text-[10px] text-slate-600" title={`Calendar days: ${(bot.calendar_days ?? 0).toFixed(1)}`}>
              {(bot.aggregate_running_days ?? 0).toFixed(1)}d active
            </div>
          ) : (bot.calendar_days ?? 0) > 0 ? (
            <div className="text-[10px] text-slate-600">
              {(bot.calendar_days ?? 0).toFixed(1)}d old
            </div>
          ) : null}
        </div>
      </td>

      {/* Win Rate */}
      <td className="hidden md:table-cell px-1 sm:px-2 py-2 text-right w-16">
        {(() => {
          const winRate = bot.win_rate || 0
          const closedCount = bot.closed_positions_count || 0
          const colorClass = closedCount === 0 ? 'text-slate-500' :
            winRate >= 70 ? 'text-green-400' :
            winRate >= 50 ? 'text-yellow-400' :
            'text-red-400'
          return (
            <span className={`text-sm font-medium whitespace-nowrap ${colorClass}`}>
              {closedCount === 0 ? '—' : `${winRate.toFixed(1)}%`}
            </span>
          )
        })()}
      </td>

      {/* PnL */}
      <td className="px-1 sm:px-2 py-2 text-right whitespace-nowrap">
        {(() => {
          const pnlUsd = bot.total_pnl_usd || 0
          const pnlBtc = bot.total_pnl_btc || 0
          const pnlPct = bot.total_pnl_percentage || 0
          const quoteCurrency = bot.quote_currency || 'BTC'
          const isUsd = quoteCurrency === 'USD'
          const primaryPnl = isUsd ? pnlUsd : pnlBtc
          const isPositive = primaryPnl > 0
          const isNegative = primaryPnl < 0
          const colorClass = isPositive ? 'text-green-400' : isNegative ? 'text-red-400' : 'text-slate-400'
          return (
            <div className="flex flex-col items-end text-xs">
              <span className={colorClass}>
                {isUsd ? formatUsd(pnlUsd) : `${pnlBtc.toFixed(8)} BTC`}
              </span>
              <span className={`${colorClass} opacity-60 text-[10px]`}>
                {isUsd ? `${pnlBtc.toFixed(8)} BTC` : formatUsd(pnlUsd)}
              </span>
              <span className={colorClass}>
                {pnlPct >= 0 ? '+' : ''}{pnlPct.toFixed(2)}%
              </span>
            </div>
          )
        })()}
      </td>

      {/* Projected PnL */}
      <td className="hidden lg:table-cell px-1 sm:px-2 py-2 text-right">
        {(() => {
          const calDailyUsd = bot.avg_daily_pnl_usd || 0
          const calDailyBtc = bot.avg_daily_pnl_btc || 0
          const activeDailyUsd = bot.avg_daily_pnl_usd_active || 0
          const activeDailyBtc = bot.avg_daily_pnl_btc_active || 0

          // Has meaningful active-day data (bot has run for at least 0.01 days)
          const hasActiveData = (bot.aggregate_running_days ?? 0) >= 0.01

          const dailyPnlUsd = useActiveRate && hasActiveData ? activeDailyUsd : calDailyUsd
          const dailyPnlBtc = useActiveRate && hasActiveData ? activeDailyBtc : calDailyBtc

          // Use simple linear projection (no compounding)
          const projectPnl = (days: number) => ({
            btc: dailyPnlBtc * days,
            usd: dailyPnlUsd * days
          })

          const daily = { btc: dailyPnlBtc, usd: dailyPnlUsd }
          const weekly = projectPnl(7)
          const monthly = projectPnl(30)
          const yearly = projectPnl(365)

          const projections = [
            { label: 'Day', data: daily, bg: 'bg-slate-900/50', border: 'border-slate-700/50', opacity: '' },
            { label: 'Week', data: weekly, bg: 'bg-slate-900/40', border: 'border-slate-700/40', opacity: 'opacity-90' },
            { label: 'Month', data: monthly, bg: 'bg-slate-900/30', border: 'border-slate-700/30', opacity: 'opacity-80' },
            { label: 'Year', data: yearly, bg: 'bg-slate-900/20', border: 'border-slate-700/20', opacity: 'opacity-70' },
          ]

          const isPositive = dailyPnlUsd > 0
          const isNegative = dailyPnlUsd < 0
          const colorClass = isPositive ? 'text-green-400' : isNegative ? 'text-red-400' : 'text-slate-400'

          const quoteCurrency = bot.quote_currency || 'BTC'
          const isUsd = quoteCurrency === 'USD'

          const renderBox = (projection: typeof projections[0]) => (
            <div className={`${colorClass} ${projection.bg} rounded px-2 py-0.5 border ${projection.border} ${projection.opacity}`}>
              <div className="font-medium text-slate-300 whitespace-nowrap">{projection.label}:</div>
              <div className="whitespace-nowrap">
                {isUsd ? formatUsd(projection.data.usd) : `${projection.data.btc.toFixed(8)} BTC`}
              </div>
              <div className="whitespace-nowrap opacity-60">
                {isUsd ? `${projection.data.btc.toFixed(8)} BTC` : formatUsd(projection.data.usd)}
              </div>
            </div>
          )

          return (
            <div className="flex items-start gap-1">
              <div className="text-[10px] flex-1 min-w-0">
                {/* Rate mode toggle (cal / active) — only shown when bot has run time */}
                {hasActiveData && (
                  <div className="flex justify-end mb-0.5">
                    <button
                      onClick={() => {
                        const next = !useActiveRate
                        setUseActiveRate(next)
                        try { localStorage.setItem('zenith-pnl-use-active-rate', String(next)) } catch { /* ignored */ }
                      }}
                      className={`text-[9px] px-1 py-0 rounded border transition-colors ${
                        useActiveRate
                          ? 'bg-blue-600/20 border-blue-500/50 text-blue-300'
                          : 'bg-slate-700/50 border-slate-600/50 text-slate-400 hover:text-slate-300'
                      }`}
                      title={useActiveRate
                        ? `Per active day (${(bot.aggregate_running_days ?? 0).toFixed(1)}d running) — click for calendar`
                        : `Per calendar day (${(bot.calendar_days ?? 0).toFixed(1)}d) — click for active`}
                    >
                      {useActiveRate ? 'active' : 'cal'}
                    </button>
                  </div>
                )}
                {isPnlExpanded ? (
                  // Show all boxes when expanded
                  <div className="space-y-1">
                    {projections.map((proj, idx) => (
                      <div key={idx}>
                        {renderBox(proj)}
                      </div>
                    ))}
                  </div>
                ) : (
                  // Show only current box when collapsed (carousel mode) with smooth transition
                  <div className="relative overflow-hidden" style={{ height: '50px' }}>
                    <div
                      className={isTransitioning ? 'transition-transform duration-500 ease-in-out' : ''}
                      style={{ transform: `translateY(-${currentTimeframeIndex * 50}px)` }}
                    >
                      {/* Render projections twice for infinite loop effect */}
                      {[...projections, ...projections].map((proj, idx) => (
                        <div key={idx} style={{ height: '50px' }} className="pr-1">
                          {renderBox(proj)}
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
              {/* Expand/collapse toggle */}
              <button
                onClick={() => {
                  setIsPnlExpanded(!isPnlExpanded)
                  // Reset carousel to first item when collapsing
                  if (isPnlExpanded) {
                    setCurrentTimeframeIndex(0)
                    setIsTransitioning(true)
                  }
                }}
                className="flex-shrink-0 p-0.5 bg-slate-700 hover:bg-slate-600 rounded text-slate-400 hover:text-slate-200 transition-colors"
                title={isPnlExpanded ? 'Collapse' : 'Expand all timeframes'}
              >
                {isPnlExpanded ? <ChevronUp className="w-3 h-3" /> : <ChevronDown className="w-3 h-3" />}
              </button>
            </div>
          )
        })()}
      </td>

      {/* Budget */}
      <td className="hidden lg:table-cell px-1 sm:px-2 py-2 w-20">
        {(() => {
          return (
            <div className="flex flex-col gap-0.5">
              <span className="text-sm text-emerald-400 font-medium whitespace-nowrap">
                {bot.budget_percentage}%
              </span>
              {/* Budget Utilization */}
              {bot.budget_utilization_percentage !== undefined && bot.budget_utilization_percentage > 0 && (
                <div className="text-[10px] text-slate-400 whitespace-nowrap">
                  {bot.budget_utilization_percentage.toFixed(1)}% in use
                </div>
              )}
            </div>
          )
        })()}
      </td>

      {/* Status Toggle */}
      <td className="px-1 sm:px-2 py-2 w-16">
        <div className="flex justify-center">
          {canWrite ? (
            <label className="relative inline-flex items-center cursor-pointer">
              <input
                type="checkbox"
                checked={bot.is_active}
                onChange={() => {
                  if (bot.is_active) {
                    stopBot.mutate(bot.id)
                  } else {
                    startBot.mutate(bot.id)
                  }
                }}
                className="sr-only peer"
              />
              <div className="w-11 h-6 bg-slate-700 peer-focus:outline-none peer-focus:ring-2 peer-focus:ring-blue-500 rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:border-slate-300 after:border after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-green-600"></div>
            </label>
          ) : (
            <span className={`inline-flex items-center px-2 py-0.5 rounded text-xs font-medium ${
              bot.is_active ? 'bg-green-600/20 text-green-400' : 'bg-slate-700/50 text-slate-400'
            }`}>
              {bot.is_active ? 'Active' : 'Stopped'}
            </span>
          )}
        </div>
      </td>

      {/* Actions */}
      <td className="px-1 sm:px-2 py-2">
        <div className="flex items-center justify-center gap-2">
          {botUsesAIIndicators(bot) && (
            <button
              onClick={() => setAiLogsBotId(bot.id)}
              className="p-1.5 bg-purple-600/20 hover:bg-purple-600/30 text-purple-400 rounded transition-colors"
              title="View AI Reasoning Logs"
            >
              <Brain className="w-4 h-4" />
            </button>
          )}
          {botUsesNonAIIndicators(bot) && (
            <button
              onClick={() => setIndicatorLogsBotId(bot.id)}
              className="p-1.5 bg-cyan-600/20 hover:bg-cyan-600/30 text-cyan-400 rounded transition-colors"
              title="View Indicator Logs"
            >
              <BarChart2 className="w-4 h-4" />
            </button>
          )}
          {botUsesBullFlagIndicator(bot) && (
            <button
              onClick={() => setScannerLogsBotId(bot.id)}
              className="p-1.5 bg-blue-600/20 hover:bg-blue-600/30 text-blue-400 rounded transition-colors"
              title="View Scanner Logs"
            >
              <ScanLine className="w-4 h-4" />
            </button>
          )}


          {/* More Actions Menu */}
          <div className="relative">
            <button
              ref={menuButtonRef}
              onClick={() => setOpenMenuId(openMenuId === bot.id ? null : bot.id)}
              className="p-1.5 bg-slate-700 hover:bg-slate-600 rounded transition-colors"
              title="More actions"
            >
              <MoreVertical className="w-4 h-4" />
            </button>

            {/* Dropdown Menu - fixed positioning to escape overflow:hidden */}
            {openMenuId === bot.id && menuPosition && (
              <div
                className="fixed w-48 bg-slate-800 rounded-lg shadow-lg border border-slate-700 z-50 max-h-[80vh] overflow-y-auto"
                style={{ top: menuPosition.top, left: menuPosition.left, maxHeight: window.innerHeight - menuPosition.top - 8 }}
              >
                <button
                  onClick={() => {
                    handleOpenEdit(bot)
                    setOpenMenuId(null)
                  }}
                  className="w-full flex items-center space-x-2 px-4 py-2 hover:bg-slate-700 text-left rounded-t-lg transition-colors"
                >
                  {canWrite ? <Edit className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                  <span>{canWrite ? 'Edit Bot' : 'View Bot'}</span>
                </button>
                {canWrite && (
                  <button
                    onClick={() => {
                      cloneBot.mutate(bot.id)
                      setOpenMenuId(null)
                    }}
                    className="w-full flex items-center space-x-2 px-4 py-2 hover:bg-slate-700 text-left transition-colors"
                  >
                    <Copy className="w-4 h-4 text-blue-400" />
                    <span>Clone Bot</span>
                  </button>
                )}
                <button
                  onClick={() => {
                    // Export bot configuration to JSON file
                    // Note: exchange_type is NOT exported - importer's account type will be used
                    const exportData = {
                      name: bot.name,
                      description: bot.description,
                      strategy_type: bot.strategy_type,
                      strategy_config: bot.strategy_config,
                      product_id: bot.product_id,
                      product_ids: bot.product_ids,
                      split_budget_across_pairs: bot.split_budget_across_pairs,
                      budget_percentage: bot.budget_percentage,
                    }
                    const blob = new Blob([JSON.stringify(exportData, null, 2)], { type: 'application/json' })
                    const url = URL.createObjectURL(blob)
                    const a = document.createElement('a')
                    a.href = url
                    a.download = `${bot.name.replace(/[^a-z0-9]/gi, '_')}_bot.json`
                    a.click()
                    URL.revokeObjectURL(url)
                    setOpenMenuId(null)
                  }}
                  className="w-full flex items-center space-x-2 px-4 py-2 hover:bg-slate-700 text-left transition-colors"
                >
                  <Download className="w-4 h-4 text-blue-400" />
                  <span>Export to File</span>
                </button>
                <button
                  onClick={async () => {
                    // Copy bot configuration to clipboard
                    // Note: exchange_type is NOT exported - importer's account type will be used
                    const exportData = {
                      name: bot.name,
                      description: bot.description,
                      strategy_type: bot.strategy_type,
                      strategy_config: bot.strategy_config,
                      product_id: bot.product_id,
                      product_ids: bot.product_ids,
                      split_budget_across_pairs: bot.split_budget_across_pairs,
                      budget_percentage: bot.budget_percentage,
                    }
                    try {
                      await navigator.clipboard.writeText(JSON.stringify(exportData, null, 2))
                      addToast({
                        type: 'success',
                        title: 'Copied to Clipboard',
                        message: `"${bot.name}" config ready to share`,
                      })
                    } catch {
                      addToast({
                        type: 'error',
                        title: 'Copy Failed',
                        message: 'Could not access clipboard',
                      })
                    }
                    setOpenMenuId(null)
                  }}
                  className="w-full flex items-center space-x-2 px-4 py-2 hover:bg-slate-700 text-left transition-colors"
                >
                  <Clipboard className="w-4 h-4 text-green-400" />
                  <span>Copy to Clipboard</span>
                </button>

                {/* Copy to Account - show if there are other accounts to copy to */}
                {canWrite && (() => {
                  // Get accounts other than the current one
                  const targetAccounts = accounts.filter(acc => acc.id !== currentAccountId && acc.is_active)

                  if (targetAccounts.length === 0) return null

                  return (
                    <>
                      <div className="border-t border-slate-600 my-1"></div>
                      {targetAccounts.map((targetAccount) => (
                        <button
                          key={targetAccount.id}
                          onClick={() => {
                            copyToAccount.mutate({ id: bot.id, targetAccountId: targetAccount.id })
                            setOpenMenuId(null)
                          }}
                          className="w-full flex items-center space-x-2 px-4 py-2 hover:bg-slate-700 text-left transition-colors"
                        >
                          <ArrowRightLeft className="w-4 h-4 text-purple-400" />
                          <span>Copy to {targetAccount.name}</span>
                          {targetAccount.is_paper_trading && (
                            <span className="text-xs text-slate-400">(Paper)</span>
                          )}
                        </button>
                      ))}
                    </>
                  )
                })()}

                {/* Manual-sync link actions */}
                {canWrite && onLinkBot && (
                  <>
                    <div className="border-t border-slate-600 my-1"></div>
                    <button
                      onClick={() => {
                        onLinkBot(bot)
                        setOpenMenuId(null)
                      }}
                      className="w-full flex items-center space-x-2 px-4 py-2 hover:bg-slate-700 text-left transition-colors"
                    >
                      <Link2 className="w-4 h-4 text-teal-400" />
                      <span>Link to Account…</span>
                    </button>
                    {isBotLinked(bot) && onSyncBot && (
                      <button
                        onClick={() => {
                          onSyncBot(bot)
                          setOpenMenuId(null)
                        }}
                        className="w-full flex items-center space-x-2 px-4 py-2 hover:bg-slate-700 text-left transition-colors"
                      >
                        <RefreshCw className="w-4 h-4 text-teal-400" />
                        <span>Sync to Linked…</span>
                      </button>
                    )}
                    {isBotLinked(bot) && onUnlinkBot && (
                      <button
                        onClick={() => {
                          onUnlinkBot(bot)
                          setOpenMenuId(null)
                        }}
                        className="w-full flex items-center space-x-2 px-4 py-2 hover:bg-slate-700 text-left transition-colors"
                      >
                        <Unlink className="w-4 h-4 text-slate-400" />
                        <span>Unlink</span>
                      </button>
                    )}
                  </>
                )}

                {/* Separator if bot has open positions and user can write */}
                {canWrite && (bot.open_positions_count ?? 0) > 0 && (
                  <div className="border-t border-slate-600 my-1"></div>
                )}

                {/* Cancel All Positions */}
                {canWrite && (bot.open_positions_count ?? 0) > 0 && (
                  <button
                    onClick={async () => {
                      setOpenMenuId(null)
                      if (await confirm({
                        title: 'Cancel All Deals',
                        message: `Cancel all ${bot.open_positions_count} open position(s) for "${bot.name}"?\n\nThis will mark them as CANCELLED without selling. Your holdings will remain as-is (no P&L impact).\n\nThis action cannot be undone.`,
                        variant: 'danger',
                        confirmLabel: 'Cancel All',
                      })) {
                        cancelAllPositions.mutate(bot.id)
                      }
                    }}
                    className="w-full flex items-center space-x-2 px-4 py-2 hover:bg-slate-700 text-left transition-colors"
                  >
                    <XCircle className="w-4 h-4 text-orange-400" />
                    <span>Cancel All Deals</span>
                  </button>
                )}

                {/* Sell All Positions at Market Price */}
                {canWrite && (bot.open_positions_count ?? 0) > 0 && (
                  <button
                    onClick={async () => {
                      setOpenMenuId(null)
                      if (await confirm({
                        title: 'Sell All at Market',
                        message: `Sell all ${bot.open_positions_count} position(s) for "${bot.name}" at MARKET price?\n\nThis will immediately close all positions and realize gains/losses.\n\nThis action cannot be undone.`,
                        variant: 'danger',
                        confirmLabel: 'Sell All',
                      })) {
                        sellAllPositions.mutate(bot.id)
                      }
                    }}
                    className="w-full flex items-center space-x-2 px-4 py-2 hover:bg-slate-700 text-left transition-colors"
                  >
                    <DollarSign className="w-4 h-4 text-yellow-400" />
                    <span>Sell All at Market</span>
                  </button>
                )}

                {canWrite && (
                  <button
                    onClick={() => {
                      handleDelete(bot)
                      setOpenMenuId(null)
                    }}
                    disabled={bot.is_active}
                    className="w-full flex items-center space-x-2 px-4 py-2 hover:bg-slate-700 text-left rounded-b-lg transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    <Trash2 className="w-4 h-4 text-red-400" />
                    <span>Delete Bot</span>
                  </button>
                )}
              </div>
            )}
          </div>
        </div>
      </td>
    </tr>
  )
})
