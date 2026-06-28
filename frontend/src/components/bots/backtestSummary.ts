/**
 * Turn a raw backtest result into the headline metrics shown in the Strategy
 * Preview panel (return, win rate, deals, drawdown, typical safety orders,
 * profit factor). Pure + tested so the component stays presentational.
 */
import type { BacktestResult } from '../../services/api'

export interface PreviewMetric {
  label: string
  value: string
  tone: 'good' | 'bad' | 'neutral'
}

export function summarizeBacktest(r: BacktestResult): PreviewMetric[] {
  const deals = r.positions?.length ?? 0
  const dcaTrades = (r.trades ?? []).filter(
    (t) => t.trade_type === 'dca' || t.trade_type.startsWith('safety')
  ).length
  const avgSafetyOrders = deals > 0 ? dcaTrades / deals : 0

  return [
    {
      label: 'Return',
      value: `${r.total_return_pct >= 0 ? '+' : ''}${r.total_return_pct.toFixed(2)}%`,
      tone: r.total_return_pct >= 0 ? 'good' : 'bad',
    },
    { label: 'Win rate', value: `${r.win_rate.toFixed(1)}%`, tone: 'neutral' },
    { label: 'Deals', value: String(deals), tone: 'neutral' },
    {
      label: 'Max drawdown',
      value: `-${Math.abs(r.max_drawdown_pct).toFixed(2)}%`,
      tone: 'bad',
    },
    { label: 'Avg safety orders', value: avgSafetyOrders.toFixed(1), tone: 'neutral' },
    {
      label: 'Profit factor',
      value: r.profit_factor.toFixed(2),
      tone: r.profit_factor >= 1 ? 'good' : 'bad',
    },
  ]
}
