import { describe, test, expect } from 'vitest'
import { summarizeBacktest } from './backtestSummary'
import type { BacktestResult } from '../../services/api'

function result(over: Partial<BacktestResult>): BacktestResult {
  return {
    total_return_pct: 0, total_profit_quote: 0, num_trades: 0, num_wins: 0,
    num_losses: 0, win_rate: 0, max_drawdown_pct: 0, avg_trade_profit: 0,
    avg_trade_duration_bars: 0, profit_factor: 0, ...over,
  }
}

describe('summarizeBacktest', () => {
  test('formats positive return with sign and good tone', () => {
    const m = summarizeBacktest(result({ total_return_pct: 12.345 }))
    const ret = m.find((x) => x.label === 'Return')!
    expect(ret.value).toBe('+12.35%')
    expect(ret.tone).toBe('good')
  })

  test('negative return is bad tone, drawdown always shown negative', () => {
    const m = summarizeBacktest(result({ total_return_pct: -3.2, max_drawdown_pct: 8.1 }))
    expect(m.find((x) => x.label === 'Return')!.tone).toBe('bad')
    expect(m.find((x) => x.label === 'Max drawdown')!.value).toBe('-8.10%')
  })

  test('avg safety orders = dca trades / deals', () => {
    const m = summarizeBacktest(result({
      positions: [{ profit_pct: 1 }, { profit_pct: -1 }],
      trades: [
        { trade_type: 'initial' }, { trade_type: 'dca' }, { trade_type: 'dca' },
        { trade_type: 'sell' }, { trade_type: 'safety_order_1' },
      ],
    }))
    expect(m.find((x) => x.label === 'Deals')!.value).toBe('2')
    // 3 safety-ish trades (2 dca + 1 safety_order_1) / 2 deals = 1.5
    expect(m.find((x) => x.label === 'Avg safety orders')!.value).toBe('1.5')
  })

  test('no deals -> avg safety orders 0.0, no divide by zero', () => {
    const m = summarizeBacktest(result({ positions: [], trades: [] }))
    expect(m.find((x) => x.label === 'Avg safety orders')!.value).toBe('0.0')
  })

  test('profit factor >= 1 is good, < 1 is bad', () => {
    expect(summarizeBacktest(result({ profit_factor: 1.4 })).find((x) => x.label === 'Profit factor')!.tone).toBe('good')
    expect(summarizeBacktest(result({ profit_factor: 0.7 })).find((x) => x.label === 'Profit factor')!.tone).toBe('bad')
  })
})
