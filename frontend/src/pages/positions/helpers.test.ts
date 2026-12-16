/**
 * Tests for pages/positions/helpers.ts
 *
 * Tests calculateUnrealizedPnL and calculateOverallStats.
 * checkSlippageBeforeMarketClose is skipped (requires fetch mock + callback testing).
 *
 * calculateUnrealizedPnL is the fee-NET figure from the backend authority
 * `calculate_profit` (backend/app/services/pnl_service.py) — the GROSS values
 * these tests used to assert are stale by exactly the fee drag.
 */

import { describe, test, expect } from 'vitest'
import { calculateUnrealizedPnL, calculateOverallStats } from './helpers'
import type { Position } from '../../types'
import type { PositionWithPnL } from './helpers'

describe('calculateUnrealizedPnL', () => {
  test('calculates PnL for BTC-quoted position with current price', () => {
    const position = {
      status: 'open',
      product_id: 'ETH-BTC',
      average_buy_price: 0.05,
      total_base_acquired: 10,
      total_quote_spent: 0.5,
      btc_usd_price_at_open: 50000,
    } as unknown as Position

    const result = calculateUnrealizedPnL(position, 0.06, 67000)
    expect(result).not.toBeNull()
    // NET (fee-adjusted), mirroring backend calculate_profit:
    // value = 10 * 0.06 = 0.6; feeRate = 0.006 (no recorded entry fee);
    // exitFee = 0.0036; costBasis = 0.5; net = 0.6 - 0.0036 - 0.5 = 0.0964
    expect(result!.quote).toBeCloseTo(0.0964)
    expect(result!.quoteCurrency).toBe('BTC')
    expect(result!.percent).toBeCloseTo(19.28) // 0.0964/0.5 * 100
    expect(result!.usd).toBeCloseTo(6458.8) // 0.0964 * 67000 (live BTC price)
    expect(result!.currentPrice).toBe(0.06)
  })

  test('falls back to average buy price when no current price', () => {
    const position = {
      status: 'open',
      product_id: 'ETH-BTC',
      average_buy_price: 0.05,
      total_base_acquired: 10,
      total_quote_spent: 0.5,
      btc_usd_price_at_open: 50000,
    } as unknown as Position

    const result = calculateUnrealizedPnL(position)
    expect(result).not.toBeNull()
    // Uses avg buy price: value = 10 * 0.05 = 0.5, exitFee = 0.003,
    // costBasis = 0.5 → net -0.003 (flat is no longer exactly zero once fees land)
    expect(result!.quote).toBeCloseTo(-0.003)
    expect(result!.percent).toBeCloseTo(-0.6)
  })

  test('returns null for non-open position', () => {
    const position = { status: 'closed' } as unknown as Position
    expect(calculateUnrealizedPnL(position)).toBeNull()
  })

  test('handles zero cost basis', () => {
    const position = {
      status: 'open',
      product_id: 'ETH-BTC',
      average_buy_price: 100,
      total_base_acquired: 0,
      total_quote_spent: 0,
      btc_usd_price_at_open: 50000,
    } as unknown as Position

    const result = calculateUnrealizedPnL(position, 100)
    expect(result).not.toBeNull()
    expect(result!.percent).toBe(0) // No div by zero
  })

  test('USD-quoted position PnL is already in USD', () => {
    // BTC-USD with $100 profit should NOT be multiplied by btc_usd_price
    const position = {
      status: 'open',
      product_id: 'BTC-USD',
      average_buy_price: 60000,
      total_base_acquired: 1,
      total_quote_spent: 60000,
      btc_usd_price_at_open: 60000,
    } as unknown as Position

    // Current BTC price is $60100 → +$100 GROSS, but NET of both fee legs:
    // exitFee = 60100 * 0.006 = 360.6 → 60100 - 360.6 - 60000 = -260.6.
    // The backend authority reports this same net loss; the gross +100 is what
    // the user must NOT see.
    const result = calculateUnrealizedPnL(position, 60100, 60100)
    expect(result).not.toBeNull()
    expect(result!.quote).toBeCloseTo(-260.6)
    expect(result!.quoteCurrency).toBe('USD')
    expect(result!.usd).toBeCloseTo(-260.6) // NOT -260.6 * 60100!
  })

  test('BTC-quoted position uses live btcUsdPrice for USD conversion', () => {
    const position = {
      status: 'open',
      product_id: 'ETH-BTC',
      average_buy_price: 0.05,
      total_base_acquired: 10,
      total_quote_spent: 0.5,
      btc_usd_price_at_open: 50000,
    } as unknown as Position

    // Net PnL = 0.0964 BTC, live BTC price = 67000
    const result = calculateUnrealizedPnL(position, 0.06, 67000)
    expect(result).not.toBeNull()
    expect(result!.usd).toBeCloseTo(6458.8) // 0.0964 * 67000 (live price, not 50000 at-open)
  })

  test('BTC-quoted falls back to btc_usd_price_at_open when no live price', () => {
    const position = {
      status: 'open',
      product_id: 'ETH-BTC',
      average_buy_price: 0.05,
      total_base_acquired: 10,
      total_quote_spent: 0.5,
      btc_usd_price_at_open: 50000,
    } as unknown as Position

    const result = calculateUnrealizedPnL(position, 0.06) // no btcUsdPrice
    expect(result).not.toBeNull()
    expect(result!.usd).toBeCloseTo(4820) // 0.0964 * 50000 (fallback)
  })

  test('returns quoteCurrency extracted from product_id', () => {
    const btcQuoted = {
      status: 'open', product_id: 'ETH-BTC',
      average_buy_price: 1, total_base_acquired: 1, total_quote_spent: 1, btc_usd_price_at_open: 50000,
    } as unknown as Position
    const usdQuoted = {
      status: 'open', product_id: 'BTC-USD',
      average_buy_price: 1, total_base_acquired: 1, total_quote_spent: 1, btc_usd_price_at_open: 50000,
    } as unknown as Position
    const usdcQuoted = {
      status: 'open', product_id: 'ETH-USDC',
      average_buy_price: 1, total_base_acquired: 1, total_quote_spent: 1, btc_usd_price_at_open: 50000,
    } as unknown as Position

    expect(calculateUnrealizedPnL(btcQuoted)!.quoteCurrency).toBe('BTC')
    expect(calculateUnrealizedPnL(usdQuoted)!.quoteCurrency).toBe('USD')
    expect(calculateUnrealizedPnL(usdcQuoted)!.quoteCurrency).toBe('USDC')
  })

  test('unknown quote currency returns zero USD', () => {
    const position = {
      status: 'open',
      product_id: 'BTC-XYZ',
      average_buy_price: 100,
      total_base_acquired: 2,
      total_quote_spent: 200,
      btc_usd_price_at_open: 50000,
    } as unknown as Position

    const result = calculateUnrealizedPnL(position, 110) // 20 XYZ gross → 18.68 net
    expect(result).not.toBeNull()
    expect(result!.quote).toBeCloseTo(18.68)
    expect(result!.quoteCurrency).toBe('XYZ')
    expect(result!.usd).toBeNull() // No conversion available: unknown, never 0
  })

  test('ETH-quoted position converts via ethUsdPrice', () => {
    const position = {
      status: 'open',
      product_id: 'SOL-ETH',
      average_buy_price: 0.05,
      total_base_acquired: 10,
      total_quote_spent: 0.5,
      btc_usd_price_at_open: 50000,
    } as unknown as Position

    // NET (fee-adjusted), same legs as the ETH-BTC case: net = 0.0964 ETH
    const result = calculateUnrealizedPnL(position, 0.06, 67000, 3000)
    expect(result).not.toBeNull()
    expect(result!.quoteCurrency).toBe('ETH')
    expect(result!.quote).toBeCloseTo(0.0964)
    expect(result!.usd).toBeCloseTo(0.0964 * 3000) // live ETH price, not 0
  })

  test('ETH-quoted without a price is null-unknown, never 0', () => {
    const position = {
      status: 'open',
      product_id: 'SOL-ETH',
      average_buy_price: 0.05,
      total_base_acquired: 10,
      total_quote_spent: 0.5,
      btc_usd_price_at_open: 50000,
    } as unknown as Position

    const result = calculateUnrealizedPnL(position, 0.06, 67000) // no ethUsdPrice
    expect(result).not.toBeNull()
    expect(result!.quote).toBeCloseTo(0.0964)
    expect(result!.usd).toBeNull()
  })

  test('BTC-quoted without any price is null-unknown, never 0', () => {
    const position = {
      status: 'open',
      product_id: 'ETH-BTC',
      average_buy_price: 0.05,
      total_base_acquired: 10,
      total_quote_spent: 0.5,
    } as unknown as Position

    const result = calculateUnrealizedPnL(position, 0.06) // no live, no at-open price
    expect(result).not.toBeNull()
    expect(result!.quote).toBeCloseTo(0.0964)
    expect(result!.usd).toBeNull()
  })
})

describe('calculateOverallStats', () => {
  test('calculates stats for multiple BTC-quoted positions', () => {
    const positions = [
      {
        product_id: 'ETH-BTC',
        total_quote_spent: 0.5,
        max_quote_allowed: 1.0,
        _cachedPnL: { quote: 0.05, quoteCurrency: 'BTC', usd: 2500 },
      },
      {
        product_id: 'SOL-BTC',
        total_quote_spent: 0.3,
        max_quote_allowed: 0.5,
        _cachedPnL: { quote: -0.02, quoteCurrency: 'BTC', usd: -1000 },
      },
    ] as unknown as PositionWithPnL[]

    const stats = calculateOverallStats(positions)
    expect(stats.activeTrades).toBe(2)
    expect(stats.reservedByQuote.BTC).toBeCloseTo(0.8) // 0.5 + 0.3
    expect(stats.totalBudgetByQuote.BTC).toBeCloseTo(1.5) // 1.0 + 0.5
    expect(stats.uPnLByQuote.BTC).toBeCloseTo(0.03) // 0.05 - 0.02
    expect(stats.uPnLUSD).toBeCloseTo(1500) // 2500 - 1000
  })

  test('handles empty array', () => {
    const stats = calculateOverallStats([])
    expect(stats.activeTrades).toBe(0)
    expect(stats.uPnLUSD).toBe(0)
    expect(Object.keys(stats.uPnLByQuote)).toHaveLength(0)
  })

  test('groups by quote currency', () => {
    const positions = [
      {
        product_id: 'ETH-BTC',
        total_quote_spent: 0.5,
        max_quote_allowed: 1.0,
        _cachedPnL: { quote: 0, quoteCurrency: 'BTC', usd: 0 },
      },
      {
        product_id: 'BTC-USD',
        total_quote_spent: 50000,
        max_quote_allowed: 100000,
        _cachedPnL: { quote: 0, quoteCurrency: 'USD', usd: 0 },
      },
    ] as unknown as PositionWithPnL[]

    const stats = calculateOverallStats(positions)
    expect(stats.reservedByQuote.BTC).toBeCloseTo(0.5)
    expect(stats.reservedByQuote.USD).toBeCloseTo(50000)
  })

  test('mixed currencies have correct USD total', () => {
    // 1 BTC-quoted (+0.05 BTC at $67k = $3350) + 1 USD-quoted (+$100)
    const positions = [
      {
        product_id: 'ETH-BTC',
        total_quote_spent: 0.5,
        max_quote_allowed: 1.0,
        _cachedPnL: { quote: 0.05, quoteCurrency: 'BTC', usd: 3350 },
      },
      {
        product_id: 'BTC-USD',
        total_quote_spent: 60000,
        max_quote_allowed: 100000,
        _cachedPnL: { quote: 100, quoteCurrency: 'USD', usd: 100 },
      },
    ] as unknown as PositionWithPnL[]

    const stats = calculateOverallStats(positions)
    expect(stats.uPnLUSD).toBeCloseTo(3450) // 3350 + 100
  })

  test('null-unknown USD is tracked, never silently folded into the total', () => {
    // 1 priced (+$100) + 1 unpriced (null USD, +0.05 BTC quote): the USD
    // total must be $100 with 1 unknown — not $100 presented as complete.
    const positions = [
      {
        product_id: 'BTC-USD',
        total_quote_spent: 60000,
        max_quote_allowed: 100000,
        _cachedPnL: { quote: 100, quoteCurrency: 'USD', usd: 100 },
      },
      {
        product_id: 'ETH-BTC',
        total_quote_spent: 0.5,
        max_quote_allowed: 1.0,
        _cachedPnL: { quote: 0.05, quoteCurrency: 'BTC', usd: null },
      },
    ] as unknown as PositionWithPnL[]

    const stats = calculateOverallStats(positions)
    expect(stats.uPnLUSD).toBeCloseTo(100)
    expect(stats.uPnLUsdUnknown).toBe(1)
    // The quote leg still aggregates — only the USD total is partial.
    expect(stats.uPnLByQuote['BTC']).toBeCloseTo(0.05)
    expect(stats.uPnLByQuote['USD']).toBeCloseTo(100)
  })

  test('fully priced positions report zero unknown', () => {
    const positions = [
      {
        product_id: 'BTC-USD',
        total_quote_spent: 60000,
        max_quote_allowed: 100000,
        _cachedPnL: { quote: 100, quoteCurrency: 'USD', usd: 100 },
      },
    ] as unknown as PositionWithPnL[]

    const stats = calculateOverallStats(positions)
    expect(stats.uPnLUSD).toBeCloseTo(100)
    expect(stats.uPnLUsdUnknown).toBe(0)
  })

  test('uPnLByQuote separates currencies', () => {
    const positions = [
      {
        product_id: 'ETH-BTC',
        total_quote_spent: 0.5,
        max_quote_allowed: 1.0,
        _cachedPnL: { quote: 0.05, quoteCurrency: 'BTC', usd: 3350 },
      },
      {
        product_id: 'BTC-USD',
        total_quote_spent: 60000,
        max_quote_allowed: 100000,
        _cachedPnL: { quote: 100, quoteCurrency: 'USD', usd: 100 },
      },
    ] as unknown as PositionWithPnL[]

    const stats = calculateOverallStats(positions)
    expect(stats.uPnLByQuote['BTC']).toBeCloseTo(0.05)
    expect(stats.uPnLByQuote['USD']).toBeCloseTo(100)
  })
})
