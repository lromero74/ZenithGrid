/**
 * State, loading, caching and actions behind PortfolioManagement: auto-buy,
 * rebalancing, reserves, dust sweep and status polling per CEX account.
 * The component only renders what this hook returns.
 */
import { useState, useEffect, useCallback, useMemo, useRef } from 'react'
import {
  accountApi, autoBuyApi, rebalanceApi, dustApi, blacklistLiquidationApi,
  type AutoBuySettings, type RebalanceSettings, type RebalanceStatus,
  type DustSweepSettings, type BlacklistLiquidationSettings,
} from '../../services/api'
import { usePermission } from '../../hooks/usePermission'
import {
  CURRENCIES, MODE_OPTIONS,
  CACHE_STALE_MS, loadCache, saveCache,
  type CurrencySlider, type PortfolioMode, type PortfolioCache,
} from './PortfolioManagement.helpers'

export interface Account {
  id: number
  name: string
  type: string
  exchange?: string
  membership_role?: 'manager' | 'shadow' | null
}

export function usePortfolioManagement(accounts: Account[], userId: number) {
  const canWrite = usePermission('accounts', 'write')
  const cexAccounts = useMemo(() => accounts.filter(a => a.type === 'cex'), [accounts])
  const accountIds = useMemo(
    () => cexAccounts.map(account => account.id).sort((a, b) => a - b),
    [cexAccounts],
  )
  const accountSignature = accountIds.join(',')
  const [initialCache] = useState(() => {
    const cached = loadCache()
    if (
      cached?.userId !== userId
      || cached.accountIds.join(',') !== accountSignature
    ) return null
    return cached
  })
  const cacheRef = useRef<PortfolioCache | null>(initialCache)
  const [autoBuySettings, setAutoBuySettings] = useState<Record<number, AutoBuySettings>>(
    cacheRef.current?.autoBuy ?? {}
  )
  const [rebalanceSettings, setRebalanceSettings] = useState<Record<number, RebalanceSettings>>(
    cacheRef.current?.rebalance ?? {}
  )
  const [statuses, setStatuses] = useState<Record<number, RebalanceStatus>>({})
  const [stablecoinBotAccountIds, setStablecoinBotAccountIds] = useState<number[]>(
    cacheRef.current?.stablecoinBotAccountIds ?? []
  )
  const [saving, setSaving] = useState<number | null>(null)
  const [loadingStatus, setLoadingStatus] = useState<number | null>(null)
  const [message, setMessage] = useState<{ type: 'success' | 'error'; text: string } | null>(null)
  const [chartView, setChartView] = useState<'pie' | 'bar'>('bar')
  const [reservesOpen, setReservesOpen] = useState<Record<number, boolean>>({})
  const [dustSettings, setDustSettings] = useState<Record<number, DustSweepSettings>>(
    cacheRef.current?.dust ?? {}
  )
  const [sweeping, setSweeping] = useState<number | null>(null)
  const [dustOpen, setDustOpen] = useState<Record<number, boolean>>({})
  const [blacklistLiquidation, setBlacklistLiquidation] = useState<Record<number, BlacklistLiquidationSettings>>({})
  const [loading, setLoading] = useState(!cacheRef.current)
  const fetchingIdentityRef = useRef<string | null>(null)
  const requestIdentityRef = useRef('')
  const stablecoinAccountIdsRef = useRef(stablecoinBotAccountIds)

  // Load all settings on mount (from cache instantly, fetch if stale or missing)
  useEffect(() => {
    let active = true
    const requestIdentity = `${userId}:${accountSignature}`
    requestIdentityRef.current = requestIdentity
    const cleanup = () => {
      active = false
      if (requestIdentityRef.current === requestIdentity) requestIdentityRef.current = ''
      if (fetchingIdentityRef.current === requestIdentity) fetchingIdentityRef.current = null
    }
    const cached = cacheRef.current
    const cacheMatches = cached?.userId === userId
      && cached.accountIds.join(',') === accountSignature
    const stablecoinFallback = cacheMatches
      ? cached.stablecoinBotAccountIds
      : accountIds

    if (!cacheMatches) {
      cacheRef.current = null
      setAutoBuySettings({})
      setRebalanceSettings({})
      setDustSettings({})
      setBlacklistLiquidation({})
      setStatuses({})
      setMessage(null)
      setSaving(null)
      setLoadingStatus(null)
      setSweeping(null)
    }
    stablecoinAccountIdsRef.current = stablecoinFallback
    setStablecoinBotAccountIds(stablecoinFallback)

    if (cexAccounts.length === 0) {
      setLoading(false)
      return cleanup
    }

    // Bot summaries only drive the stablecoin conflict warning. They refresh on
    // every mount, but never hold the settings controls behind their request.
    Promise.all(cexAccounts.map(async (account) => {
      try {
        const data = await accountApi.getBots(account.id)
        return { accountId: account.id, data }
      } catch (err) {
        console.error(`Failed to load bot summaries for account ${account.id}:`, err)
        return { accountId: account.id, data: null }
      }
    })).then((botResults) => {
      if (!active || requestIdentityRef.current !== requestIdentity) return
      const stablecoinAccounts = botResults
        .filter(({ data }) => (
          data === null || data.bots_available === false || data.bots.some(bot => bot.product_ids.some(productId => {
            const quoteCurrency = productId.split('-')[1]
            return quoteCurrency && ['USD', 'USDC', 'USDT'].includes(quoteCurrency)
          }))
        ))
        .map(({ accountId }) => accountId)
      stablecoinAccountIdsRef.current = stablecoinAccounts
      setStablecoinBotAccountIds(stablecoinAccounts)
      if (cacheRef.current) {
        const nextCache = { ...cacheRef.current, stablecoinBotAccountIds: stablecoinAccounts }
        cacheRef.current = nextCache
        saveCache(nextCache)
      }
    })

    if (cacheMatches && Date.now() - cached.timestamp < CACHE_STALE_MS) {
      setLoading(false)
      return cleanup
    }
    if (fetchingIdentityRef.current === requestIdentity) return cleanup

    fetchingIdentityRef.current = requestIdentity
    if (!cacheMatches) setLoading(true)

    Promise.all([
      Promise.all(cexAccounts.map(async (account) => {
        try {
          const data = await autoBuyApi.getSettings(account.id)
          return { accountId: account.id, data }
        } catch (err) {
          console.error(`Failed to load auto-buy settings for account ${account.id}:`, err)
          return { accountId: account.id, data: null }
        }
      })),
      Promise.all(cexAccounts.map(async (account) => {
        try {
          const data = await rebalanceApi.getSettings(account.id)
          return { accountId: account.id, data }
        } catch (err) {
          console.error(`Failed to load rebalance settings for account ${account.id}:`, err)
          return { accountId: account.id, data: null }
        }
      })),
      Promise.all(cexAccounts.map(async (account) => {
        try {
          const data = await dustApi.getSettings(account.id)
          return { accountId: account.id, data }
        } catch (err) {
          console.error(`Failed to load dust settings for account ${account.id}:`, err)
          return { accountId: account.id, data: null }
        }
      })),
      Promise.all(cexAccounts.map(async (account) => {
        try {
          const data = await blacklistLiquidationApi.getSettings(account.id)
          return { accountId: account.id, data }
        } catch (err) {
          console.error(`Failed to load blacklist liquidation settings for account ${account.id}:`, err)
          return { accountId: account.id, data: null }
        }
      })),
    ]).then(([abResults, rbResults, dustResults, blResults]) => {
      if (!active || requestIdentityRef.current !== requestIdentity) return
      const abMap: Record<number, AutoBuySettings> = {}
      abResults.forEach(({ accountId, data }) => { if (data) abMap[accountId] = data })
      setAutoBuySettings(abMap)

      const rbMap: Record<number, RebalanceSettings> = {}
      rbResults.forEach(({ accountId, data }) => { if (data) rbMap[accountId] = data })
      setRebalanceSettings(rbMap)

      const dustMap: Record<number, DustSweepSettings> = {}
      dustResults.forEach(({ accountId, data }) => { if (data) dustMap[accountId] = data })
      setDustSettings(dustMap)

      const blMap: Record<number, BlacklistLiquidationSettings> = {}
      blResults.forEach(({ accountId, data }) => { if (data) blMap[accountId] = data })
      setBlacklistLiquidation(blMap)

      const nextCache: PortfolioCache = {
        version: 3,
        userId,
        accountIds,
        autoBuy: abMap,
        rebalance: rbMap,
        dust: dustMap,
        stablecoinBotAccountIds: stablecoinAccountIdsRef.current,
        timestamp: Date.now(),
      }
      cacheRef.current = nextCache
      saveCache(nextCache)
    }).finally(() => {
      if (!active || requestIdentityRef.current !== requestIdentity) return
      setLoading(false)
      fetchingIdentityRef.current = null
    })
    return cleanup
  }, [accountIds, accountSignature, cexAccounts, userId])

  // Initialize reserves open/closed state from localStorage + settings
  const hasAnyReserve = useCallback((rb: RebalanceSettings) => {
    return (rb.min_balance_usd || 0) > 0 || (rb.min_balance_btc || 0) > 0 ||
           (rb.min_balance_eth || 0) > 0 || (rb.min_balance_usdc || 0) > 0
  }, [])

  useEffect(() => {
    const openState: Record<number, boolean> = {}
    for (const [accountIdStr, rb] of Object.entries(rebalanceSettings)) {
      const accountId = parseInt(accountIdStr)
      const storageKey = `reserves_open_${accountId}`
      const stored = localStorage.getItem(storageKey)
      if (stored !== null) {
        openState[accountId] = stored === 'true'
      } else {
        openState[accountId] = hasAnyReserve(rb)
      }
    }
    setReservesOpen(openState)
  }, [rebalanceSettings, hasAnyReserve])

  // Initialize dust sweep open/closed state from localStorage + settings
  useEffect(() => {
    const openState: Record<number, boolean> = {}
    for (const [accountIdStr, dust] of Object.entries(dustSettings)) {
      const accountId = parseInt(accountIdStr)
      const stored = localStorage.getItem(`dust_open_${accountId}`)
      if (stored !== null) {
        openState[accountId] = stored === 'true'
      } else {
        openState[accountId] = dust.enabled
      }
    }
    setDustOpen(openState)
  }, [dustSettings])

  const toggleReservesOpen = (accountId: number) => {
    setReservesOpen(prev => {
      const newVal = !prev[accountId]
      localStorage.setItem(`reserves_open_${accountId}`, String(newVal))
      return { ...prev, [accountId]: newVal }
    })
  }

  // Derive current mode from loaded settings
  const getMode = (accountId: number): PortfolioMode => {
    const ab = autoBuySettings[accountId]
    const rb = rebalanceSettings[accountId]
    if (rb?.enabled) return 'rebalance'
    if (ab?.enabled) return 'autobuy'
    return 'off'
  }

  // Mode change handler
  const handleModeChange = async (accountId: number, newMode: PortfolioMode) => {
    const actionIdentity = requestIdentityRef.current
    const accountName = cexAccounts.find(a => a.id === accountId)?.name || 'Account'

    // Optimistic local update
    if (newMode === 'off') {
      setAutoBuySettings(prev => ({ ...prev, [accountId]: { ...prev[accountId], enabled: false } }))
      setRebalanceSettings(prev => ({ ...prev, [accountId]: { ...prev[accountId], enabled: false } }))
    } else if (newMode === 'autobuy') {
      setAutoBuySettings(prev => ({ ...prev, [accountId]: { ...prev[accountId], enabled: true } }))
      setRebalanceSettings(prev => ({ ...prev, [accountId]: { ...prev[accountId], enabled: false } }))
    } else {
      setAutoBuySettings(prev => ({ ...prev, [accountId]: { ...prev[accountId], enabled: false } }))
      setRebalanceSettings(prev => ({ ...prev, [accountId]: { ...prev[accountId], enabled: true } }))
    }

    // Write both settings to state AND the session cache so a page refresh
    // within the 5-minute cache window reflects the new mode correctly.
    const applyUpdates = (ab: AutoBuySettings, rb: RebalanceSettings) => {
      if (!actionIdentity || requestIdentityRef.current !== actionIdentity) return
      setAutoBuySettings(prev => ({ ...prev, [accountId]: ab }))
      setRebalanceSettings(prev => ({ ...prev, [accountId]: rb }))
      if (cacheRef.current) {
        const nextCache: PortfolioCache = {
          ...cacheRef.current,
          autoBuy: { ...cacheRef.current.autoBuy, [accountId]: ab },
          rebalance: { ...cacheRef.current.rebalance, [accountId]: rb },
        }
        cacheRef.current = nextCache
        saveCache(nextCache)
      }
    }

    try {
      if (newMode === 'off') {
        // Disable both
        const [updatedAb, updatedRb] = await Promise.all([
          autoBuyApi.updateSettings(accountId, { enabled: false }),
          rebalanceApi.updateSettings(accountId, { enabled: false }),
        ])
        applyUpdates(updatedAb, updatedRb)
      } else if (newMode === 'autobuy') {
        // Enable auto-buy (backend auto-disables rebalancing)
        const updatedAb = await autoBuyApi.updateSettings(accountId, {
          ...autoBuySettings[accountId],
          enabled: true,
        })
        if (!actionIdentity || requestIdentityRef.current !== actionIdentity) return
        // Refresh rebalance to reflect disabled state
        const updatedRb = await rebalanceApi.getSettings(accountId)
        applyUpdates(updatedAb, updatedRb)
      } else {
        // Enable rebalancing (backend auto-disables auto-buy)
        const updatedRb = await rebalanceApi.updateSettings(accountId, {
          ...rebalanceSettings[accountId],
          enabled: true,
        })
        if (!actionIdentity || requestIdentityRef.current !== actionIdentity) return
        // Refresh auto-buy to reflect disabled state
        const updatedAb = await autoBuyApi.getSettings(accountId)
        applyUpdates(updatedAb, updatedRb)
      }
      if (!actionIdentity || requestIdentityRef.current !== actionIdentity) return
      const modeLabel = MODE_OPTIONS.find(m => m.value === newMode)?.label || newMode
      setMessage({ type: 'success', text: `${modeLabel} ${newMode === 'off' ? 'disabled' : 'enabled'} for ${accountName}` })
      setTimeout(() => {
        if (requestIdentityRef.current === actionIdentity) setMessage(null)
      }, 3000)
    } catch (err) {
      if (!actionIdentity || requestIdentityRef.current !== actionIdentity) return
      // Revert — reload both
      try {
        const [ab, rb] = await Promise.all([
          autoBuyApi.getSettings(accountId),
          rebalanceApi.getSettings(accountId),
        ])
        if (requestIdentityRef.current !== actionIdentity) return
        applyUpdates(ab, rb)
      } catch { /* ignore reload error */ }
      if (requestIdentityRef.current !== actionIdentity) return
      setMessage({ type: 'error', text: err instanceof Error ? err.message : 'Failed to change mode' })
    }
  }

  // ─── Auto-Buy handlers ──────────────────────────────────────────────────────

  const updateAB = (accountId: number, updates: Partial<AutoBuySettings>) => {
    setAutoBuySettings(prev => ({
      ...prev,
      [accountId]: { ...prev[accountId], ...updates },
    }))
  }

  const handleSaveAutoBuy = async (accountId: number) => {
    const actionIdentity = requestIdentityRef.current
    setSaving(accountId)
    setMessage(null)
    try {
      const updated = await autoBuyApi.updateSettings(accountId, autoBuySettings[accountId])
      if (!actionIdentity || requestIdentityRef.current !== actionIdentity) return
      setAutoBuySettings(prev => {
        const next = { ...prev, [accountId]: updated }
        if (cacheRef.current) {
          const nextCache: PortfolioCache = {
            ...cacheRef.current,
            autoBuy: next,
          }
          cacheRef.current = nextCache
          saveCache(nextCache)
        }
        return next
      })
      setMessage({ type: 'success', text: `Auto-buy settings saved for ${cexAccounts.find(a => a.id === accountId)?.name}` })
      setTimeout(() => {
        if (requestIdentityRef.current === actionIdentity) setMessage(null)
      }, 3000)
    } catch (err) {
      if (!actionIdentity || requestIdentityRef.current !== actionIdentity) return
      setMessage({ type: 'error', text: err instanceof Error ? err.message : 'Failed to save' })
    } finally {
      if (actionIdentity && requestIdentityRef.current === actionIdentity) setSaving(null)
    }
  }

  const hasStablecoinBots = (accountId: number): boolean => {
    return stablecoinBotAccountIds.includes(accountId)
  }

  // ─── Rebalance handlers ─────────────────────────────────────────────────────

  const updateRB = (accountId: number, updates: Partial<RebalanceSettings>) => {
    setRebalanceSettings(prev => ({
      ...prev,
      [accountId]: { ...prev[accountId], ...updates },
    }))
  }

  const handleSliderChange = (accountId: number, changedKey: CurrencySlider['key'], newValue: number) => {
    const current = rebalanceSettings[accountId]
    if (!current) return

    const others = CURRENCIES.filter(c => c.key !== changedKey)
    const otherTotal = others.reduce((sum, c) => sum + current[c.key], 0)
    const remaining = 100 - newValue

    const updated: Record<string, number> = { [changedKey]: newValue }

    if (otherTotal > 0) {
      let allocated = 0
      others.forEach((c, i) => {
        if (i === others.length - 1) {
          updated[c.key] = Math.max(0, remaining - allocated)
        } else {
          const share = Math.max(0, Math.round((current[c.key] / otherTotal) * remaining))
          updated[c.key] = share
          allocated += share
        }
      })
    } else {
      let allocated = 0
      others.forEach((c, i) => {
        if (i === others.length - 1) {
          updated[c.key] = Math.max(0, remaining - allocated)
        } else {
          const share = Math.max(0, Math.round(remaining / others.length))
          updated[c.key] = share
          allocated += share
        }
      })
    }

    setRebalanceSettings(prev => ({
      ...prev,
      [accountId]: { ...current, ...updated },
    }))
  }

  const handleSaveRebalance = async (accountId: number) => {
    const actionIdentity = requestIdentityRef.current
    setSaving(accountId)
    setMessage(null)
    try {
      const updated = await rebalanceApi.updateSettings(accountId, rebalanceSettings[accountId])
      if (!actionIdentity || requestIdentityRef.current !== actionIdentity) return
      setRebalanceSettings(prev => {
        const next = { ...prev, [accountId]: updated }
        if (cacheRef.current) {
          const nextCache: PortfolioCache = {
            ...cacheRef.current,
            rebalance: next,
          }
          cacheRef.current = nextCache
          saveCache(nextCache)
        }
        return next
      })
      setMessage({ type: 'success', text: `Rebalance settings saved for ${cexAccounts.find(a => a.id === accountId)?.name}` })
      setTimeout(() => {
        if (requestIdentityRef.current === actionIdentity) setMessage(null)
      }, 3000)
      // Refresh status so Current Allocation reflects the new reserve settings immediately
      fetchStatus(accountId)
    } catch (err) {
      if (!actionIdentity || requestIdentityRef.current !== actionIdentity) return
      setMessage({ type: 'error', text: err instanceof Error ? err.message : 'Failed to save' })
    } finally {
      if (actionIdentity && requestIdentityRef.current === actionIdentity) setSaving(null)
    }
  }

  const fetchStatus = useCallback(async (accountId: number) => {
    const actionIdentity = requestIdentityRef.current
    setLoadingStatus(accountId)
    try {
      const status = await rebalanceApi.getStatus(accountId)
      if (!actionIdentity || requestIdentityRef.current !== actionIdentity) return
      setStatuses(prev => ({ ...prev, [accountId]: status }))
    } catch (err) {
      if (!actionIdentity || requestIdentityRef.current !== actionIdentity) return
      console.error(`Failed to load rebalance status:`, err)
    } finally {
      if (actionIdentity && requestIdentityRef.current === actionIdentity) setLoadingStatus(null)
    }
  }, [])

  // ─── Dust sweep handlers ────────────────────────────────────────────────────

  const handleDustSettingsSave = async (accountId: number, updates: { enabled?: boolean; threshold_usd?: number }) => {
    const actionIdentity = requestIdentityRef.current
    try {
      const result = await dustApi.updateSettings(accountId, updates)
      if (!actionIdentity || requestIdentityRef.current !== actionIdentity) return
      setDustSettings(prev => {
        const next = { ...prev, [accountId]: { ...prev[accountId], ...result } }
        if (cacheRef.current) {
          const nextCache: PortfolioCache = {
            ...cacheRef.current,
            dust: next,
          }
          cacheRef.current = nextCache
          saveCache(nextCache)
        }
        return next
      })
      setMessage({ type: 'success', text: 'Dust sweep settings saved' })
      setTimeout(() => {
        if (requestIdentityRef.current === actionIdentity) setMessage(null)
      }, 3000)
    } catch (err) {
      if (!actionIdentity || requestIdentityRef.current !== actionIdentity) return
      setMessage({ type: 'error', text: err instanceof Error ? err.message : 'Failed to save dust settings' })
    }
  }

  const handleSweepNow = async (accountId: number) => {
    const actionIdentity = requestIdentityRef.current
    setSweeping(accountId)
    setMessage(null)
    try {
      const result = await dustApi.sweep(accountId)
      if (!actionIdentity || requestIdentityRef.current !== actionIdentity) return
      if (result.swept > 0 && result.failed === 0) {
        const coins = result.details.map(d => `${d.coin} → ${d.target_currency}`).join(', ')
        setMessage({ type: 'success', text: `Swept ${result.swept} coin(s): ${coins}` })
      } else if (result.swept > 0 && result.failed > 0) {
        const ok = result.details.map(d => d.coin).join(', ')
        const fail = result.errors.map(e => `${e.coin}: ${e.error}`).join('; ')
        setMessage({ type: 'success', text: `Swept ${ok}. Failed: ${fail}` })
      } else if (result.failed > 0) {
        const fail = result.errors.map(e => `${e.coin}: ${e.error}`).join('; ')
        setMessage({ type: 'error', text: `Sweep failed — ${fail}` })
      } else {
        setMessage({ type: 'success', text: 'No dust positions to sweep' })
      }
      // Refresh dust settings to get updated positions and last_sweep_at
      const refreshed = await dustApi.getSettings(accountId)
      if (requestIdentityRef.current !== actionIdentity) return
      setDustSettings(prev => {
        const next = { ...prev, [accountId]: refreshed }
        if (cacheRef.current) {
          const nextCache: PortfolioCache = {
            ...cacheRef.current,
            dust: next,
          }
          cacheRef.current = nextCache
          saveCache(nextCache)
        }
        return next
      })
      setTimeout(() => {
        if (requestIdentityRef.current === actionIdentity) setMessage(null)
      }, 5000)
    } catch (err) {
      if (!actionIdentity || requestIdentityRef.current !== actionIdentity) return
      setMessage({ type: 'error', text: err instanceof Error ? err.message : 'Sweep failed' })
    } finally {
      if (actionIdentity && requestIdentityRef.current === actionIdentity) setSweeping(null)
    }
  }

  // ─── Blacklist liquidation handlers ─────────────────────────────────────────

  const handleBlacklistLiquidationSave = async (accountId: number, updates: { auto_liquidate_blacklisted: boolean }) => {
    const actionIdentity = requestIdentityRef.current
    // Optimistic local update so the toggle feels instant
    setBlacklistLiquidation(prev => ({
      ...prev,
      [accountId]: { ...prev[accountId], ...updates },
    }))
    try {
      const result = await blacklistLiquidationApi.updateSettings(accountId, updates)
      if (!actionIdentity || requestIdentityRef.current !== actionIdentity) return
      setBlacklistLiquidation(prev => ({
        ...prev,
        [accountId]: { ...prev[accountId], ...result },
      }))
      setMessage({ type: 'success', text: 'Blacklist liquidation settings saved' })
      setTimeout(() => {
        if (requestIdentityRef.current === actionIdentity) setMessage(null)
      }, 3000)
    } catch (err) {
      if (!actionIdentity || requestIdentityRef.current !== actionIdentity) return
      // Revert on failure — reload the server value
      try {
        const refreshed = await blacklistLiquidationApi.getSettings(accountId)
        if (requestIdentityRef.current !== actionIdentity) return
        setBlacklistLiquidation(prev => ({ ...prev, [accountId]: refreshed }))
      } catch { /* ignore reload error */ }
      if (requestIdentityRef.current !== actionIdentity) return
      setMessage({ type: 'error', text: err instanceof Error ? err.message : 'Failed to save blacklist liquidation settings' })
    }
  }

  const toggleDustOpen = (accountId: number) => {
    setDustOpen(prev => {
      const newVal = !prev[accountId]
      localStorage.setItem(`dust_open_${accountId}`, String(newVal))
      return { ...prev, [accountId]: newVal }
    })
  }

  // Auto-fetch status for accounts with rebalancing enabled on initial load
  useEffect(() => {
    for (const [accountIdStr, rb] of Object.entries(rebalanceSettings)) {
      if (rb.enabled) {
        const accountId = parseInt(accountIdStr)
        if (!statuses[accountId]) {
          fetchStatus(accountId)
        }
      }
    }
  }, [rebalanceSettings]) // eslint-disable-line react-hooks/exhaustive-deps

  return {
    canWrite,
    cexAccounts,
    autoBuySettings,
    rebalanceSettings,
    statuses,
    saving,
    loadingStatus,
    message,
    chartView,
    setChartView,
    reservesOpen,
    dustSettings,
    setDustSettings,
    sweeping,
    dustOpen,
    loading,
    hasAnyReserve,
    toggleReservesOpen,
    getMode,
    handleModeChange,
    updateAB,
    handleSaveAutoBuy,
    hasStablecoinBots,
    updateRB,
    handleSliderChange,
    handleSaveRebalance,
    fetchStatus,
    handleDustSettingsSave,
    handleSweepNow,
    toggleDustOpen,
    blacklistLiquidation,
    handleBlacklistLiquidationSave,
  }
}
