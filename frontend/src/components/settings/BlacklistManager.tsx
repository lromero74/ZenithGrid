/**
 * Blacklist Manager Component
 *
 * Manages coin categorization with 5 categories:
 * - APPROVED: Solid projects, allowed to trade
 * - BORDERLINE: Decent but with concerns
 * - QUESTIONABLE: Higher risk projects
 * - MEME: Community-driven speculative coins (DOGE, SHIB, etc.)
 * - BLACKLISTED: Rugpulls, scams, abandoned — do not trade
 *
 * Category toggles control which categories can open new positions.
 */

import { useState, useEffect, useMemo } from 'react'
import {
  RefreshCw,
  AlertCircle,
  Edit2,
  Check,
  X,
  Search,
  Sparkles,
  ChevronDown,
  Coins,
  RotateCcw,
} from 'lucide-react'
import { blacklistApi, BlacklistEntry, marketDataApi, CategorySettings, AIProviderSettings, CollapseRiskEntry } from '../../services/api'
import { CollapseRiskBadge } from './CollapseRiskBadge'
import { useAuth } from '../../contexts/AuthContext'
import { useAccount } from '../../contexts/AccountContext'
import CoinIcon from '../shared/CoinIcon'
import { useHasPermission } from '../../hooks/usePermission'

// Category display config
const CATEGORY_CONFIG: Record<string, { color: string; bgColor: string; borderColor: string; label: string; description: string }> = {
  APPROVED: { color: 'text-green-400', bgColor: 'bg-green-600/20', borderColor: 'border-green-600/50', label: 'Approved', description: 'Solid project, safe to trade' },
  BORDERLINE: { color: 'text-yellow-400', bgColor: 'bg-yellow-600/20', borderColor: 'border-yellow-600/50', label: 'Borderline', description: 'Decent but has concerns' },
  QUESTIONABLE: { color: 'text-orange-400', bgColor: 'bg-orange-600/20', borderColor: 'border-orange-600/50', label: 'Questionable', description: 'Higher risk project' },
  MEME: { color: 'text-purple-400', bgColor: 'bg-purple-600/20', borderColor: 'border-purple-600/50', label: 'Meme', description: 'Community-driven, speculative' },
  BLACKLISTED: { color: 'text-red-400', bgColor: 'bg-red-600/20', borderColor: 'border-red-600/50', label: 'Blacklisted', description: 'Rugpull / scam / dead' },
  DELIST_RISK: { color: 'text-amber-400', bgColor: 'bg-amber-600/20', borderColor: 'border-amber-600/50', label: 'Delist Risk', description: 'At risk of Coinbase delisting (thin liquidity/volume) — auto-managed' },
}

const CATEGORIES = ['APPROVED', 'BORDERLINE', 'QUESTIONABLE', 'MEME', 'BLACKLISTED', 'DELIST_RISK']

// Coin with market info
interface CoinInfo {
  symbol: string
  markets: string[]
  product_ids: string[]
}

export function BlacklistManager() {
  const canWritePrefs = useHasPermission('preferences:write')
  const { user } = useAuth()
  const { selectedAccount } = useAccount()
  // When viewing a shared account, show that account owner's overrides (read-only)
  const sharedAccountId = selectedAccount?.membership_role ? selectedAccount.id : undefined
  const isSharedView = !!sharedAccountId
  const [blacklistedCoins, setBlacklistedCoins] = useState<BlacklistEntry[]>([])
  const [collapseRisk, setCollapseRisk] = useState<Record<string, CollapseRiskEntry>>({})
  const [allCoins, setAllCoins] = useState<CoinInfo[]>([])
  const [isLoading, setIsLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [savingSymbol, setSavingSymbol] = useState<string | null>(null)

  // Category settings (fetched to keep state fresh; value unused — toggles are per-bot)
  const [, setCategorySettings] = useState<CategorySettings | null>(null)

  // AI Review
  const [runningAIReview, setRunningAIReview] = useState(false)
  const [aiProviderSettings, setAIProviderSettings] = useState<AIProviderSettings | null>(null)
  const [savingAIProvider, setSavingAIProvider] = useState(false)

  // Filter
  const [searchFilter, setSearchFilter] = useState('')
  const [categoryFilter, setCategoryFilter] = useState<string | null>(null)

  // Edit reason
  const [editingSymbol, setEditingSymbol] = useState<string | null>(null)
  const [editReason, setEditReason] = useState('')

  // Category dropdown
  const [openDropdown, setOpenDropdown] = useState<string | null>(null)

  // Fetch data in two phases: essential first (fast), supplementary second (slow)
  const fetchData = async () => {
    setIsLoading(true)
    setError(null)

    try {
      // Phase 1: Essential data — blacklist + categories (fast DB queries)
      const [blacklist, categories] = await Promise.all([
        blacklistApi.getAll(sharedAccountId),
        blacklistApi.getCategories(),
      ])
      setBlacklistedCoins(blacklist)
      setCategorySettings(categories)
      setIsLoading(false)
      // Advisory badge data; a failure just hides the badges.
      blacklistApi.getCollapseRisk().then((r) => setCollapseRisk(r.coins)).catch(() => setCollapseRisk({}))

      // Phase 2: Supplementary — coins list (external API) + AI provider
      // These load in background without blocking the UI
      const [coinsData, aiProvider] = await Promise.all([
        marketDataApi.getCoins(),
        blacklistApi.getAIProvider(),
      ])
      setAllCoins(coinsData.coins)
      setAIProviderSettings(aiProvider)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load data')
      setIsLoading(false)
    }
  }

  useEffect(() => {
    fetchData()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sharedAccountId])

  // Close dropdown when clicking outside
  useEffect(() => {
    const handleClickOutside = () => setOpenDropdown(null)
    if (openDropdown) {
      document.addEventListener('click', handleClickOutside)
      return () => document.removeEventListener('click', handleClickOutside)
    }
  }, [openDropdown])

  // Helper to get category from reason
  const getCategoryFromReason = (reason: string | null): string => {
    if (!reason) return 'BLACKLISTED'
    if (reason.startsWith('[DELIST_RISK]')) return 'DELIST_RISK'
    if (reason.startsWith('[APPROVED]')) return 'APPROVED'
    if (reason.startsWith('[BORDERLINE]')) return 'BORDERLINE'
    if (reason.startsWith('[QUESTIONABLE]')) return 'QUESTIONABLE'
    if (reason.startsWith('[MEME]')) return 'MEME'
    return 'BLACKLISTED'
  }

  // Helper to get reason text without category prefix
  const getReasonText = (reason: string | null): string => {
    if (!reason) return ''
    return reason.replace(/^\[(APPROVED|BORDERLINE|QUESTIONABLE|MEME|BLACKLISTED|DELIST_RISK)\]\s*/, '')
  }

  // Build coin list with categories
  const coinList = useMemo(() => {
    const blacklistMap = new Map(blacklistedCoins.map(c => [c.symbol, c]))

    return allCoins.map(coin => {
      const entry = blacklistMap.get(coin.symbol)
      const globalCategory = entry ? getCategoryFromReason(entry.reason) : 'APPROVED'
      const overrideCategory = entry?.user_override_category || null
      const effectiveCategory = overrideCategory || globalCategory
      const reasonText = entry ? getReasonText(entry.reason) : ''

      return {
        symbol: coin.symbol,
        markets: coin.markets,
        category: effectiveCategory,
        globalCategory,
        overrideCategory,
        reasonText,
        id: entry?.id,
        created_at: entry?.created_at,
      }
    })
  }, [allCoins, blacklistedCoins])

  // Filtered coin list
  const filteredCoins = useMemo(() => {
    return coinList.filter(coin => {
      // Category filter
      if (categoryFilter && coin.category !== categoryFilter) return false

      // Search filter
      if (searchFilter) {
        const search = searchFilter.toLowerCase()
        return coin.symbol.toLowerCase().includes(search) ||
               coin.reasonText.toLowerCase().includes(search)
      }

      return true
    })
  }, [coinList, categoryFilter, searchFilter])

  // Count coins by category
  const categoryCounts = useMemo(() => {
    const counts: Record<string, number> = {
      APPROVED: 0,
      BORDERLINE: 0,
      QUESTIONABLE: 0,
      MEME: 0,
      BLACKLISTED: 0,
      DELIST_RISK: 0,
    }
    for (const coin of coinList) {
      counts[coin.category] = (counts[coin.category] || 0) + 1
    }
    return counts
  }, [coinList])

  // Change coin category
  const changeCoinCategory = async (symbol: string, newCategory: string, currentReasonText: string) => {
    setSavingSymbol(symbol)
    setError(null)
    setOpenDropdown(null)

    try {
      // Build new reason with category prefix
      const newReason = newCategory === 'BLACKLISTED' && !currentReasonText
        ? null
        : `[${newCategory}] ${currentReasonText}`.trim()

      // Check if coin exists in blacklist
      const existingEntry = blacklistedCoins.find(c => c.symbol === symbol)

      if (existingEntry) {
        // Update existing entry
        await blacklistApi.updateReason(symbol, newReason)
      } else {
        // Add new entry
        await blacklistApi.add(symbol, newReason || undefined)
      }

      await fetchData()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update category')
    } finally {
      setSavingSymbol(null)
    }
  }

  // Set user override
  const setOverride = async (symbol: string, category: string) => {
    setSavingSymbol(symbol)
    setError(null)
    setOpenDropdown(null)

    try {
      await blacklistApi.setOverride(symbol, category)
      await fetchData()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to set override')
    } finally {
      setSavingSymbol(null)
    }
  }

  // Remove user override
  const removeOverride = async (symbol: string) => {
    setSavingSymbol(symbol)
    setError(null)

    try {
      await blacklistApi.removeOverride(symbol)
      await fetchData()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to remove override')
    } finally {
      setSavingSymbol(null)
    }
  }

  // Edit reason
  const startEditReason = (symbol: string, currentReason: string) => {
    setEditingSymbol(symbol)
    setEditReason(currentReason)
  }

  const saveEditReason = async (symbol: string, category: string) => {
    setSavingSymbol(symbol)
    setError(null)

    try {
      const newReason = `[${category}] ${editReason}`.trim()

      const existingEntry = blacklistedCoins.find(c => c.symbol === symbol)
      if (existingEntry) {
        await blacklistApi.updateReason(symbol, newReason)
      } else {
        await blacklistApi.add(symbol, newReason)
      }

      setEditingSymbol(null)
      await fetchData()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update reason')
    } finally {
      setSavingSymbol(null)
    }
  }

  // Update AI provider
  const updateAIProvider = async (provider: string) => {
    if (savingAIProvider) return

    setSavingAIProvider(true)
    setError(null)

    try {
      const updated = await blacklistApi.updateAIProvider(provider)
      setAIProviderSettings(updated)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update AI provider')
    } finally {
      setSavingAIProvider(false)
    }
  }

  // Trigger AI review
  const triggerAIReview = async () => {
    if (runningAIReview) return

    setRunningAIReview(true)
    setError(null)

    try {
      await blacklistApi.triggerAIReview()
      await fetchData()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to run AI review')
    } finally {
      setRunningAIReview(false)
    }
  }

  if (isLoading) {
    return (
      <div className="bg-slate-800 rounded-lg p-6 border border-slate-700">
        <div className="flex items-center justify-center">
          <RefreshCw className="w-5 h-5 text-slate-400 animate-spin" />
          <span className="ml-2 text-slate-400">Loading coin categories...</span>
        </div>
      </div>
    )
  }

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div>
          <h3 className="text-xl font-bold text-white flex items-center gap-2">
            <Coins className="w-5 h-5 text-blue-400" />
            Coin Categories
          </h3>
          <p className="text-sm text-slate-400 mt-1">
            Categorize coins and control which categories can trade
          </p>
          {isSharedView && (
            <p className="text-xs text-violet-400 mt-1">
              Viewing {selectedAccount?.name}'s personal overrides — read-only
            </p>
          )}
        </div>
        <button
          onClick={fetchData}
          className="p-2 hover:bg-slate-700 rounded-lg transition-colors"
          title="Refresh"
        >
          <RefreshCw className="w-4 h-4 text-slate-400" />
        </button>
      </div>

      {/* AI Coin Review */}
      <div className="bg-slate-800 rounded-lg p-4 border border-slate-700">
        <div className="flex items-center justify-between">
          <div>
            <h4 className="font-medium text-white text-sm">Coin Categorization</h4>
            <p className="text-xs text-slate-400">AI-reviewed coin safety categories. Category filters are set per-bot when creating/editing bots.</p>
            {aiProviderSettings && (
              <p className="text-xs text-slate-500 mt-1">
                {aiProviderSettings.last_run_at ? (
                  <>Last run: {new Date(aiProviderSettings.last_run_at).toLocaleString()}
                  {aiProviderSettings.last_run_provider
                    ? ` · ${aiProviderSettings.last_run_provider.charAt(0).toUpperCase() + aiProviderSettings.last_run_provider.slice(1)}`
                    : ''}</>
                ) : (
                  'Never run'
                )}
              </p>
            )}
          </div>
          {user?.is_superuser && (
            <div className="flex items-center gap-2">
              {/* AI Provider Selector */}
              {aiProviderSettings && (
                <select
                  value={aiProviderSettings.provider}
                  onChange={(e) => updateAIProvider(e.target.value)}
                  disabled={savingAIProvider || runningAIReview}
                  className="px-2 py-1.5 text-sm bg-slate-700 border border-slate-600 rounded-lg text-white focus:outline-none focus:border-purple-500 disabled:opacity-50"
                  title="Select AI provider for coin review"
                >
                  {aiProviderSettings.available_providers.map((provider) => (
                    <option key={provider} value={provider}>
                      {provider.charAt(0).toUpperCase() + provider.slice(1)}
                    </option>
                  ))}
                </select>
              )}
              <button
                onClick={triggerAIReview}
                disabled={runningAIReview}
                className="flex items-center gap-2 px-3 py-1.5 text-sm bg-purple-600 hover:bg-purple-700 disabled:bg-slate-700 disabled:text-slate-500 rounded-lg transition-colors"
                title="Run AI to re-categorize all coins"
              >
                <Sparkles className={`w-4 h-4 ${runningAIReview ? 'animate-pulse' : ''}`} />
                {runningAIReview ? 'Reviewing...' : 'AI Review'}
              </button>
            </div>
          )}
        </div>
      </div>

      {/* Error Message */}
      {error && (
        <div className="flex items-start space-x-2 p-3 bg-red-900/20 border border-red-700 rounded-lg">
          <AlertCircle className="w-5 h-5 text-red-400 flex-shrink-0 mt-0.5" />
          <p className="text-sm text-red-300">{error}</p>
        </div>
      )}

      {/* Coin List */}
      <div className="bg-slate-800 rounded-lg border border-slate-700 overflow-hidden">
        {/* Filters */}
        <div className="p-3 border-b border-slate-700 space-y-3">
          {/* Search */}
          <div className="relative">
            <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-slate-400" />
            <input
              type="text"
              placeholder="Search coins..."
              value={searchFilter}
              onChange={(e) => setSearchFilter(e.target.value)}
              className="w-full pl-9 pr-3 py-2 text-sm bg-slate-700 border border-slate-600 rounded-lg focus:outline-none focus:border-blue-500"
            />
          </div>

          {/* Category Filter Tabs */}
          <div className="flex flex-wrap gap-2">
            <button
              onClick={() => setCategoryFilter(null)}
              className={`px-3 py-1 text-xs rounded-full transition-colors ${
                categoryFilter === null
                  ? 'bg-blue-600 text-white'
                  : 'bg-slate-700 text-slate-300 hover:bg-slate-600'
              }`}
            >
              All ({coinList.length})
            </button>
            {CATEGORIES.map((cat) => {
              const config = CATEGORY_CONFIG[cat]
              const count = categoryCounts[cat] || 0
              return (
                <button
                  key={cat}
                  onClick={() => setCategoryFilter(categoryFilter === cat ? null : cat)}
                  className={`px-3 py-1 text-xs rounded-full transition-colors ${
                    categoryFilter === cat
                      ? `${config.bgColor} ${config.color} border ${config.borderColor}`
                      : 'bg-slate-700 text-slate-300 hover:bg-slate-600'
                  }`}
                >
                  {config.label} ({count})
                </button>
              )
            })}
          </div>
        </div>

        {/* Table Header */}
        <div className="grid grid-cols-[140px_80px_130px_110px_1fr] gap-4 px-4 py-2 bg-slate-900 border-b border-slate-700 text-xs font-medium text-slate-400 uppercase">
          <span>Symbol</span>
          <span>Markets</span>
          <span>Global</span>
          <span>{isSharedView ? 'Their Override' : 'My Override'}</span>
          <span>Reason</span>
        </div>

        {/* Coin Rows */}
        <div className="max-h-96 overflow-y-auto">
          {filteredCoins.length === 0 ? (
            <div className="p-8 text-center text-slate-400">
              {searchFilter || categoryFilter ? 'No coins match your filters' : 'No tracked coins'}
            </div>
          ) : (
            filteredCoins.map((coin) => {
              const globalConfig = CATEGORY_CONFIG[coin.globalCategory] || CATEGORY_CONFIG['BLACKLISTED']
              const effectiveConfig = CATEGORY_CONFIG[coin.category] || CATEGORY_CONFIG['BLACKLISTED']
              const isSaving = savingSymbol === coin.symbol
              const isEditing = editingSymbol === coin.symbol
              const hasOverride = !!coin.overrideCategory

              return (
                <div
                  key={coin.symbol}
                  className={`grid grid-cols-[140px_80px_130px_110px_1fr] gap-4 px-4 py-3 border-b border-slate-700/50 hover:bg-slate-700/30 items-center ${
                    isSaving ? 'opacity-50' : ''
                  }`}
                >
                  {/* Symbol with Icon + asterisk for overridden */}
                  <div className="flex items-center gap-2">
                    <CoinIcon symbol={coin.symbol} size="sm" />
                    <span className={`font-mono font-medium ${effectiveConfig.color}`}>
                      {coin.symbol}
                      {hasOverride && <span className="text-cyan-400 ml-0.5" title="You have a personal override for this coin">*</span>}
                    </span>
                  </div>

                  {/* Markets */}
                  <div className="flex flex-wrap gap-1">
                    {coin.markets.map((market) => (
                      <span
                        key={market}
                        className={`text-[10px] px-1.5 py-0.5 rounded ${
                          market === 'BTC' ? 'bg-orange-600/20 text-orange-400' :
                          market === 'USD' ? 'bg-green-600/20 text-green-400' :
                          'bg-blue-600/20 text-blue-400'
                        }`}
                      >
                        {market}
                      </span>
                    ))}
                  </div>

                  {/* Global Category Dropdown (admin only, hidden for shared view) */}
                  <div className="relative">
                    <button
                      onClick={(e) => {
                        e.stopPropagation()
                        if (!isSharedView) setOpenDropdown(openDropdown === coin.symbol ? null : coin.symbol)
                      }}
                      disabled={isSaving || isSharedView}
                      className={`w-full flex items-center justify-between px-2 py-1.5 rounded text-xs font-medium ${globalConfig.bgColor} ${globalConfig.color} border ${globalConfig.borderColor} ${isSharedView ? 'opacity-70 cursor-default' : 'hover:opacity-80'} transition-opacity`}
                    >
                      <span>{globalConfig.label}</span>
                      <ChevronDown className={`w-3 h-3 transition-transform ${openDropdown === coin.symbol ? 'rotate-180' : ''}`} />
                    </button>

                    {/* Dropdown Menu */}
                    {openDropdown === coin.symbol && (
                      <div className="absolute z-20 top-full left-0 mt-1 w-48 bg-slate-800 border border-slate-600 rounded-lg shadow-xl overflow-hidden">
                        <div className="px-3 py-1.5 text-[10px] font-medium text-slate-500 uppercase border-b border-slate-700">Global (Admin)</div>
                        {CATEGORIES.map((cat) => {
                          const catConfig = CATEGORY_CONFIG[cat]
                          const isSelected = cat === coin.globalCategory
                          return (
                            <button
                              key={cat}
                              onClick={(e) => {
                                e.stopPropagation()
                                if (!isSelected) {
                                  changeCoinCategory(coin.symbol, cat, coin.reasonText)
                                }
                              }}
                              className={`w-full flex items-center gap-2 px-3 py-2 text-left text-sm hover:bg-slate-700 transition-colors ${
                                isSelected ? catConfig.bgColor : ''
                              }`}
                            >
                              <div className={`w-2 h-2 rounded-full ${catConfig.bgColor} ${catConfig.borderColor} border`} />
                              <span className={isSelected ? catConfig.color : 'text-slate-300'}>
                                {catConfig.label}
                              </span>
                              {isSelected && <Check className={`w-3 h-3 ml-auto ${catConfig.color}`} />}
                            </button>
                          )
                        })}
                        <div className="px-3 py-1.5 text-[10px] font-medium text-slate-500 uppercase border-y border-slate-700">My Override</div>
                        {CATEGORIES.map((cat) => {
                          const catConfig = CATEGORY_CONFIG[cat]
                          const isSelected = coin.overrideCategory === cat
                          return (
                            <button
                              key={`override-${cat}`}
                              onClick={(e) => {
                                e.stopPropagation()
                                setOverride(coin.symbol, cat)
                              }}
                              disabled={!canWritePrefs}
                              className={`w-full flex items-center gap-2 px-3 py-2 text-left text-sm hover:bg-slate-700 transition-colors ${
                                isSelected ? catConfig.bgColor : ''
                              }`}
                            >
                              <div className={`w-2 h-2 rounded-full ${catConfig.bgColor} ${catConfig.borderColor} border`} />
                              <span className={isSelected ? catConfig.color : 'text-slate-300'}>
                                {catConfig.label}
                              </span>
                              {isSelected && <Check className={`w-3 h-3 ml-auto ${catConfig.color}`} />}
                            </button>
                          )
                        })}
                        {hasOverride && (
                          <button
                            onClick={(e) => {
                              e.stopPropagation()
                              removeOverride(coin.symbol)
                            }}
                            disabled={!canWritePrefs}
                            className="w-full flex items-center gap-2 px-3 py-2 text-left text-sm hover:bg-red-900/30 text-slate-400 border-t border-slate-700"
                          >
                            <RotateCcw className="w-3 h-3" />
                            <span>Remove Override</span>
                          </button>
                        )}
                      </div>
                    )}
                  </div>

                  {/* Override Badge */}
                  <div>
                    {hasOverride ? (
                      <div className="flex items-center gap-1">
                        <span className={`px-2 py-1 rounded text-xs font-medium ${effectiveConfig.bgColor} ${effectiveConfig.color} border ${effectiveConfig.borderColor}`}>
                          {effectiveConfig.label}*
                        </span>
                        {!isSharedView && (
                          <button
                            onClick={() => removeOverride(coin.symbol)}
                            className="p-0.5 text-slate-500 hover:text-red-400 transition-colors"
                            title="Remove override"
                            disabled={isSaving || !canWritePrefs}
                          >
                            <X className="w-3 h-3" />
                          </button>
                        )}
                      </div>
                    ) : (
                      <span className="text-xs text-slate-600 italic">None</span>
                    )}
                  </div>

                  {/* Reason */}
                  <div className="flex items-center gap-2 min-w-0">
                    {isEditing ? (
                      <div className="flex-1 flex items-center gap-2">
                        <input
                          type="text"
                          value={editReason}
                          onChange={(e) => setEditReason(e.target.value)}
                          placeholder="Enter reason..."
                          className="flex-1 px-2 py-1 text-sm bg-slate-700 border border-slate-600 rounded focus:outline-none focus:border-blue-500"
                          autoFocus
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') saveEditReason(coin.symbol, coin.globalCategory)
                            if (e.key === 'Escape') setEditingSymbol(null)
                          }}
                        />
                        <button
                          onClick={() => saveEditReason(coin.symbol, coin.globalCategory)}
                          className="p-1 text-green-400 hover:text-green-300"
                        >
                          <Check className="w-4 h-4" />
                        </button>
                        <button
                          onClick={() => setEditingSymbol(null)}
                          className="p-1 text-slate-400 hover:text-slate-300"
                        >
                          <X className="w-4 h-4" />
                        </button>
                      </div>
                    ) : (
                      <>
                        <CollapseRiskBadge risk={collapseRisk[coin.symbol]} />
                        <span className="text-sm text-slate-400 truncate flex-1" title={coin.reasonText}>
                          {coin.reasonText || <span className="text-slate-600 italic">No reason</span>}
                        </span>
                        {!isSharedView && (
                          <button
                            onClick={() => startEditReason(coin.symbol, coin.reasonText)}
                            className="p-1 text-slate-500 hover:text-slate-300 flex-shrink-0"
                            title="Edit reason"
                          >
                            <Edit2 className="w-3.5 h-3.5" />
                          </button>
                        )}
                      </>
                    )}
                  </div>
                </div>
              )
            })
          )}
        </div>

        {/* Footer */}
        <div className="px-4 py-2 bg-slate-900 border-t border-slate-700 text-xs text-slate-500">
          Showing {filteredCoins.length} of {coinList.length} coins
        </div>
      </div>
    </div>
  )
}

export default BlacklistManager
