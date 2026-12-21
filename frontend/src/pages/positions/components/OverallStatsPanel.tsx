import { Balances } from '../../../types'
import { formatUsd } from '../../../utils/numberFormat'
import { useState, useEffect, useMemo } from 'react'

export interface CompletedStats {
  total_profit_btc: number
  total_profit_usd: number
  win_rate: number
  total_trades: number
  winning_trades: number
  losing_trades: number
  average_profit_usd: number
}

export interface RealizedPnL {
  daily_profit_btc: number
  daily_profit_usd: number
  daily_profit_by_quote: Record<string, number>
  yesterday_profit_btc: number
  yesterday_profit_usd: number
  yesterday_profit_by_quote: Record<string, number>
  last_week_profit_btc: number
  last_week_profit_usd: number
  last_week_profit_by_quote: Record<string, number>
  last_month_profit_btc: number
  last_month_profit_usd: number
  last_month_profit_by_quote: Record<string, number>
  last_quarter_profit_btc: number
  last_quarter_profit_usd: number
  last_quarter_profit_by_quote: Record<string, number>
  last_year_profit_btc: number
  last_year_profit_usd: number
  last_year_profit_by_quote: Record<string, number>
  wtd_profit_btc: number
  wtd_profit_usd: number
  wtd_profit_by_quote: Record<string, number>
  mtd_profit_btc: number
  mtd_profit_usd: number
  mtd_profit_by_quote: Record<string, number>
  qtd_profit_btc: number
  qtd_profit_usd: number
  qtd_profit_by_quote: Record<string, number>
  ytd_profit_btc: number
  ytd_profit_usd: number
  ytd_profit_by_quote: Record<string, number>
  alltime_profit_btc: number
  alltime_profit_usd: number
  alltime_profit_by_quote: Record<string, number>
}

interface OverallStatsPanelProps {
  stats: {
    activeTrades: number
    reservedByQuote: Record<string, number>
    totalBudgetByQuote: Record<string, number>
    uPnLByQuote: Record<string, number>
    uPnLUSD: number
    // Count of open positions with no USD conversion (null-unknown).
    // When > 0 the USD total below is partial, not complete.
    uPnLUsdUnknown?: number
  }
  completedStats?: CompletedStats
  realizedPnL?: RealizedPnL
  balances?: Balances
  onRefreshBalances: () => void
}

const EMPTY_PERIOD: { byQuote: Record<string, number>; usd: number; partialUsd?: boolean } = { byQuote: {}, usd: 0 }

export const OverallStatsPanel = ({ stats, completedStats, realizedPnL, balances, onRefreshBalances }: OverallStatsPanelProps) => {
  const [selectedHistorical, setSelectedHistorical] = useState<'yesterday' | 'last_week' | 'last_month' | 'last_quarter' | 'last_year'>(() => {
    try { return (localStorage.getItem('zenith-stats-historical') as 'yesterday' | 'last_week' | 'last_month' | 'last_quarter' | 'last_year' | null) || 'last_week' } catch { return 'last_week' }
  })
  const [selectedToDate, setSelectedToDate] = useState<'wtd' | 'mtd' | 'qtd' | 'ytd'>(() => {
    try { return (localStorage.getItem('zenith-stats-to-date') as 'wtd' | 'mtd' | 'qtd' | 'ytd' | null) || 'ytd' } catch { return 'ytd' }
  })
  const [selectedCumulative, setSelectedCumulative] = useState<'alltime' | 'net'>(() => {
    try { return (localStorage.getItem('zenith-stats-cumulative') as 'alltime' | 'net' | null) || 'alltime' } catch { return 'alltime' }
  })

  useEffect(() => { try { localStorage.setItem('zenith-stats-historical', selectedHistorical) } catch { /* ignored */ } }, [selectedHistorical])
  useEffect(() => { try { localStorage.setItem('zenith-stats-to-date', selectedToDate) } catch { /* ignored */ } }, [selectedToDate])
  useEffect(() => { try { localStorage.setItem('zenith-stats-cumulative', selectedCumulative) } catch { /* ignored */ } }, [selectedCumulative])


  // Get the selected historical period's data
  const historicalData = useMemo(() => {
    if (!realizedPnL) return EMPTY_PERIOD
    switch (selectedHistorical) {
      case 'yesterday':
        return { byQuote: realizedPnL.yesterday_profit_by_quote || {}, usd: realizedPnL.yesterday_profit_usd }
      case 'last_week':
        return { byQuote: realizedPnL.last_week_profit_by_quote || {}, usd: realizedPnL.last_week_profit_usd }
      case 'last_month':
        return { byQuote: realizedPnL.last_month_profit_by_quote || {}, usd: realizedPnL.last_month_profit_usd }
      case 'last_quarter':
        return { byQuote: realizedPnL.last_quarter_profit_by_quote || {}, usd: realizedPnL.last_quarter_profit_usd }
      case 'last_year':
        return { byQuote: realizedPnL.last_year_profit_by_quote || {}, usd: realizedPnL.last_year_profit_usd }
    }
  }, [realizedPnL, selectedHistorical])

  // Get the selected to-date period's data
  const toDateData = useMemo(() => {
    if (!realizedPnL) return EMPTY_PERIOD
    switch (selectedToDate) {
      case 'wtd':
        return { byQuote: realizedPnL.wtd_profit_by_quote || {}, usd: realizedPnL.wtd_profit_usd }
      case 'mtd':
        return { byQuote: realizedPnL.mtd_profit_by_quote || {}, usd: realizedPnL.mtd_profit_usd }
      case 'qtd':
        return { byQuote: realizedPnL.qtd_profit_by_quote || {}, usd: realizedPnL.qtd_profit_usd }
      case 'ytd':
        return { byQuote: realizedPnL.ytd_profit_by_quote || {}, usd: realizedPnL.ytd_profit_usd }
    }
  }, [realizedPnL, selectedToDate])

  // Get cumulative (all-time or net) data
  const cumulativeData = useMemo(() => {
    if (!realizedPnL) return EMPTY_PERIOD
    const allByQuote = realizedPnL.alltime_profit_by_quote || {}
    const allUsd = realizedPnL.alltime_profit_usd ?? 0
    if (selectedCumulative === 'alltime') {
      return { byQuote: allByQuote, usd: allUsd, partialUsd: false }
    }
    // Net = all-time realized + current uPnL, merged per quote currency
    const merged: Record<string, number> = { ...allByQuote }
    for (const [currency, amount] of Object.entries(stats.uPnLByQuote)) {
      merged[currency] = (merged[currency] || 0) + amount
    }
    return { byQuote: merged, usd: allUsd + stats.uPnLUSD, partialUsd: (stats.uPnLUsdUnknown ?? 0) > 0 }
  }, [realizedPnL, selectedCumulative, stats.uPnLByQuote, stats.uPnLUSD, stats.uPnLUsdUnknown])

  // Render per-quote breakdown with independent colors + pipe divider + USD total.
  // partialUsd marks a USD total that excludes unpriced (null-unknown)
  // positions, so it cannot be mistaken for a complete total.
  const renderPnLBreakdown = (data: { byQuote: Record<string, number>, usd: number }, partialUsd = false) => {
    const isUsdLike = (c: string) => c === 'USD' || c === 'USDC' || c === 'USDT'
    const entries = Object.entries(data.byQuote).sort(([a], [b]) => a.localeCompare(b))
    return (
      <span className="font-medium text-xs flex flex-wrap justify-end gap-x-1">
        {entries.map(([currency, amount], i) => (
          <span key={currency} className={amount >= 0 ? 'text-green-400' : 'text-red-400'}>
            {i > 0 && <span className="text-slate-500">, </span>}
            {isUsdLike(currency)
              ? `${amount >= 0 ? '+' : ''}${formatUsd(amount)}`
              : `${amount >= 0 ? '+' : ''}${amount.toFixed(8)}`}
            {' '}{currency}
          </span>
        ))}
        {entries.length > 0 && <span className="text-slate-500"> | </span>}
        <span className={data.usd >= 0 ? 'text-green-400' : 'text-red-400'}>
          {data.usd >= 0 ? '+' : '-'}${Math.abs(data.usd).toFixed(2)}
          {partialUsd && (
            <span
              className="text-amber-400"
              title="Partial USD total: some positions have no USD conversion yet"
            >
              {' '}~partial
            </span>
          )}
        </span>
      </span>
    )
  }

  return (
    <div className="bg-slate-800 rounded-lg border border-slate-700 p-3 sm:p-6 mb-4">
      <div className="grid grid-cols-1 md:grid-cols-[2fr_1.2fr_2fr] gap-6">
        {/* Overall Stats */}
        <div>
          <h3 className="text-sm font-semibold text-slate-300 mb-3">Overall stats</h3>
          <div className="space-y-2 text-sm">
            <div className="flex flex-wrap justify-between items-baseline gap-x-2">
              <span className="text-slate-400 text-xs">Active trades:</span>
              <span className="text-white font-medium text-xs">{stats.activeTrades}</span>
            </div>
            <div className="flex flex-wrap justify-between items-baseline gap-x-2">
              <span className="text-slate-400 text-xs flex-shrink-0">uPnL (active):</span>
              {renderPnLBreakdown({ byQuote: stats.uPnLByQuote, usd: stats.uPnLUSD }, (stats.uPnLUsdUnknown ?? 0) > 0)}
            </div>
            {realizedPnL && (
              <>
                <div className="flex flex-wrap justify-between items-baseline gap-x-2">
                  <span className="text-slate-400 text-xs flex-shrink-0">Realized (today):</span>
                  {renderPnLBreakdown({ byQuote: realizedPnL.daily_profit_by_quote || {}, usd: realizedPnL.daily_profit_usd })}
                </div>
                <div className="flex flex-wrap justify-between items-baseline gap-x-2">
                  <span className="text-slate-400 text-xs flex items-center gap-1 flex-shrink-0">
                    Realized (
                    <select
                      value={selectedHistorical}
                      onChange={(e) => setSelectedHistorical(e.target.value as 'yesterday' | 'last_week' | 'last_month' | 'last_quarter' | 'last_year')}
                      className="bg-slate-700 text-slate-300 border border-slate-600 rounded px-1 py-0.5 text-xs cursor-pointer hover:bg-slate-600"
                    >
                      <option value="yesterday">Yesterday</option>
                      <option value="last_week">Last Week</option>
                      <option value="last_month">Last Month</option>
                      <option value="last_quarter">Last Quarter</option>
                      <option value="last_year">Last Year</option>
                    </select>
                    ):
                  </span>
                  {renderPnLBreakdown(historicalData)}
                </div>
                <div className="flex flex-wrap justify-between items-baseline gap-x-2">
                  <span className="text-slate-400 text-xs flex items-center gap-1 flex-shrink-0">
                    Realized (
                    <select
                      value={selectedToDate}
                      onChange={(e) => setSelectedToDate(e.target.value as 'wtd' | 'mtd' | 'qtd' | 'ytd')}
                      className="bg-slate-700 text-slate-300 border border-slate-600 rounded px-1 py-0.5 text-xs cursor-pointer hover:bg-slate-600"
                    >
                      <option value="wtd">WTD</option>
                      <option value="mtd">MTD</option>
                      <option value="qtd">QTD</option>
                      <option value="ytd">YTD</option>
                    </select>
                    ):
                  </span>
                  {renderPnLBreakdown(toDateData)}
                </div>
                <div className="flex flex-wrap justify-between items-baseline gap-x-2">
                  <span className="text-slate-400 text-xs flex items-center gap-1 flex-shrink-0">
                    <select
                      value={selectedCumulative}
                      onChange={(e) => setSelectedCumulative(e.target.value as 'alltime' | 'net')}
                      className="bg-slate-700 text-slate-300 border border-slate-600 rounded px-1 py-0.5 text-xs cursor-pointer hover:bg-slate-600"
                    >
                      <option value="alltime">All-Time</option>
                      <option value="net">Net (All-Time + uPnL)</option>
                    </select>
                    :
                  </span>
                  {renderPnLBreakdown(cumulativeData, cumulativeData.partialUsd)}
                </div>
              </>
            )}
          </div>
        </div>

        {/* Completed Trades Profit */}
        <div>
          <h3 className="text-sm font-semibold text-slate-300 mb-3">Completed trades profit</h3>
          <div className="space-y-2">
            {completedStats ? (
              <>
                <div className="flex flex-wrap justify-between items-baseline gap-x-2">
                  <span className="text-slate-400 text-xs">Total profit (USD):</span>
                  <span className={`font-medium text-xs ${completedStats.total_profit_usd >= 0 ? 'text-green-400' : 'text-red-400'}`}>
                    ${completedStats.total_profit_usd.toFixed(2)}
                  </span>
                </div>
                {completedStats.total_profit_btc !== 0 && (
                  <div className="flex flex-wrap justify-between items-baseline gap-x-2">
                    <span className="text-slate-400 text-xs">Total profit (BTC):</span>
                    <span className={`font-medium text-xs ${completedStats.total_profit_btc >= 0 ? 'text-green-400' : 'text-red-400'}`}>
                      {completedStats.total_profit_btc >= 0 ? '+' : ''}{completedStats.total_profit_btc.toFixed(8)} BTC
                    </span>
                  </div>
                )}
                <div className="flex flex-wrap justify-between items-baseline gap-x-2">
                  <span className="text-slate-400 text-xs">Completed trades:</span>
                  <span className="text-white font-medium text-xs">{completedStats.total_trades}</span>
                </div>
                <div className="flex flex-wrap justify-between items-baseline gap-x-2">
                  <span className="text-slate-400 text-xs">Win rate:</span>
                  <span className={`font-medium text-xs ${completedStats.win_rate >= 50 ? 'text-green-400' : 'text-yellow-400'}`}>
                    {completedStats.win_rate.toFixed(1)}% ({completedStats.winning_trades}W / {completedStats.losing_trades}L{(() => { const be = completedStats.total_trades - completedStats.winning_trades - completedStats.losing_trades; return be > 0 ? ` / ${be}B` : '' })()})
                  </span>
                </div>
              </>
            ) : (
              <div className="text-slate-400 text-xs">Loading...</div>
            )}
          </div>
        </div>

        {/* Balances */}
        <div>
          <h3 className="text-sm font-semibold text-slate-300 mb-3 flex items-center justify-between">
            Balances
            <button
              onClick={() => onRefreshBalances()}
              className="text-xs text-blue-400 hover:text-blue-300 flex items-center gap-1 transition-colors"
            >
              🔄 Refresh
            </button>
          </h3>
          <div className="space-y-2">
            <div className="flex items-baseline text-slate-400 text-xs gap-1 sm:gap-3">
              <span className="w-10 sm:w-14 flex-shrink-0">Currency</span>
              <span className="flex-1 min-w-0 text-right" title="Total assigned budget (sum of max budget per deal)">Budget</span>
              <span className="flex-1 min-w-0 text-right" title="Locked in open positions">In Pos.</span>
              <span className="hidden sm:flex sm:flex-1 sm:min-w-0 text-right justify-end" title="Locked in pending orders (grids)">In Grids</span>
              <span className="flex-1 min-w-0 text-right" title="Available for new bots">Available</span>
            </div>
            {/* BTC - Always show */}
            <div className="flex items-baseline gap-1 sm:gap-3">
              <span className="text-slate-300 font-medium text-xs w-10 sm:w-14 flex-shrink-0">BTC</span>
              <span className="text-blue-400 flex-1 min-w-0 text-right font-mono text-[10px] sm:text-xs">
                {(stats.totalBudgetByQuote.BTC || 0).toFixed(6)}
              </span>
              <span className="text-amber-400 flex-1 min-w-0 text-right font-mono text-[10px] sm:text-xs">
                {balances ? balances.reserved_in_positions.BTC.toFixed(6) : '...'}
              </span>
              <span className="hidden sm:flex sm:flex-1 sm:min-w-0 text-purple-400 text-right font-mono text-xs justify-end">
                {balances ? balances.reserved_in_pending_orders.BTC.toFixed(6) : '...'}
              </span>
              <span className="text-green-400 flex-1 min-w-0 text-right font-mono text-[10px] sm:text-xs font-semibold">
                {balances ? balances.available_btc.toFixed(6) : '...'}
              </span>
            </div>
            {/* ETH - Always show */}
            <div className="flex items-baseline gap-1 sm:gap-3">
              <span className="text-slate-300 font-medium text-xs w-10 sm:w-14 flex-shrink-0">ETH</span>
              <span className="text-blue-400 flex-1 min-w-0 text-right font-mono text-[10px] sm:text-xs">
                {(stats.totalBudgetByQuote.ETH || 0).toFixed(6)}
              </span>
              <span className="text-amber-400 flex-1 min-w-0 text-right font-mono text-[10px] sm:text-xs">
                {balances ? balances.reserved_in_positions.ETH.toFixed(6) : '...'}
              </span>
              <span className="hidden sm:flex sm:flex-1 sm:min-w-0 text-purple-400 text-right font-mono text-xs justify-end">
                {balances ? balances.reserved_in_pending_orders.ETH.toFixed(6) : '...'}
              </span>
              <span className="text-green-400 flex-1 min-w-0 text-right font-mono text-[10px] sm:text-xs font-semibold">
                {balances ? balances.available_eth.toFixed(6) : '...'}
              </span>
            </div>
            {/* USD - Always show */}
            <div className="flex items-baseline gap-1 sm:gap-3">
              <span className="text-slate-300 font-medium text-xs w-10 sm:w-14 flex-shrink-0">USD</span>
              <span className="text-blue-400 flex-1 min-w-0 text-right font-mono text-[10px] sm:text-xs">
                ${(stats.totalBudgetByQuote.USD || 0).toFixed(2)}
              </span>
              <span className="text-amber-400 flex-1 min-w-0 text-right font-mono text-[10px] sm:text-xs">
                ${balances ? balances.reserved_in_positions.USD.toFixed(2) : '...'}
              </span>
              <span className="hidden sm:flex sm:flex-1 sm:min-w-0 text-purple-400 text-right font-mono text-xs justify-end">
                ${balances ? balances.reserved_in_pending_orders.USD.toFixed(2) : '...'}
              </span>
              <span className="text-green-400 flex-1 min-w-0 text-right font-mono text-[10px] sm:text-xs font-semibold">
                ${balances ? balances.available_usd.toFixed(2) : '...'}
              </span>
            </div>
            {/* USDC - Always show */}
            <div className="flex items-baseline gap-1 sm:gap-3">
              <span className="text-slate-300 font-medium text-xs w-10 sm:w-14 flex-shrink-0">USDC</span>
              <span className="text-blue-400 flex-1 min-w-0 text-right font-mono text-[10px] sm:text-xs">
                ${(stats.totalBudgetByQuote.USDC || 0).toFixed(2)}
              </span>
              <span className="text-amber-400 flex-1 min-w-0 text-right font-mono text-[10px] sm:text-xs">
                ${balances ? balances.reserved_in_positions.USDC.toFixed(2) : '...'}
              </span>
              <span className="hidden sm:flex sm:flex-1 sm:min-w-0 text-purple-400 text-right font-mono text-xs justify-end">
                ${balances ? balances.reserved_in_pending_orders.USDC.toFixed(2) : '...'}
              </span>
              <span className="text-green-400 flex-1 min-w-0 text-right font-mono text-[10px] sm:text-xs font-semibold">
                ${balances ? balances.available_usdc.toFixed(2) : '...'}
              </span>
            </div>
            {/* USDT - Always show */}
            <div className="flex items-baseline gap-1 sm:gap-3">
              <span className="text-slate-300 font-medium text-xs w-10 sm:w-14 flex-shrink-0">USDT</span>
              <span className="text-blue-400 flex-1 min-w-0 text-right font-mono text-[10px] sm:text-xs">
                ${(stats.totalBudgetByQuote.USDT || 0).toFixed(2)}
              </span>
              <span className="text-amber-400 flex-1 min-w-0 text-right font-mono text-[10px] sm:text-xs">
                ${balances ? balances.reserved_in_positions.USDT.toFixed(2) : '...'}
              </span>
              <span className="hidden sm:flex sm:flex-1 sm:min-w-0 text-purple-400 text-right font-mono text-xs justify-end">
                ${balances ? balances.reserved_in_pending_orders.USDT.toFixed(2) : '...'}
              </span>
              <span className="text-green-400 flex-1 min-w-0 text-right font-mono text-[10px] sm:text-xs font-semibold">
                ${balances ? balances.available_usdt.toFixed(2) : '...'}
              </span>
            </div>
            {/* Untracked — wallet coins not backed by any open position (and not a
                BTC/ETH/stablecoin row). Only when backend has portfolio cache
                (untracked_usd_available) and a non-trivial amount — never treat
                cold-start 0 as "no untracked coins". */}
            {balances &&
              balances.untracked_usd_available === true &&
              (balances.untracked_usd ?? 0) >= 0.01 && (
              <div
                className="flex items-baseline gap-1 sm:gap-3 border-t border-slate-700/50 pt-1 mt-1"
                title="USD value of coins in your wallet that aren't part of any open deal (e.g. leftovers or pre-existing holdings). Sell or import them to reconcile."
              >
                <span className="text-slate-400 font-medium text-xs w-10 sm:w-14 flex-shrink-0">Untracked</span>
                <span className="flex-1 min-w-0 text-right text-slate-600 font-mono text-[10px] sm:text-xs">—</span>
                <span className="flex-1 min-w-0 text-right text-slate-600 font-mono text-[10px] sm:text-xs">—</span>
                <span className="hidden sm:flex sm:flex-1 sm:min-w-0 text-slate-600 text-right font-mono text-xs justify-end">—</span>
                <span className="text-orange-400 flex-1 min-w-0 text-right font-mono text-[10px] sm:text-xs font-semibold">
                  ${(balances.untracked_usd ?? 0).toFixed(2)}
                </span>
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}
