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

import {
  buildActivityMarkers,
  markerLabelHalfWidthDays,
  type ActivityMarkerInput,
} from './accountValueChartData'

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

  // Dense-cluster fixture mirroring the live All-range chart: wins on
  // consecutive days across a ~6-month span. Under the builder's spacing
  // model (label half-width from text length), no two rendered labels on
  // the same side may share overlapping x-ranges, and clustered wins must
  // aggregate into a combined label instead of a row of colliding texts.
  const day = (base: string, offset: number): string => {
    const d = new Date(`${base}T00:00:00Z`)
    d.setUTCDate(d.getUTCDate() + offset)
    return d.toISOString().slice(0, 10)
  }

  function labeledRanges(
    markers: { time: string; position: string; text: string }[],
    spanDays: number,
  ): { position: string; left: number; right: number; text: string }[] {
    return markers
      .filter(m => m.text.length > 0)
      .map(m => {
        const center = new Date(`${m.time}T00:00:00Z`).getTime() / 86_400_000
        const half = markerLabelHalfWidthDays(m.text, spanDays)
        return { position: m.position, left: center - half, right: center + half, text: m.text }
      })
  }

  function expectNoLabelOverlap(
    markers: { time: string; position: string; text: string }[],
    spanDays: number,
  ) {
    const ranges = labeledRanges(markers, spanDays)
    for (let i = 0; i < ranges.length; i++) {
      for (let j = i + 1; j < ranges.length; j++) {
        if (ranges[i].position !== ranges[j].position) continue
        const overlap = ranges[i].left < ranges[j].right && ranges[j].left < ranges[i].right
        expect(overlap, `labels "${ranges[i].text}" and "${ranges[j].text}" overlap`).toBe(false)
      }
    }
    return ranges
  }

  it('dense consecutive-day wins never produce overlapping labels', () => {
    const items: ActivityMarkerInput[] = []
    // Span anchors so the visible span is ~180 days.
    items.push(item({ date: '2026-06-01', amount: 10 }))
    for (let i = 0; i < 30; i++) {
      items.push(item({ date: day('2026-11-01', i), amount: 100, count: 2 }))
    }
    items.push(item({ date: '2026-12-15', amount: 10 }))
    const { usdMarkers } = buildActivityMarkers(items, all)
    // Every event keeps its arrow.
    expect(usdMarkers).toHaveLength(items.length)
    const spanDays =
      (new Date('2026-12-15T00:00:00Z').getTime() - new Date('2026-06-01T00:00:00Z').getTime()) / 86_400_000
    const ranges = expectNoLabelOverlap(usdMarkers, spanDays)
    // The dense stretch aggregates: some label reports the combined wins.
    expect(ranges.some(r => /\d+ Wins/.test(r.text))).toBe(true)
  })

  it('a deposit inside a dense win cluster stays visible in the cluster label', () => {
    const items: ActivityMarkerInput[] = [item({ date: '2026-06-01', amount: 10 })]
    for (let i = 0; i < 14; i++) {
      items.push(item({ date: day('2026-11-01', i), amount: 50 }))
    }
    items.push(item({ date: '2026-11-07', category: 'deposit', amount: 2000 }))
    items.push(item({ date: '2026-12-15', amount: 10 }))
    const { usdMarkers } = buildActivityMarkers(items, all)
    expect(usdMarkers).toHaveLength(items.length)
    const labeled = usdMarkers.filter(m => m.text.length > 0)
    expect(labeled.some(m => m.text.includes('Deposit'))).toBe(true)
    const spanDays =
      (new Date('2026-12-15T00:00:00Z').getTime() - new Date('2026-06-01T00:00:00Z').getTime()) / 86_400_000
    expectNoLabelOverlap(usdMarkers, spanDays)
  })

  it('a spaced deposit renders its own labeled marker', () => {
    const { usdMarkers } = buildActivityMarkers(
      [
        item({ date: '2026-06-01', amount: 10 }),
        item({ date: '2026-09-01', category: 'deposit', amount: 5000 }),
        item({ date: '2026-12-01', amount: 10 }),
      ],
      all,
    )
    const deposit = usdMarkers.find(m => m.time === '2026-09-01')
    expect(deposit?.text).toContain('Deposit: $5,000')
    expect(deposit?.color).toBe('#3b82f6')
  })
})
