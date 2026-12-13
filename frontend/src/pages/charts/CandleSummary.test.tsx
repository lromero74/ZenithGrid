import { render, screen } from '@testing-library/react'
import { CandleSummary } from './CandleSummary'
import type { CandleData } from '../../utils/indicators'

const candle: CandleData = {
  time: 1700000000 as CandleData['time'], open: 100, low: 90, high: 110, close: 105,
}

describe('CandleSummary', () => {
  test('shows raw prices, candle start and close inside the range', () => {
    render(<CandleSummary pair="BTC-USD" candle={candle} />)
    expect(screen.getByText('BTC/USD')).toBeInTheDocument()
    expect(screen.getByText('$105.00')).toBeInTheDocument()
    expect(screen.getByText('+5.00%')).toBeInTheDocument()
    expect(screen.getByRole('meter')).toHaveAttribute('aria-valuenow', '105')
    expect(screen.getByRole('meter')).toHaveAttribute('aria-valuemin', '90')
    expect(screen.getByRole('meter')).toHaveAttribute('aria-valuemax', '110')
    expect(document.querySelector('time')).toHaveAttribute('datetime', '2023-11-14T22:13:20.000Z')
  })

  test('distinguishes a flat candle from an invalid price', () => {
    const flat = { ...candle, open: 1, close: 1, low: 1, high: 1 }
    render(<CandleSummary pair="ETH-BTC" candle={flat} />)
    expect(screen.getByText('0.00%')).toBeInTheDocument()
    expect(screen.queryByRole('meter')).toBeNull()
    expect(screen.getByText('Flat range')).toBeInTheDocument()
  })

  test('negative move keeps its sign', () => {
    render(<CandleSummary pair="BTC-USD" candle={{ ...candle, close: 95 }} />)
    expect(screen.getByText('-5.00%')).toBeInTheDocument()
  })

  test.each([{ open: 0 }, { high: NaN }, { low: 108 }, { close: 111 }, { time: Infinity }])(
    'does not present invalid data %o', changes => {
      render(<CandleSummary pair="BTC-USD" candle={{ ...candle, ...changes } as CandleData} />)
      expect(screen.getByText('Candle details unavailable')).toBeInTheDocument()
      expect(screen.queryByRole('meter')).toBeNull()
    }
  )
})
