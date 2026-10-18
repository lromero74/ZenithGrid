/**
 * PortfolioManagement — cache writeback regression test
 *
 * Guards against the bug where toggling rebalance/auto-buy mode did not write
 * through to the sessionStorage cache, causing the UI to revert to the old
 * enabled state after a page refresh within the 5-minute cache window.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react'
import '@testing-library/jest-dom'
import React from 'react'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

// ─── Mock heavy dependencies ─────────────────────────────────────────────────

vi.mock('../../hooks/usePermission', () => ({
  usePermission: () => true,
}))

vi.mock('recharts', () => ({
  PieChart: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  Pie: () => null,
  Cell: () => null,
  Tooltip: () => null,
  ResponsiveContainer: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
}))

// API mocks — factories must NOT reference hoisted module-level variables.
// All values are literals; per-test behavior is set via mockImplementation.
const mockGetAutoBuySettings = vi.fn()
const mockUpdateAutoBuySettings = vi.fn()
const mockGetRebalanceSettings = vi.fn()
const mockUpdateRebalanceSettings = vi.fn()
const mockGetRebalanceStatus = vi.fn()
const mockGetDustSettings = vi.fn()
const mockGetBlacklistLiquidationSettings = vi.fn()
const mockUpdateBlacklistLiquidationSettings = vi.fn()
const mockBotsApiGetAll = vi.fn()
const mockGetAccountBots = vi.fn()

vi.mock('../../services/api', () => ({
  autoBuyApi: {
    getSettings: (...args: unknown[]) => mockGetAutoBuySettings(...args),
    updateSettings: (...args: unknown[]) => mockUpdateAutoBuySettings(...args),
  },
  rebalanceApi: {
    getSettings: (...args: unknown[]) => mockGetRebalanceSettings(...args),
    updateSettings: (...args: unknown[]) => mockUpdateRebalanceSettings(...args),
    getStatus: (...args: unknown[]) => mockGetRebalanceStatus(...args),
  },
  dustApi: {
    getSettings: (...args: unknown[]) => mockGetDustSettings(...args),
    updateSettings: vi.fn().mockResolvedValue({
      enabled: false,
      threshold_usd: 5,
      last_sweep_at: null,
      dust_positions: [],
    }),
  },
  blacklistLiquidationApi: {
    getSettings: (...args: unknown[]) => mockGetBlacklistLiquidationSettings(...args),
    updateSettings: (...args: unknown[]) => mockUpdateBlacklistLiquidationSettings(...args),
  },
  botsApi: {
    getBots: (...args: unknown[]) => mockBotsApiGetAll(...args),
    getAll: (...args: unknown[]) => mockBotsApiGetAll(...args),
  },
  accountApi: {
    getBots: (...args: unknown[]) => mockGetAccountBots(...args),
  },
}))

// ─── Import component (after mocks) ──────────────────────────────────────────

import { PortfolioManagement } from './PortfolioManagement'
import { loadCache } from './PortfolioManagement.helpers'

// ─── Test helpers ─────────────────────────────────────────────────────────────

const CACHE_KEY = 'portfolioMgmtCache'
const ACCOUNT_ID = 1

const makeRebalanceSettings = (enabled: boolean) => ({
  enabled,
  target_usd_pct: 34,
  target_btc_pct: 33,
  target_eth_pct: 33,
  target_usdc_pct: 0,
  target_usdt_pct: 0,
  drift_threshold_pct: 5,
  check_interval_minutes: 60,
  min_trade_pct: 5,
  min_balance_usd: 0,
  min_balance_btc: 0,
  min_balance_eth: 0,
  min_balance_usdc: 0,
  min_balance_usdt: 0,
})

const makeAutoBuySettings = (enabled: boolean) => ({
  enabled,
  check_interval_minutes: 5,
  order_type: 'market',
  usd_enabled: false,
  usd_min: 10,
  usdc_enabled: false,
  usdc_min: 10,
  usdt_enabled: false,
  usdt_min: 10,
})

const makeDustSettings = () => ({
  enabled: false,
  threshold_usd: 5,
  last_sweep_at: null,
  dust_positions: [],
})

const makeRebalanceStatus = (enabled: boolean) => ({
  account_id: ACCOUNT_ID,
  current_usd_pct: 34, current_btc_pct: 33, current_eth_pct: 33,
  current_usdc_pct: 0, current_usdt_pct: 0,
  total_value_usd: 1000,
  target_usd_pct: 34, target_btc_pct: 33, target_eth_pct: 33,
  target_usdc_pct: 0, target_usdt_pct: 0,
  rebalance_enabled: enabled,
  min_balance_usd: 0, min_balance_btc: 0, min_balance_eth: 0,
  min_balance_usdc: 0, min_balance_usdt: 0,
  reserve_value_usd: 0, deployable_value_usd: 1000,
  reserve_usd_pct: 0, reserve_btc_pct: 0, reserve_eth_pct: 0,
  reserve_usdc_pct: 0, reserve_usdt_pct: 0,
})

const testAccount = { id: ACCOUNT_ID, name: 'Test CEX', type: 'cex' }

function readCache() {
  const raw = sessionStorage.getItem(CACHE_KEY)
  return raw ? JSON.parse(raw) : null
}

function writeCache(rebalanceEnabled: boolean, autoBuyEnabled: boolean) {
  const cache = {
    version: 3,
    userId: 1,
    accountIds: [ACCOUNT_ID],
    autoBuy: { [ACCOUNT_ID]: makeAutoBuySettings(autoBuyEnabled) },
    rebalance: { [ACCOUNT_ID]: makeRebalanceSettings(rebalanceEnabled) },
    dust: { [ACCOUNT_ID]: makeDustSettings() },
    stablecoinBotAccountIds: [],
    timestamp: Date.now(),
  }
  sessionStorage.setItem(CACHE_KEY, JSON.stringify(cache))
}

// ─── Tests ───────────────────────────────────────────────────────────────────

describe('PortfolioManagement — cache writeback on mode toggle', () => {
  beforeEach(() => {
    sessionStorage.clear()
    mockGetAutoBuySettings.mockResolvedValue(makeAutoBuySettings(false))
    mockUpdateAutoBuySettings.mockResolvedValue(makeAutoBuySettings(false))
    mockGetRebalanceSettings.mockResolvedValue(makeRebalanceSettings(false))
    mockUpdateRebalanceSettings.mockResolvedValue(makeRebalanceSettings(false))
    mockGetRebalanceStatus.mockResolvedValue(makeRebalanceStatus(false))
    mockGetDustSettings.mockResolvedValue(makeDustSettings())
    mockGetBlacklistLiquidationSettings.mockResolvedValue({ auto_liquidate_blacklisted: false })
    mockUpdateBlacklistLiquidationSettings.mockImplementation(async (_id: unknown, s: unknown) => s)
    mockBotsApiGetAll.mockResolvedValue([])
    mockGetAccountBots.mockResolvedValue({ account_id: ACCOUNT_ID, bots: [] })
  })

  afterEach(() => {
    sessionStorage.clear()
    vi.clearAllMocks()
  })

  it('does not block portfolio settings on the full bot portfolio request', async () => {
    mockBotsApiGetAll.mockReturnValue(new Promise(() => {}))

    render(<PortfolioManagement accounts={[testAccount]} userId={1} />)

    await waitFor(() => {
      expect(screen.queryByText('Loading portfolio settings...')).not.toBeInTheDocument()
    })
    expect(screen.getByText('Test CEX')).toBeInTheDocument()
    expect(mockGetAccountBots).toHaveBeenCalledWith(ACCOUNT_ID)
    expect(mockBotsApiGetAll).not.toHaveBeenCalled()
  })

  it('does not block portfolio settings when bot summaries are still pending', async () => {
    mockGetAccountBots.mockReturnValue(new Promise(() => {}))

    render(<PortfolioManagement accounts={[testAccount]} userId={1} />)

    expect(await screen.findByText('Test CEX')).toBeInTheDocument()
    expect(screen.queryByText('Loading portfolio settings...')).not.toBeInTheDocument()
  })

  it('clears the settings spinner when optional bot summaries fail', async () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined)
    mockUpdateAutoBuySettings.mockResolvedValue(makeAutoBuySettings(true))
    mockGetAccountBots.mockRejectedValue(new Error('summary unavailable'))

    render(<PortfolioManagement accounts={[testAccount]} userId={1} />)

    expect(await screen.findByText('Test CEX')).toBeInTheDocument()
    expect(screen.queryByText('Loading portfolio settings...')).not.toBeInTheDocument()
    expect(mockGetAccountBots).toHaveBeenCalledWith(ACCOUNT_ID)
    fireEvent.click(screen.getByRole('button', { name: 'Auto-Buy BTC' }))
    expect(await screen.findByText('Warning:')).toBeInTheDocument()
    consoleError.mockRestore()
  })

  it('fails the stablecoin warning closed when the backend bot query degraded', async () => {
    mockUpdateAutoBuySettings.mockResolvedValue(makeAutoBuySettings(true))
    mockGetAccountBots.mockResolvedValue({
      account_id: ACCOUNT_ID,
      account_name: 'Test CEX',
      bot_count: 0,
      bots_available: false,
      bots: [],
    })

    render(<PortfolioManagement accounts={[testAccount]} userId={1} />)

    await screen.findByText('Test CEX')
    fireEvent.click(screen.getByRole('button', { name: 'Auto-Buy BTC' }))
    expect(await screen.findByText('Warning:')).toBeInTheDocument()
  })

  it('detects stablecoin pairs from lightweight multi-pair bot summaries', async () => {
    mockUpdateAutoBuySettings.mockResolvedValue(makeAutoBuySettings(true))
    mockGetAccountBots.mockResolvedValue({
      account_id: ACCOUNT_ID,
      account_name: 'Test CEX',
      bot_count: 1,
      bots: [{
        id: 11,
        name: 'Multi Pair',
        strategy_type: 'rsi',
        is_active: true,
        product_ids: ['BTC-EUR', 'ETH-USD'],
      }],
    })

    render(<PortfolioManagement accounts={[testAccount]} userId={1} />)

    await screen.findByText('Test CEX')
    fireEvent.click(screen.getByRole('button', { name: 'Auto-Buy BTC' }))
    expect(await screen.findByText('Warning:')).toBeInTheDocument()
  })

  it('rejects the old full-bot cache schema', () => {
    sessionStorage.setItem(CACHE_KEY, JSON.stringify({
      autoBuy: {},
      rebalance: {},
      dust: {},
      bots: [],
      timestamp: Date.now(),
    }))

    expect(loadCache()).toBeNull()
  })

  it('rejects a fresh cache when the mounted account set changes', async () => {
    writeCache(true, false)
    const first = render(<PortfolioManagement accounts={[testAccount]} userId={1} />)
    expect(await screen.findByText('Test CEX')).toBeInTheDocument()
    first.unmount()
    vi.clearAllMocks()
    mockGetAutoBuySettings.mockResolvedValue(makeAutoBuySettings(false))
    mockGetRebalanceSettings.mockResolvedValue(makeRebalanceSettings(false))
    mockGetDustSettings.mockResolvedValue(makeDustSettings())
    mockGetAccountBots.mockResolvedValue({ account_id: 2, bots: [] })
    const otherAccount = { id: 2, name: 'Other CEX', type: 'cex' }

    render(<PortfolioManagement accounts={[otherAccount]} userId={2} />)

    expect(screen.getByText('Loading portfolio settings...')).toBeInTheDocument()
    expect(await screen.findByText('Other CEX')).toBeInTheDocument()
    expect(mockGetAutoBuySettings).toHaveBeenCalledWith(2)
    expect(mockGetRebalanceSettings).toHaveBeenCalledWith(2)
    expect(mockGetAccountBots).toHaveBeenCalledWith(2)
  })

  it('does not repopulate the session cache after an in-flight load is unmounted', async () => {
    let resolveAutoBuy!: (value: ReturnType<typeof makeAutoBuySettings>) => void
    mockGetAutoBuySettings.mockReturnValue(new Promise(resolve => { resolveAutoBuy = resolve }))

    const view = render(<PortfolioManagement accounts={[testAccount]} userId={1} />)
    view.unmount()
    sessionStorage.clear()
    await act(async () => {
      resolveAutoBuy(makeAutoBuySettings(false))
      await Promise.resolve()
    })

    expect(sessionStorage.getItem(CACHE_KEY)).toBeNull()
  })

  it('ignores an old account load after a same-count identity replacement', async () => {
    let resolveOldAutoBuy!: (value: ReturnType<typeof makeAutoBuySettings>) => void
    mockGetAutoBuySettings.mockImplementation((accountId: number) => (
      accountId === ACCOUNT_ID
        ? new Promise(resolve => { resolveOldAutoBuy = resolve })
        : Promise.resolve(makeAutoBuySettings(false))
    ))
    mockGetAccountBots.mockImplementation((accountId: number) => Promise.resolve({
      account_id: accountId,
      account_name: accountId === ACCOUNT_ID ? 'Test CEX' : 'Other CEX',
      bot_count: 0,
      bots_available: true,
      bots: [],
    }))
    const otherAccount = { id: 2, name: 'Other CEX', type: 'cex' }

    const view = render(<PortfolioManagement accounts={[testAccount]} userId={1} />)
    view.rerender(<PortfolioManagement accounts={[otherAccount]} userId={2} />)
    expect(await screen.findByText('Other CEX')).toBeInTheDocument()
    await act(async () => {
      resolveOldAutoBuy(makeAutoBuySettings(true))
      await Promise.resolve()
    })

    const cache = readCache()
    expect(cache.userId).toBe(2)
    expect(cache.accountIds).toEqual([2])
    expect(cache.autoBuy[ACCOUNT_ID]).toBeUndefined()
  })

  it('does not repopulate the session cache after an in-flight save is unmounted', async () => {
    writeCache(true, false)
    let resolveRebalance!: (value: ReturnType<typeof makeRebalanceSettings>) => void
    mockUpdateAutoBuySettings.mockResolvedValue(makeAutoBuySettings(false))
    mockUpdateRebalanceSettings.mockReturnValue(new Promise(resolve => { resolveRebalance = resolve }))

    const view = render(<PortfolioManagement accounts={[testAccount]} userId={1} />)
    fireEvent.click(await screen.findByRole('button', { name: /^off$/i }))
    await waitFor(() => expect(mockUpdateRebalanceSettings).toHaveBeenCalled())
    view.unmount()
    sessionStorage.clear()
    await act(async () => {
      resolveRebalance(makeRebalanceSettings(false))
      await Promise.resolve()
    })

    expect(sessionStorage.getItem(CACHE_KEY)).toBeNull()
  })

  it('writes enabled=false to cache when toggling rebalancing off', async () => {
    // Pre-populate cache with rebalancing ON (simulates a prior page load)
    writeCache(true, false)

    mockUpdateAutoBuySettings.mockResolvedValue(makeAutoBuySettings(false))
    mockUpdateRebalanceSettings.mockResolvedValue(makeRebalanceSettings(false))

    render(<PortfolioManagement accounts={[testAccount]} userId={1} />)

    // Wait for component to render with cached data
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /rebalancing/i })).toBeInTheDocument()
    })

    const fetchedAt = readCache()?.timestamp

    // Toggle to off
    const offButton = screen.getByRole('button', { name: /^off$/i })
    fireEvent.click(offButton)

    // Wait for the PUT to complete
    await waitFor(() => {
      expect(mockUpdateRebalanceSettings).toHaveBeenCalledWith(
        ACCOUNT_ID,
        expect.objectContaining({ enabled: false }),
      )
    })

    // Cache must reflect enabled=false so a page refresh within the TTL window
    // shows the correct state
    const cache = readCache()
    expect(cache).not.toBeNull()
    expect(cache.rebalance[ACCOUNT_ID].enabled).toBe(false)
    expect(cache.autoBuy[ACCOUNT_ID].enabled).toBe(false)
    expect(cache.timestamp).toBe(fetchedAt)
  })

  it('writes enabled=true to cache when toggling rebalancing on', async () => {
    writeCache(false, false)

    mockUpdateRebalanceSettings.mockResolvedValue(makeRebalanceSettings(true))
    mockGetRebalanceStatus.mockResolvedValue(makeRebalanceStatus(true))

    render(<PortfolioManagement accounts={[testAccount]} userId={1} />)

    await waitFor(() => {
      expect(screen.getByRole('button', { name: /rebalancing/i })).toBeInTheDocument()
    })

    // Click the "Rebalancing" option in the mode selector
    const buttons = screen.getAllByRole('button', { name: /rebalancing/i })
    fireEvent.click(buttons[0])

    await waitFor(() => {
      expect(mockUpdateRebalanceSettings).toHaveBeenCalledWith(
        ACCOUNT_ID,
        expect.objectContaining({ enabled: true }),
      )
    })

    const cache = readCache()
    expect(cache).not.toBeNull()
    expect(cache.rebalance[ACCOUNT_ID].enabled).toBe(true)
  })

  it('auto-buy cache entry is also updated when toggling rebalance off', async () => {
    // When switching to "off", BOTH auto-buy and rebalance entries must be written
    // to the cache — otherwise enabling auto-buy after a refresh would show stale data.
    writeCache(true, false)

    mockUpdateAutoBuySettings.mockResolvedValue(makeAutoBuySettings(false))
    mockUpdateRebalanceSettings.mockResolvedValue(makeRebalanceSettings(false))

    render(<PortfolioManagement accounts={[testAccount]} userId={1} />)

    await waitFor(() => expect(screen.getByRole('button', { name: /^off$/i })).toBeInTheDocument())

    fireEvent.click(screen.getByRole('button', { name: /^off$/i }))

    await waitFor(() => {
      expect(mockUpdateAutoBuySettings).toHaveBeenCalledWith(
        ACCOUNT_ID,
        expect.objectContaining({ enabled: false }),
      )
      expect(mockUpdateRebalanceSettings).toHaveBeenCalledWith(
        ACCOUNT_ID,
        expect.objectContaining({ enabled: false }),
      )
    })

    const cache = readCache()
    expect(cache?.autoBuy[ACCOUNT_ID].enabled).toBe(false)
    expect(cache?.rebalance[ACCOUNT_ID].enabled).toBe(false)
  })
})

describe('PortfolioManagement.tsx wiring', () => {
  const source = readFileSync(
    join(dirname(fileURLToPath(import.meta.url)), 'PortfolioManagement.tsx'),
    'utf8',
  )

  it.each(['handleModeChange', 'handleSaveAutoBuy', 'handleSaveRebalance', 'fetchStatus', 'handleSweepNow'])(
    '%s is defined once, in the state hook',
    (name) => {
      expect(source).not.toMatch(new RegExp(`const ${name} =`))
    },
  )

  it('renders from the extracted state hook', () => {
    expect(source).toMatch(/from '\.\/usePortfolioManagement'/)
  })
})
