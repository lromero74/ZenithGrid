import { useState, useEffect, useMemo, memo, lazy, Suspense } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { getDaysForTimeRange, type TimeRange } from '../components/trading/accountValueChartData'
import { rateDenominator, projectedRatePct, rateUnavailableReason, periodCapitalBasis, periodStartSnapshot, compoundedReturnUsd, parseRateBasis, RATE_BASIS_STORAGE_KEY, DEFAULT_RATE_BASIS, type RateBasis } from '../utils/projectedRate'
import { botsApi, positionsApi, authFetch, transfersApi, accountValueApi } from '../services/api'
import { formatUsd } from '../utils/numberFormat'
import {
  TrendingUp,
  TrendingDown,
  DollarSign,
  Play,
  Square,
  Bot as BotIcon,
  Target,
  Award,
  Clock,
  Building2,
  Wallet,
  Shield,
  AlertTriangle
} from 'lucide-react'
import { Bot } from '../types'
import { format } from 'date-fns'
import { useNavigate } from 'react-router-dom'
import { useAccount, getChainName } from '../contexts/AccountContext'
import { useNotifications } from '../contexts/NotificationContext'
import { LoadingSpinner } from '../components/shared/LoadingSpinner'
import { usePermission } from '../hooks/usePermission'
import { useAccountValueSummary } from '../hooks/useAccountValueSummary'
import { SpeculativeBucketCard } from '../components/dashboard/SpeculativeBucketCard'

const AccountValueChart = lazy(() =>
  import('../components/trading/AccountValueChart').then((module) => ({ default: module.AccountValueChart }))
)
const MarketSentimentCards = lazy(() =>
  import('../components/trading/MarketSentimentCards').then((module) => ({ default: module.MarketSentimentCards }))
)

const DEFERRED_DASHBOARD_QUERIES_DELAY_MS = 2000

const PROJECTION_BASES = ['7d', '14d', '30d', '3m', '6m', '1y', 'all'] as const
type ProjectionBasis = (typeof PROJECTION_BASES)[number]

/** Stored projection-basis pref, validated like parseRateBasis; garbage/missing -> '7d'. */
function parseProjectionBasis(raw: string | null | undefined): ProjectionBasis {
  return (PROJECTION_BASES as readonly string[]).includes(raw ?? '')
    ? (raw as ProjectionBasis)
    : '7d'
}

function formatCrypto(amount: number | undefined | null, decimals: number = 8): string {
  return (amount ?? 0).toFixed(decimals)
}

type Page = 'dashboard' | 'bots' | 'positions' | 'portfolio' | 'charts' | 'strategies' | 'settings'

interface DashboardProps {
  onNavigate: (page: Page) => void
}

export default function Dashboard({ onNavigate }: DashboardProps) {
  const { selectedAccount } = useAccount()
  const { summary: accountValueSummary } = useAccountValueSummary({ selectedAccount })
  const [deferredQueriesEnabled, setDeferredQueriesEnabled] = useState(false)

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDeferredQueriesEnabled(true)
    }, DEFERRED_DASHBOARD_QUERIES_DELAY_MS)

    return () => window.clearTimeout(timer)
  }, [])

  const [showStoppedBots, setShowStoppedBots] = useState(() => {
    try { return localStorage.getItem('zenith-show-stopped-bots') !== 'false' } catch { return true }
  })
  useEffect(() => { try { localStorage.setItem('zenith-show-stopped-bots', String(showStoppedBots)) } catch { /* ignored */ } }, [showStoppedBots])

  const [projectionBasis, setProjectionBasis] = useState<ProjectionBasis>(() => {
    try { return parseProjectionBasis(localStorage.getItem('zenith-bots-projection-basis')) } catch { return '7d' }
  })
  useEffect(() => { try { localStorage.setItem('zenith-bots-projection-basis', projectionBasis) } catch { /* ignored */ } }, [projectionBasis])

  // Dashboard poll intervals are staggered (30/33/36/39/42s) so the queries
  // drift apart instead of firing as a 5-request burst every 30 seconds
  // (worst on tab restore, when all of them refetch at once).

  // Fetch all bots with projection data (filtered by account if selected)
  const { data: bots = [] } = useQuery({
    queryKey: ['dashboard-bots', selectedAccount?.id, projectionBasis],
    queryFn: () => botsApi.getAll(projectionBasis, selectedAccount?.id),
    refetchInterval: 30000,
    staleTime: 15000,
  })

  // Fetch open positions for active deals count
  const { data: openPositions = [] } = useQuery({
    queryKey: ['open-positions', selectedAccount?.id],
    queryFn: () => positionsApi.getAll('open', 100, selectedAccount?.id),
    refetchInterval: 33000,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: false,
  })

  // Fetch recent closed positions for the recent-deals list only.
  // Profit/win-rate metrics come from the backend-owned completed/stats
  // aggregate below, not from summing this list (FE M1).
  const { data: closedPositions = [] } = useQuery({
    queryKey: ['closed-positions', selectedAccount?.id],
    queryFn: () => positionsApi.getAll('closed', 100, selectedAccount?.id),
    refetchInterval: 36000,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: false,
  })

  // Backend-owned profit / win-rate aggregate (SQL aggregation over all
  // closed positions of the account; manual closes excluded by design).
  const { data: completedStats } = useQuery({
    queryKey: ['completed-stats', selectedAccount?.id],
    queryFn: () => positionsApi.getCompletedStats(selectedAccount?.id),
    refetchInterval: 37500,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: false,
  })

  // Combine for recent deals display (memoized to avoid spread on every render)
  const allPositions = useMemo(() => [...openPositions, ...closedPositions], [openPositions, closedPositions])

  // Fetch bidirectional bot reservations
  const { data: reservations } = useQuery({
    queryKey: ['account-reservations', selectedAccount?.id],
    queryFn: async () => {
      if (!selectedAccount) return null
      const response = await authFetch(`/api/account-value/reservations?account_id=${selectedAccount.id}`)
      if (!response.ok) throw new Error('Failed to fetch reservations')
      return response.json()
    },
    enabled: deferredQueriesEnabled && !!selectedAccount,
    refetchInterval: 39000,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: false,
    staleTime: 15000,
  })

  const [rateBasis, setRateBasis] = useState<RateBasis>(() => {
    try { return parseRateBasis(localStorage.getItem(RATE_BASIS_STORAGE_KEY)) } catch { return DEFAULT_RATE_BASIS }
  })
  useEffect(() => { try { localStorage.setItem(RATE_BASIS_STORAGE_KEY, rateBasis) } catch { /* ignored */ } }, [rateBasis])

  const [chartRange, setChartRange] = useState<TimeRange>('all')
  // "Net deposits" basis follows the Account Value chart's selected range: value at the start of
  // that period + net transfers within it. Same query key as the chart, so the history is shared.
  const includePaperTrading = selectedAccount?.is_paper_trading || false
  const { data: periodHistory } = useQuery({
    queryKey: ['account-value-history', chartRange, includePaperTrading, selectedAccount?.id],
    queryFn: () => accountValueApi.getHistory(getDaysForTimeRange(chartRange), includePaperTrading, selectedAccount?.id),
    enabled: deferredQueriesEnabled && !!selectedAccount?.id,
    refetchInterval: 300000,
  })
  const periodStart = useMemo(() => periodStartSnapshot(periodHistory), [periodHistory])
  // Net transfers within the period, for the SELECTED account only (account-scoped)
  const { data: netDepositSummary } = useQuery({
    queryKey: ['transfer-net-deposits', selectedAccount?.id, periodStart?.date],
    queryFn: () => transfersApi.getSummary({ account_id: selectedAccount?.id, start: periodStart?.date }),
    enabled: deferredQueriesEnabled && !!selectedAccount?.id && !!periodStart,
    staleTime: 300000,
    refetchOnWindowFocus: false,
  })
  const netDepositsUsd = periodStart
    ? periodCapitalBasis(periodStart.total_value_usd, netDepositSummary?.net_deposits_usd)
    : undefined

  // Fetch recent deposit/withdrawal summary for deposit note
  const { data: transferSummary } = useQuery({
    queryKey: ['transfer-recent-summary', selectedAccount?.id],
    queryFn: () => transfersApi.getRecentSummary(selectedAccount?.id),
    enabled: deferredQueriesEnabled,
    staleTime: 300000, // 5 minutes
    refetchOnWindowFocus: false,
  })

  // Fetch PropGuard status for prop firm accounts
  const isPropFirm = !!selectedAccount?.prop_firm
  const { data: propGuardStatus } = useQuery({
    queryKey: ['propguard-status', selectedAccount?.id],
    queryFn: async () => {
      if (!selectedAccount?.id) return null
      const response = await authFetch(`/api/propguard/${selectedAccount.id}/status`)
      if (!response.ok) return null
      return response.json()
    },
    enabled: deferredQueriesEnabled && isPropFirm && !!selectedAccount?.id,
    refetchInterval: 42000,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: false,
  })

  const activeBots = useMemo(() => bots.filter(bot => bot.is_active), [bots])
  const inactiveBots = useMemo(() => bots.filter(bot => !bot.is_active), [bots])

  // Profit metrics are the backend's completed/stats aggregate (FE M1) —
  // the same numbers the Positions page shows, computed in SQL over every
  // closed position instead of a capped client-side sum.
  const totalProfitUSD = completedStats?.total_profit_usd ?? 0
  const totalProfitBTC = completedStats?.total_profit_btc ?? 0
  const winRate = completedStats?.win_rate ?? 0
  const profitableCount = completedStats?.winning_trades ?? 0
  const totalClosedDeals = completedStats?.total_trades ?? 0

  // Recent deals (last 5) — memoized to avoid O(n log n) sort on every render
  const recentDeals = useMemo(
    () => [...allPositions]
      .sort((a, b) => new Date(b.opened_at).getTime() - new Date(a.opened_at).getTime())
      .slice(0, 5),
    [allPositions]
  )

  // Pre-compute portfolio projection values (extracted from inline IIFE for memoization)
  const projections = useMemo(() => {
    if (bots.length === 0) return null
    const filteredBots = bots.filter((b: Bot) => showStoppedBots || b.is_active)
    const totalDailyPnl = filteredBots.reduce((sum: number, bot: Bot) => sum + (bot.avg_daily_pnl_usd || 0), 0)
    const denom = rateDenominator(rateBasis, netDepositsUsd, accountValueSummary?.total_usd_value)
    const rate = (pnl: number) => projectedRatePct(pnl, denom)
    const projectPnl = (days: number) => totalDailyPnl * days
    const isPositive = totalDailyPnl > 0
    const isNegative = totalDailyPnl < 0
    const colorClass = isPositive ? 'text-green-400' : isNegative ? 'text-red-400' : 'text-slate-400'
    const prefix = isPositive ? '+' : ''
    const pctPrefix = isPositive ? '+' : ''
    const fmtPct = (pct: number | null) => pct === null ? '\u2014' : `${pctPrefix}${pct.toFixed(2)}`
    // Compounding honors the selected rate basis (T-compound-basis): rate and
    // percent use the same denominator as the straight row, so same-basis
    // compounded % is always >= straight % for non-negative drift.
    const compoundReturn = (days: number) => (denom === null ? null : compoundedReturnUsd(totalDailyPnl, denom, days))
    const compoundPct = (days: number) => {
      const c = compoundReturn(days)
      return c === null ? null : projectedRatePct(c, denom)
    }
    const fmtComp = (c: number | null) => c === null ? '\u2014' : `${prefix}$${c.toFixed(2)}`
    return {
      totalDailyPnl, colorClass, prefix, fmtPct, fmtComp,
      rateUnavailable: denom === null,
      compUnavailable: compoundReturn(1) === null,
      dailyPct: rate(totalDailyPnl),
      totalWeeklyPnl: projectPnl(7),
      totalMonthlyPnl: projectPnl(30),
      totalQuarterlyPnl: projectPnl(90),
      totalYearlyPnl: projectPnl(365),
      totalTwoYearPnl: projectPnl(730),
      totalFiveYearPnl: projectPnl(1825),
      weeklyPct: rate(projectPnl(7)),
      monthlyPct: rate(projectPnl(30)),
      quarterlyPct: rate(projectPnl(90)),
      yearlyPct: rate(projectPnl(365)),
      twoYearPct: rate(projectPnl(730)),
      fiveYearPct: rate(projectPnl(1825)),
      compDaily: compoundReturn(1),
      compWeekly: compoundReturn(7),
      compMonthly: compoundReturn(30),
      compQuarterly: compoundReturn(90),
      compYearly: compoundReturn(365),
      compTwoYear: compoundReturn(730),
      compFiveYear: compoundReturn(1825),
      compDailyPct: compoundPct(1),
      compWeeklyPct: compoundPct(7),
      compMonthlyPct: compoundPct(30),
      compQuarterlyPct: compoundPct(90),
      compYearlyPct: compoundPct(365),
      compTwoYearPct: compoundPct(730),
      compFiveYearPct: compoundPct(1825),
    }
  }, [bots, showStoppedBots, accountValueSummary, rateBasis, netDepositsUsd])

  const rateTitle = projections?.rateUnavailable
    ? rateUnavailableReason(rateBasis, {
      basisUsd: netDepositsUsd, startValueUsd: periodStart?.total_value_usd, netTransfersUsd: netDepositSummary?.net_deposits_usd,
    }, formatUsd) : undefined
  // Same basis as the straight row now: one shared tooltip.
  const compTitle = rateTitle

  const formatCurrency = formatUsd

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-3">
          {selectedAccount?.type === 'dex' ? (
            <Wallet className="w-8 h-8 text-orange-400" />
          ) : (
            <Building2 className="w-8 h-8 text-blue-400" />
          )}
          <div>
            <h2 className="text-3xl font-bold text-white">Dashboard</h2>
            <p className="text-slate-400 text-sm mt-1">
              {selectedAccount && (
                <span className="text-slate-300">{selectedAccount.name}</span>
              )}
              {selectedAccount?.type === 'dex' && selectedAccount.chain_id && (
                <span className="text-slate-500"> ({getChainName(selectedAccount.chain_id)})</span>
              )}
              {selectedAccount && ' • '}
              {activeBots.length} active bot{activeBots.length !== 1 ? 's' : ''} • {openPositions.length} open deal{openPositions.length !== 1 ? 's' : ''}
            </p>
          </div>
        </div>
      </div>

      {/* Market Sentiment */}
      <Suspense fallback={<div className="bg-slate-800 rounded-lg border border-slate-700 p-6"><LoadingSpinner /></div>}>
        <MarketSentimentCards isUserEngaged={false} />
      </Suspense>

      {/* Performance Metrics */}
      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
        {/* Total Profit */}
        <div className="bg-slate-800 rounded-lg p-6 border border-slate-700">
          <div className="flex items-center justify-between mb-2">
            <p className="text-slate-400 text-sm font-medium">Total Profit</p>
            {totalProfitUSD >= 0 ? (
              <TrendingUp className="w-5 h-5 text-green-500" />
            ) : (
              <TrendingDown className="w-5 h-5 text-red-500" />
            )}
          </div>
          <p className={`text-2xl font-bold ${totalProfitUSD >= 0 ? 'text-green-400' : 'text-red-400'}`}>
            {totalProfitUSD >= 0 ? '+' : ''}{formatCurrency(totalProfitUSD)}
          </p>
          {totalProfitBTC !== 0 && (
            <p className={`text-sm mt-1 ${totalProfitBTC >= 0 ? 'text-green-400/70' : 'text-red-400/70'}`}>
              {totalProfitBTC >= 0 ? '+' : ''}{formatCrypto(totalProfitBTC, 8)} BTC
            </p>
          )}
        </div>

        {/* Win Rate */}
        <div className="bg-slate-800 rounded-lg p-6 border border-slate-700">
          <div className="flex items-center justify-between mb-2">
            <p className="text-slate-400 text-sm font-medium">Win Rate</p>
            <Award className="w-5 h-5 text-blue-500" />
          </div>
          <p className="text-2xl font-bold text-white">
            {winRate.toFixed(1)}%
          </p>
          <p className="text-sm text-slate-400 mt-1">
            {profitableCount} / {totalClosedDeals} deals
          </p>
        </div>

        {/* Active Deals */}
        <div className="bg-slate-800 rounded-lg p-6 border border-slate-700">
          <div className="flex items-center justify-between mb-2">
            <p className="text-slate-400 text-sm font-medium">Active Deals</p>
            <Target className="w-5 h-5 text-orange-500" />
          </div>
          <p className="text-2xl font-bold text-white">
            {openPositions.length}
          </p>
          <p className="text-sm text-slate-400 mt-1">
            {totalClosedDeals} closed
          </p>
        </div>

        {/* Account Value */}
        <div className="bg-slate-800 rounded-lg p-6 border border-slate-700">
          <div className="flex items-center justify-between mb-2">
            <p className="text-slate-400 text-sm font-medium">Account Value</p>
            <DollarSign className="w-5 h-5 text-green-500" />
          </div>
          {!accountValueSummary ? (
            <>
              <div className="h-8 w-36 bg-slate-700 rounded animate-pulse" />
              <div className="h-5 w-20 bg-slate-700 rounded animate-pulse mt-1" />
            </>
          ) : (
            <>
              <p className="text-2xl font-bold text-white">
                {formatCrypto(accountValueSummary?.total_btc_value || 0, 6)} BTC
              </p>
              <p className="text-sm text-slate-400 mt-1">
                {formatCurrency(accountValueSummary?.total_usd_value || 0)}
              </p>
              {accountValueSummary.is_stale && (
                <p className="text-xs text-slate-500 mt-1">
                  {accountValueSummary.is_refreshing ? 'Refreshing live total...' : 'Using recent snapshot'}
                </p>
              )}
            </>
          )}

          {/* Bidirectional Reservations Breakdown */}
          {reservations && (reservations.reserved_usd > 0 || reservations.reserved_btc > 0) && (
            <div className="mt-3 pt-3 border-t border-slate-700 space-y-1.5">
              <div className="flex justify-between items-center text-xs">
                <span className="text-slate-500">Available USD:</span>
                <span className="text-white font-mono">{formatCurrency(reservations.available_usd)}</span>
              </div>
              <div className="flex justify-between items-center text-xs">
                <span className="text-slate-500">Reserved (Grid):</span>
                <span className="text-yellow-400 font-mono">{formatCurrency(reservations.reserved_usd)}</span>
              </div>
              <div className="flex justify-between items-center text-xs mt-2 pt-2 border-t border-slate-700/50">
                <span className="text-slate-500">Available BTC:</span>
                <span className="text-white font-mono">{formatCrypto(reservations.available_btc, 8)} BTC</span>
              </div>
              <div className="flex justify-between items-center text-xs">
                <span className="text-slate-500">Reserved (Grid):</span>
                <span className="text-yellow-400 font-mono">{formatCrypto(reservations.reserved_btc, 8)} BTC</span>
              </div>
            </div>
          )}
        </div>
      </div>

      {/* PropGuard Status (prop firm accounts only) */}
      {isPropFirm && propGuardStatus && (
        <div className={`rounded-lg p-4 border ${propGuardStatus.is_killed ? 'bg-red-900/20 border-red-700/50' : 'bg-slate-800 border-slate-700'}`}>
          <div className="flex items-center gap-2 mb-3">
            <Shield className={`w-5 h-5 ${propGuardStatus.is_killed ? 'text-red-400' : 'text-green-400'}`} />
            <span className="text-sm font-semibold text-white">PropGuard</span>
            <span className="px-1.5 py-0.5 text-[10px] font-medium bg-purple-500/20 text-purple-300 rounded">
              {(selectedAccount?.prop_firm || '').toUpperCase()}
            </span>
            <span className={`px-1.5 py-0.5 text-[10px] font-bold rounded ${propGuardStatus.is_killed ? 'bg-red-500/20 text-red-300 animate-pulse' : 'bg-green-500/20 text-green-300'}`}>
              {propGuardStatus.is_killed ? 'KILLED' : 'ACTIVE'}
            </span>
          </div>

          {propGuardStatus.is_killed && propGuardStatus.kill_reason && (
            <div className="flex items-center gap-2 mb-3 p-2 bg-red-900/30 rounded text-xs text-red-300">
              <AlertTriangle className="w-4 h-4 flex-shrink-0" />
              <span>{propGuardStatus.kill_reason}</span>
            </div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-4 gap-4">
            <div>
              <p className="text-slate-400 text-xs">Equity</p>
              <p className="text-white font-mono text-sm">{formatCurrency(propGuardStatus.current_equity || 0)}</p>
            </div>
            <div>
              <p className="text-slate-400 text-xs">Initial Deposit</p>
              <p className="text-slate-300 font-mono text-sm">{formatCurrency(propGuardStatus.initial_deposit || 0)}</p>
            </div>
            <div>
              <p className="text-slate-400 text-xs">Daily Drawdown</p>
              <p className={`font-mono text-sm ${(propGuardStatus.daily_drawdown_pct || 0) > (propGuardStatus.daily_drawdown_limit || 4.5) * 0.8 ? 'text-red-400' : (propGuardStatus.daily_drawdown_pct || 0) > (propGuardStatus.daily_drawdown_limit || 4.5) * 0.5 ? 'text-yellow-400' : 'text-green-400'}`}>
                {(propGuardStatus.daily_drawdown_pct || 0).toFixed(2)}% / {(propGuardStatus.daily_drawdown_limit || 4.5)}%
              </p>
            </div>
            <div>
              <p className="text-slate-400 text-xs">Total Drawdown</p>
              <p className={`font-mono text-sm ${(propGuardStatus.total_drawdown_pct || 0) > (propGuardStatus.total_drawdown_limit || 9.0) * 0.8 ? 'text-red-400' : (propGuardStatus.total_drawdown_pct || 0) > (propGuardStatus.total_drawdown_limit || 9.0) * 0.5 ? 'text-yellow-400' : 'text-green-400'}`}>
                {(propGuardStatus.total_drawdown_pct || 0).toFixed(2)}% / {(propGuardStatus.total_drawdown_limit || 9.0)}%
              </p>
            </div>
          </div>
        </div>
      )}

      {/* Portfolio Totals - Projected PnL */}
      {projections && (
          <div className="bg-slate-800 rounded-lg border border-slate-700 overflow-hidden">
            <div className="flex items-center justify-between px-2 sm:px-4 py-2 bg-slate-900">
              <span className="text-sm font-medium text-slate-400">Portfolio Totals</span>
              <div className="flex items-center space-x-2">
                <select
                  value={projectionBasis}
                  onChange={(e) => setProjectionBasis(parseProjectionBasis(e.target.value))}
                  className="bg-slate-700 text-xs text-slate-300 px-2 py-1 rounded border border-slate-600 font-normal"
                  title="Projection basis period"
                >
                  <option value="7d">7d basis</option>
                  <option value="14d">14d basis</option>
                  <option value="30d">30d basis</option>
                  <option value="3m">3m basis</option>
                  <option value="6m">6m basis</option>
                  <option value="1y">1y basis</option>
                  <option value="all">All-time basis</option>
                </select>
                <select
                  value={rateBasis}
                  onChange={(e) => setRateBasis(parseRateBasis(e.target.value))}
                  className="bg-slate-700 text-xs text-slate-300 px-2 py-1 rounded border border-slate-600 font-normal"
                  title="Rate based on"
                  aria-label="Rate based on"
                >
                  <option value="net_deposits">Net deposits (chart period)</option>
                  <option value="current_value">Rate: Current value</option>
                </select>
              </div>
            </div>
            <div className="overflow-x-auto">
            <table className="w-full">
              <thead className="bg-slate-900">
                <tr>
                  <th className="text-left px-2 sm:px-4 py-2 text-sm font-medium text-slate-400"></th>
                  <th className="text-right px-2 sm:px-4 py-2 text-sm font-medium text-slate-400">Daily</th>
                  <th className="hidden sm:table-cell text-right px-2 sm:px-4 py-2 text-sm font-medium text-slate-400">Weekly</th>
                  <th className="text-right px-2 sm:px-4 py-2 text-sm font-medium text-slate-400">Monthly</th>
                  <th className="hidden sm:table-cell text-right px-2 sm:px-4 py-2 text-sm font-medium text-slate-400">Quarterly</th>
                  <th className="hidden sm:table-cell text-right px-2 sm:px-4 py-2 text-sm font-medium text-slate-400">Yearly</th>
                  <th className="hidden lg:table-cell text-right px-2 sm:px-4 py-2 text-sm font-medium text-slate-400">2-Year</th>
                  <th className="hidden lg:table-cell text-right px-2 sm:px-4 py-2 text-sm font-medium text-slate-400">5-Year</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td className="px-2 sm:px-4 py-2 text-sm font-semibold text-slate-300">Projected PnL</td>
                  <td className={`px-2 sm:px-4 py-2 text-right text-lg font-bold ${projections.colorClass}`}>
                    {projections.prefix}${projections.totalDailyPnl.toFixed(2)}
                    <span className="text-xs ml-1 text-slate-400" title={rateTitle}>({projections.fmtPct(projections.dailyPct)}%)</span>
                  </td>
                  <td className={`hidden sm:table-cell px-2 sm:px-4 py-2 text-right text-lg font-bold ${projections.colorClass}`}>
                    {projections.prefix}${projections.totalWeeklyPnl.toFixed(2)}
                    <span className="text-xs ml-1 text-slate-400" title={rateTitle}>({projections.fmtPct(projections.weeklyPct)}%)</span>
                  </td>
                  <td className={`px-2 sm:px-4 py-2 text-right text-lg font-bold ${projections.colorClass}`}>
                    {projections.prefix}${projections.totalMonthlyPnl.toFixed(2)}
                    <span className="text-xs ml-1 text-slate-400" title={rateTitle}>({projections.fmtPct(projections.monthlyPct)}%)</span>
                  </td>
                  <td className={`hidden sm:table-cell px-2 sm:px-4 py-2 text-right text-lg font-bold ${projections.colorClass}`}>
                    {projections.prefix}${projections.totalQuarterlyPnl.toFixed(2)}
                    <span className="text-xs ml-1 text-slate-400" title={rateTitle}>({projections.fmtPct(projections.quarterlyPct)}%)</span>
                  </td>
                  <td className={`hidden sm:table-cell px-2 sm:px-4 py-2 text-right text-lg font-bold ${projections.colorClass}`}>
                    {projections.prefix}${projections.totalYearlyPnl.toFixed(2)}
                    <span className="text-xs ml-1 text-slate-400" title={rateTitle}>({projections.fmtPct(projections.yearlyPct)}%)</span>
                  </td>
                  <td className={`hidden lg:table-cell px-2 sm:px-4 py-2 text-right text-lg font-bold ${projections.colorClass}`}>
                    {projections.prefix}${projections.totalTwoYearPnl.toFixed(2)}
                    <span className="text-xs ml-1 text-slate-400" title={rateTitle}>({projections.fmtPct(projections.twoYearPct)}%)</span>
                  </td>
                  <td className={`hidden lg:table-cell px-2 sm:px-4 py-2 text-right text-lg font-bold ${projections.colorClass}`}>
                    {projections.prefix}${projections.totalFiveYearPnl.toFixed(2)}
                    <span className="text-xs ml-1 text-slate-400" title={rateTitle}>({projections.fmtPct(projections.fiveYearPct)}%)</span>
                  </td>
                </tr>
                <tr>
                  <td className="px-2 sm:px-4 py-1 text-sm text-slate-400">Compounded</td>
                  <td className={`px-2 sm:px-4 py-1 text-right text-sm ${projections.colorClass}`}>
                    {projections.fmtComp(projections.compDaily)}
                    <span className="text-xs ml-1 text-slate-500" title={compTitle}>({projections.fmtPct(projections.compDailyPct)}%)</span>
                  </td>
                  <td className={`hidden sm:table-cell px-2 sm:px-4 py-1 text-right text-sm ${projections.colorClass}`}>
                    {projections.fmtComp(projections.compWeekly)}
                    <span className="text-xs ml-1 text-slate-500" title={compTitle}>({projections.fmtPct(projections.compWeeklyPct)}%)</span>
                  </td>
                  <td className={`px-2 sm:px-4 py-1 text-right text-sm ${projections.colorClass}`}>
                    {projections.fmtComp(projections.compMonthly)}
                    <span className="text-xs ml-1 text-slate-500" title={compTitle}>({projections.fmtPct(projections.compMonthlyPct)}%)</span>
                  </td>
                  <td className={`hidden sm:table-cell px-2 sm:px-4 py-1 text-right text-sm ${projections.colorClass}`}>
                    {projections.fmtComp(projections.compQuarterly)}
                    <span className="text-xs ml-1 text-slate-500" title={compTitle}>({projections.fmtPct(projections.compQuarterlyPct)}%)</span>
                  </td>
                  <td className={`hidden sm:table-cell px-2 sm:px-4 py-1 text-right text-sm ${projections.colorClass}`}>
                    {projections.fmtComp(projections.compYearly)}
                    <span className="text-xs ml-1 text-slate-500" title={compTitle}>({projections.fmtPct(projections.compYearlyPct)}%)</span>
                  </td>
                  <td className={`hidden lg:table-cell px-2 sm:px-4 py-1 text-right text-sm ${projections.colorClass}`}>
                    {projections.fmtComp(projections.compTwoYear)}
                    <span className="text-xs ml-1 text-slate-500" title={compTitle}>({projections.fmtPct(projections.compTwoYearPct)}%)</span>
                  </td>
                  <td className={`hidden lg:table-cell px-2 sm:px-4 py-1 text-right text-sm ${projections.colorClass}`}>
                    {projections.fmtComp(projections.compFiveYear)}
                    <span className="text-xs ml-1 text-slate-500" title={compTitle}>({projections.fmtPct(projections.compFiveYearPct)}%)</span>
                  </td>
                </tr>
              </tbody>
            </table>
            </div>
          </div>
      )}

      {/* Deposit/withdrawal note (hide for paper trading — no real deposits) */}
      {transferSummary && transferSummary.last_30d_net_deposits_usd !== 0 && !selectedAccount?.is_paper_trading && (
        <div className="px-3 py-2 bg-blue-900/20 border border-blue-800/30 rounded-lg">
          <p className="text-xs text-blue-300">
            {transferSummary.last_30d_net_deposits_usd > 0
              ? `$${transferSummary.last_30d_net_deposits_usd.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })} deposited`
              : `$${Math.abs(transferSummary.last_30d_net_deposits_usd).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })} withdrawn`}
            {' '}in the last 30 days — % rates reflect current capital base
          </p>
        </div>
      )}

      {/* Speculative bucket — hidden when not configured; deferred to keep first paint fast */}
      {deferredQueriesEnabled && selectedAccount?.id && (
        <SpeculativeBucketCard accountId={selectedAccount.id} />
      )}

      {/* Account Value Chart */}
      <Suspense fallback={<div className="bg-slate-800 rounded-lg border border-slate-700 p-6"><LoadingSpinner /></div>}>
        <AccountValueChart
          liveBtcValue={accountValueSummary?.total_btc_value}
          liveUsdValue={accountValueSummary?.total_usd_value}
          onTimeRangeChange={setChartRange}
        />
      </Suspense>

      {/* Recent Deals */}
      {recentDeals.length > 0 && (
        <div>
          <div className="flex items-center justify-between mb-4">
            <h3 className="text-xl font-bold text-white flex items-center gap-2">
              <Clock className="w-5 h-5 text-blue-400" />
              Recent Deals
            </h3>
          </div>
          <div className="bg-slate-800 rounded-lg border border-slate-700 overflow-hidden">
            <div className="overflow-x-auto">
              <table className="w-full">
                <thead className="bg-slate-900">
                  <tr>
                    <th className="px-4 py-3 text-left text-xs font-medium text-slate-400 uppercase">Deal</th>
                    <th className="px-4 py-3 text-left text-xs font-medium text-slate-400 uppercase">Status</th>
                    <th className="px-4 py-3 text-left text-xs font-medium text-slate-400 uppercase">Opened</th>
                    <th className="px-4 py-3 text-right text-xs font-medium text-slate-400 uppercase">Invested</th>
                    <th className="px-4 py-3 text-right text-xs font-medium text-slate-400 uppercase">Profit</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-700">
                  {recentDeals.map((position) => (
                    <tr key={position.id} className="hover:bg-slate-750 transition-colors">
                      <td className="px-4 py-3">
                        <span className="font-semibold text-white">#{position.user_deal_number ?? position.id}</span>
                      </td>
                      <td className="px-4 py-3">
                        <span className={`inline-block px-2 py-1 rounded text-xs font-medium ${
                          position.status === 'open'
                            ? 'bg-green-500/20 text-green-400'
                            : 'bg-slate-700 text-slate-400'
                        }`}>
                          {position.status.toUpperCase()}
                        </span>
                      </td>
                      <td className="px-4 py-3 text-slate-300 text-sm">
                        {format(new Date(position.opened_at), 'MMM dd, HH:mm')}
                      </td>
                      <td className="px-4 py-3 text-right text-white font-mono text-sm">
                        {formatCrypto(position.total_quote_spent, 8)} {(position.product_id || 'ETH-BTC').split('-')[1]}
                      </td>
                      <td className="px-4 py-3 text-right">
                        {position.profit_quote !== null ? (
                          <div className="flex items-center justify-end gap-1">
                            {position.profit_quote >= 0 ? (
                              <TrendingUp className="w-3 h-3 text-green-500" />
                            ) : (
                              <TrendingDown className="w-3 h-3 text-red-500" />
                            )}
                            <span className={`font-semibold text-sm ${
                              position.profit_quote >= 0 ? 'text-green-400' : 'text-red-400'
                            }`}>
                              {position.profit_percentage?.toFixed(2)}%
                            </span>
                          </div>
                        ) : (
                          <span className="text-slate-400 text-sm">-</span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {/* Active Bots */}
      {activeBots.length > 0 && (
        <div>
          <div className="flex items-center justify-between mb-4">
            <h3 className="text-xl font-bold text-white flex items-center gap-2">
              <Play className="w-5 h-5 text-green-500" />
              Active Bots ({activeBots.length})
            </h3>
            {inactiveBots.length > 0 && (
              <label className="flex items-center gap-2 cursor-pointer select-none">
                <span className="text-sm text-slate-400">Show stopped</span>
                <div className="relative">
                  <input
                    type="checkbox"
                    checked={showStoppedBots}
                    onChange={() => setShowStoppedBots(!showStoppedBots)}
                    className="peer sr-only"
                  />
                  <div className="w-9 h-5 bg-slate-600 rounded-full peer-checked:bg-blue-600 transition-colors" />
                  <div className="absolute left-0.5 top-0.5 w-4 h-4 bg-white rounded-full transition-transform peer-checked:translate-x-4" />
                </div>
              </label>
            )}
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
            {activeBots.map((bot) => (
              <BotCard
                key={bot.id}
                bot={bot}
                onNavigate={onNavigate}
                deferredQueriesEnabled={deferredQueriesEnabled}
              />
            ))}
          </div>
        </div>
      )}

      {/* Inactive Bots */}
      {showStoppedBots && inactiveBots.length > 0 && (
        <div>
          <h3 className="text-xl font-bold mb-4 text-white flex items-center gap-2">
            <Square className="w-5 h-5 text-slate-500" />
            Stopped Bots ({inactiveBots.length})
          </h3>
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
            {inactiveBots.map((bot) => (
              <BotCard
                key={bot.id}
                bot={bot}
                onNavigate={onNavigate}
                deferredQueriesEnabled={deferredQueriesEnabled}
              />
            ))}
          </div>
        </div>
      )}

      {/* No Bots Message */}
      {bots.length === 0 && (
        <div className="bg-slate-800 rounded-lg p-12 text-center border border-slate-700">
          <BotIcon className="w-16 h-16 text-slate-600 mx-auto mb-4" />
          <h3 className="text-xl font-semibold mb-2 text-white">No Bots Created</h3>
          <p className="text-slate-400 mb-6">
            Get started by creating your first trading bot
          </p>
        </div>
      )}
    </div>
  )
}

// Enhanced Bot Card Component (memoized to prevent re-renders from parent state changes)
const BotCard = memo(function BotCard({
  bot,
  onNavigate: _onNavigate,
  deferredQueriesEnabled,
}: {
  bot: Bot
  onNavigate: (page: Page) => void
  deferredQueriesEnabled: boolean
}) {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { addToast } = useNotifications()
  const canWriteBots = usePermission('bots', 'write')
  const { data: stats } = useQuery({
    queryKey: ['bot-stats', bot.id],
    queryFn: () => botsApi.getStats(bot.id),
    refetchInterval: 10000,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: false,
    enabled: deferredQueriesEnabled && bot.is_active,
  })

  const handleToggleBot = async (e: React.MouseEvent) => {
    e.stopPropagation()
    try {
      if (bot.is_active) {
        await botsApi.stop(bot.id)
      } else {
        await botsApi.start(bot.id)
      }
      // Refresh bot data without full page reload
      queryClient.invalidateQueries({ queryKey: ['bots'] })
      queryClient.invalidateQueries({ queryKey: ['dashboard-bots'] })
      queryClient.invalidateQueries({ queryKey: ['bot-stats', bot.id] })
    } catch (err) {
      addToast({ type: 'error', title: 'Bot Toggle Failed', message: `${err}` })
    }
  }

  const handleEdit = (e: React.MouseEvent) => {
    e.stopPropagation()
    // Navigate to bots page with bot to edit
    navigate('/bots', { state: { editBot: bot } })
  }

  return (
    <div className={`bg-slate-800 rounded-lg p-5 border transition-all hover:border-slate-600 ${
      bot.is_active
        ? 'border-green-500/30'
        : 'border-slate-700'
    }`}>
      {/* Bot Header */}
      <div className="flex items-start justify-between mb-3">
        <div className="flex-1 min-w-0">
          <h4 className="text-lg font-semibold truncate text-white">{bot.name}</h4>
          {bot.description && (
            <p className="text-sm text-slate-400 truncate mt-1">{bot.description}</p>
          )}
        </div>
        <div className={`px-2 py-1 rounded text-xs font-medium flex-shrink-0 ml-2 ${
          bot.is_active
            ? 'bg-green-500/20 text-green-400'
            : 'bg-slate-700 text-slate-400'
        }`}>
          {bot.is_active ? 'Active' : 'Stopped'}
        </div>
      </div>

      {/* Bot Info */}
      <div className="space-y-2 mb-4">
        <div className="flex items-center justify-between text-sm">
          <span className="text-slate-400">Pair:</span>
          <span className="text-white font-medium">{bot.product_id}</span>
        </div>
        <div className="flex items-center justify-between text-sm">
          <span className="text-slate-400">Strategy:</span>
          <span className="text-white font-medium text-xs">
            {bot.strategy_type.replace('_', ' ').toUpperCase()}
          </span>
        </div>

        {/* Bot Stats */}
        {stats && (
          <>
            <div className="flex items-center justify-between text-sm pt-2 border-t border-slate-700">
              <span className="text-slate-400">Deals:</span>
              <span className="text-white font-medium">
                {stats.open_positions} / {stats.max_concurrent_deals}
              </span>
            </div>
            <div className="flex items-center justify-between text-sm">
              <span className="text-slate-400">Profit:</span>
              <span className={`font-semibold ${
                stats.total_profit_quote >= 0 ? 'text-green-400' : 'text-red-400'
              }`}>
                {stats.quote_currency === 'USD'
                  ? `${stats.total_profit_quote >= 0 ? '+' : ''}$${Math.abs(stats.total_profit_quote).toFixed(2)}`
                  : `${stats.total_profit_quote >= 0 ? '+' : ''}${formatCrypto(stats.total_profit_quote, 6)} BTC`
                }
              </span>
            </div>
          </>
        )}
      </div>

      {/* Quick Actions */}
      <div className="flex gap-2">
        <button
          onClick={canWriteBots ? handleToggleBot : undefined}
          disabled={!canWriteBots}
          className={`flex-1 px-3 py-2 rounded font-medium text-sm transition-colors flex items-center justify-center gap-2 ${
            !canWriteBots
              ? 'bg-slate-700 text-slate-500 cursor-not-allowed'
              : bot.is_active
                ? 'bg-red-600 hover:bg-red-700 text-white'
                : 'bg-green-600 hover:bg-green-700 text-white'
          }`}
        >
          {bot.is_active ? (
            <>
              <Square size={14} />
              Stop
            </>
          ) : (
            <>
              <Play size={14} />
              Start
            </>
          )}
        </button>
        <button
          onClick={handleEdit}
          className="px-3 py-2 rounded font-medium text-sm bg-slate-700 hover:bg-slate-600 text-white transition-colors"
        >
          Edit
        </button>
      </div>
    </div>
  )
})
