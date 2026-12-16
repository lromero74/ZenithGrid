import { describe, it, expect } from 'vitest'
import { buildAccountValueSeries, type AccountValueSnapshot } from './accountValueChartData'

const snap = (over: Partial<AccountValueSnapshot> & { date: string }): AccountValueSnapshot => ({
  timestamp: `${over.date}T00:00:00Z`,
  total_value_btc: 1,
  total_value_usd: 100,
  ...over,
})

const HISTORY: AccountValueSnapshot[] = [
  snap({ date: '2026-06-01', total_value_btc: 1.0, total_value_usd: 100, btc_portion_btc: 0.6, usd_portion_usd: 40 }),
  snap({ date: '2026-06-02', total_value_btc: 1.1, total_value_usd: 110, btc_portion_btc: 0.7, usd_portion_usd: 45 }),
]

describe('buildAccountValueSeries', () => {
  it('total mode maps total values', () => {
    const { btcData, usdData } = buildAccountValueSeries(HISTORY, 'total', null, null, '2026-06-02')
    expect(btcData).toEqual([
      { time: '2026-06-01', value: 1.0 },
      { time: '2026-06-02', value: 1.1 },
    ])
    expect(usdData.map(p => p.value)).toEqual([100, 110])
  })

  it('total mode appends a live point when the last snapshot is not today', () => {
    const { btcData, usdData } = buildAccountValueSeries(HISTORY, 'total', 1.25, 130, '2026-06-03')
    expect(btcData[btcData.length - 1]).toEqual({ time: '2026-06-03', value: 1.25 })
    expect(usdData[usdData.length - 1]).toEqual({ time: '2026-06-03', value: 130 })
    expect(btcData).toHaveLength(3)
  })

  it('total mode does NOT append a live point when the last snapshot is already today', () => {
    const { btcData } = buildAccountValueSeries(HISTORY, 'total', 1.25, 130, '2026-06-02')
    expect(btcData).toHaveLength(2)
    expect(btcData[btcData.length - 1]).toEqual({ time: '2026-06-02', value: 1.1 })
  })

  it('total mode does NOT append when live values are missing', () => {
    const { btcData } = buildAccountValueSeries(HISTORY, 'total', null, 130, '2026-06-09')
    expect(btcData).toHaveLength(2)
  })

  it('split mode uses portion values and never appends a live point', () => {
    const { btcData, usdData } = buildAccountValueSeries(HISTORY, 'split', 1.25, 130, '2026-06-09')
    expect(btcData.map(p => p.value)).toEqual([0.6, 0.7])
    expect(usdData.map(p => p.value)).toEqual([40, 45])
    expect(btcData).toHaveLength(2) // no live point appended in split mode
  })

  it('split mode drops snapshots missing portion data', () => {
    const mixed: AccountValueSnapshot[] = [
      snap({ date: '2026-06-01', btc_portion_btc: 0.6, usd_portion_usd: 40 }),
      snap({ date: '2026-06-02' }), // no portion fields
    ]
    const { btcData } = buildAccountValueSeries(mixed, 'split', null, null, '2026-06-09')
    expect(btcData).toEqual([{ time: '2026-06-01', value: 0.6 }])
  })

  it('empty history with no live values yields empty series', () => {
    const { btcData, usdData } = buildAccountValueSeries([], 'total', null, null, '2026-06-09')
    expect(btcData).toEqual([])
    expect(usdData).toEqual([])
  })

  it('empty history WITH live values yields just the live point (total mode)', () => {
    const { btcData, usdData } = buildAccountValueSeries([], 'total', 2, 222, '2026-06-09')
    expect(btcData).toEqual([{ time: '2026-06-09', value: 2 }])
    expect(usdData).toEqual([{ time: '2026-06-09', value: 222 }])
  })
})

import { buildActivityMarkers, type ActivityMarkerInput } from './accountValueChartData'

describe('buildActivityMarkers', () => {
  const item = (over: Partial<ActivityMarkerInput> & { date: string }): ActivityMarkerInput => ({
    category: 'trade_win',
    line: 'usd',
    amount: 100,
    count: 1,
    ...over,
  })
  const all = new Set(['trade_win', 'trade_loss', 'deposit', 'withdrawal'])

  it('splits markers by line and sorts by time', () => {
    const { btcMarkers, usdMarkers } = buildActivityMarkers(
      [
        item({ date: '2026-06-03', line: 'usd' }),
        item({ date: '2026-06-01', line: 'btc', amount: 0.1 }),
        item({ date: '2026-06-02', line: 'usd', category: 'deposit', amount: 500 }),
      ],
      all,
    )
    expect(btcMarkers.map(m => m.time)).toEqual(['2026-06-01'])
    expect(usdMarkers.map(m => m.time)).toEqual(['2026-06-02', '2026-06-03'])
    expect(btcMarkers[0].text).toContain('0.1 BTC')
    expect(usdMarkers[0].text).toContain('Deposit')
  })

  it('respects the visible-category filter', () => {
    const { usdMarkers } = buildActivityMarkers(
      [item({ date: '2026-06-01' }), item({ date: '2026-06-02', category: 'deposit' })],
      new Set(['deposit']),
    )
    expect(usdMarkers).toHaveLength(1)
    expect(usdMarkers[0].text).toContain('Deposit')
  })

  it('keeps text on spaced markers', () => {
    const { usdMarkers } = buildActivityMarkers(
      [item({ date: '2026-01-01' }), item({ date: '2026-06-01' }), item({ date: '2026-12-01' })],
      all,
    )
    expect(usdMarkers.every(m => m.text.length > 0)).toBe(true)
  })

  it('suppresses text on clustered markers so labels do not collide', () => {
    const { usdMarkers } = buildActivityMarkers(
      [
        item({ date: '2026-01-01' }),
        item({ date: '2026-01-03', category: 'deposit', amount: 250 }),
        item({ date: '2026-01-05', amount: 40 }),
        item({ date: '2026-12-31' }),
      ],
      all,
    )
    // Arrows remain for every event; only the first of the cluster and the
    // far-apart marker carry text.
    expect(usdMarkers).toHaveLength(4)
    expect(usdMarkers[0].text.length).toBeGreaterThan(0)
    expect(usdMarkers[1].text).toBe('')
    expect(usdMarkers[2].text).toBe('')
    expect(usdMarkers[3].text.length).toBeGreaterThan(0)
  })

  it('trims trailing zeros from BTC amounts', () => {
    const { btcMarkers } = buildActivityMarkers(
      [item({ date: '2026-06-01', line: 'btc', amount: 0.10000000 })],
      all,
    )
    expect(btcMarkers[0].text).toBe('Win: +0.1 BTC')
  })
})
