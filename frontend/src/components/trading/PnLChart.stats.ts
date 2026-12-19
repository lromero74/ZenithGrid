/**
 * PnLChart stats helpers.
 *
 * The chart's stat cards prefer the backend-owned range aggregates
 * (range_stats on the pnl-timeseries response, FE M3). The client-side
 * computation from summary rows remains only as the fallback for
 * responses without range_stats (the Rust route serves this endpoint
 * in production and has not ported the aggregates yet).
 */
import type { TimeRange } from './PnLChart'

export interface PnLDataPoint {
  timestamp: string
  date: string
  cumulative_pnl_usd: number
  cumulative_pnl_btc: number
  profit_usd: number
  profit_btc: number
  product_id?: string
  bot_id?: number
  bot_name?: string
}

export interface PairPnL {
  pair: string
  total_pnl_usd: number
  total_pnl_btc: number
}

export interface MostProfitableBot {
  bot_id: number
  bot_name: string
  total_pnl_usd: number
  total_pnl_btc: number
}

export interface RangeStats {
  range: string
  total_pnl_usd: number
  total_pnl_btc: number
  closed_trades: number
  by_pair: PairPnL[]
  most_profitable_bot: MostProfitableBot | null
}

export interface PnLStats {
  totalPnLUSD: number
  totalPnLBTC: number
  closedTrades: number
  bestPair: PairPnL | null
  worstPair: PairPnL | null
  filteredByPair: PairPnL[]
  filteredMostProfitableBot: MostProfitableBot | null
}

export function statsFromRangeStats(rs: RangeStats): PnLStats {
  return {
    totalPnLUSD: rs.total_pnl_usd,
    totalPnLBTC: rs.total_pnl_btc,
    closedTrades: rs.closed_trades,
    bestPair: rs.by_pair.length > 0 ? rs.by_pair[0] : null,
    worstPair: rs.by_pair.length > 0 ? rs.by_pair[rs.by_pair.length - 1] : null,
    filteredByPair: rs.by_pair,
    filteredMostProfitableBot: rs.most_profitable_bot
  }
}

export function computeRangeStatsFromSummary(summary: PnLDataPoint[], timeRange: TimeRange): PnLStats {
  // Calculate cutoff date based on time range
  const now = new Date()
  const cutoffDate = new Date()
  switch (timeRange) {
    case '7d':
      cutoffDate.setDate(now.getDate() - 7)
      break
    case '14d':
      cutoffDate.setDate(now.getDate() - 14)
      break
    case '30d':
      cutoffDate.setDate(now.getDate() - 30)
      break
    case '3m':
      cutoffDate.setMonth(now.getMonth() - 3)
      break
    case '6m':
      cutoffDate.setMonth(now.getMonth() - 6)
      break
    case 'all':
      cutoffDate.setTime(0) // Include all
      break
  }

  // Always use summary data for stats (one entry per position, not per day/pair)
  // This ensures stats are consistent regardless of which tab is active
  const filteredSummary = summary.filter((item) => new Date(item.date) >= cutoffDate)

  // Sum up profits for positions within the selected time range (not cumulative_pnl which is all-time running total)
  const totalPnLUSD = filteredSummary.reduce((sum, item) => sum + item.profit_usd, 0)
  const totalPnLBTC = filteredSummary.reduce((sum, item) => sum + item.profit_btc, 0)
  const closedTrades = filteredSummary.length

  // Calculate by_pair from filtered summary data (respects time range)
  const pairPnLMap = new Map<string, { usd: number; btc: number }>()
  filteredSummary.forEach((item) => {
    if (item.product_id) {
      const current = pairPnLMap.get(item.product_id) || { usd: 0, btc: 0 }
      current.usd += item.profit_usd
      current.btc += item.profit_btc
      pairPnLMap.set(item.product_id, current)
    }
  })
  const filteredByPair: PairPnL[] = Array.from(pairPnLMap.entries())
    .map(([pair, pnl]) => ({
      pair,
      total_pnl_usd: Math.round(pnl.usd * 100) / 100,
      total_pnl_btc: Math.round(pnl.btc * 100000000) / 100000000
    }))
    .sort((a, b) => b.total_pnl_usd - a.total_pnl_usd)

  const bestPair = filteredByPair.length > 0 ? filteredByPair[0] : null
  const worstPair = filteredByPair.length > 0 ? filteredByPair[filteredByPair.length - 1] : null

  // Calculate most profitable bot from filtered summary (respects time range)
  const botPnLMap = new Map<number, { total_pnl_usd: number; total_pnl_btc: number; bot_name: string }>()
  filteredSummary.forEach((item) => {
    if (item.bot_id) {
      const current = botPnLMap.get(item.bot_id) || {
        total_pnl_usd: 0,
        total_pnl_btc: 0,
        bot_name: item.bot_name || 'Unknown'
      }
      current.total_pnl_usd += item.profit_usd
      current.total_pnl_btc += item.profit_btc
      botPnLMap.set(item.bot_id, current)
    }
  })
  const sortedBots = Array.from(botPnLMap.entries())
    .map(([bot_id, { total_pnl_usd, total_pnl_btc, bot_name }]) => ({
      bot_id,
      bot_name,
      total_pnl_usd: Math.round(total_pnl_usd * 100) / 100,
      total_pnl_btc: Math.round(total_pnl_btc * 100000000) / 100000000
    }))
    .sort((a, b) => b.total_pnl_usd - a.total_pnl_usd)
  const filteredMostProfitableBot = sortedBots.length > 0 ? sortedBots[0] : null

  return { totalPnLUSD, totalPnLBTC, closedTrades, bestPair, worstPair, filteredByPair, filteredMostProfitableBot }
}
