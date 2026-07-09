/**
 * Accounts Management Component
 *
 * Displays list of all accounts with management actions.
 * Used in Settings page for full account CRUD.
 */

import { useState, useEffect } from 'react'
import {
  Building2,
  Wallet,
  Trash2,
  Star,
  StarOff,
  MoreVertical,
  AlertCircle,
  RefreshCw,
  ArrowRightLeft,
  ChevronDown,
  ChevronRight,
  Link2,
  CheckCircle,
  Shield,
  Percent,
  ExternalLink,
  RotateCcw,
} from 'lucide-react'
import { useAccount, Account, getChainName } from '../../contexts/AccountContext'
import { accountApi, api, type FeeSummary } from '../../services/api'
import { useConfirm } from '../../contexts/ConfirmContext'
import { useNotifications } from '../../contexts/NotificationContext'
import { useAuth } from '../../contexts/AuthContext'
import { usePermission } from '../../hooks/usePermission'
import { PropGuardStatus } from '../shared/PropGuardStatus'
import { AccountSharingPanel } from '../sharing/AccountSharingPanel'
import { ResetTradeHistoryModal } from './ResetTradeHistoryModal'

interface AccountsManagementProps {
  onAddAccount: () => void
}

export function AccountsManagement({ onAddAccount }: AccountsManagementProps) {
  const {
    accounts,
    isLoading,
    error,
    deleteAccount,
    setDefaultAccount,
    refreshAccounts,
  } = useAccount()
  const canWriteAccounts = usePermission('accounts', 'write')
  const { user } = useAuth()
  const isLiveRestricted = (() => {
    if (!user || user.is_superuser) return false
    const groups = new Set((user.groups || []).map(g => g.name))
    return !groups.has('System Owners') && !groups.has('Administrators') && !groups.has('Traders')
  })()

  const confirm = useConfirm()
  const { addToast } = useNotifications()
  const [openMenuId, setOpenMenuId] = useState<number | null>(null)
  const [expandedIds, setExpandedIds] = useState<Set<number>>(new Set())
  const [deletingId, setDeletingId] = useState<number | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)
  const [sellingToBTC, setSellingToBTC] = useState(false)
  const [sellingToUSD, setSellingToUSD] = useState(false)
  const [resetModalAccount, setResetModalAccount] = useState<Account | null>(null)

  const toggleExpanded = (id: number) => {
    setExpandedIds(prev => {
      const next = new Set(prev)
      if (next.has(id)) {
        next.delete(id)
      } else {
        next.add(id)
      }
      return next
    })
  }

  const handleDelete = async (account: Account) => {
    if (!await confirm({ title: 'Delete Account', message: `Are you sure you want to delete "${account.name}"? This action cannot be undone.`, variant: 'danger', confirmLabel: 'Delete' })) {
      return
    }

    setDeletingId(account.id)
    setActionError(null)

    try {
      await deleteAccount(account.id)
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Failed to delete account')
    } finally {
      setDeletingId(null)
      setOpenMenuId(null)
    }
  }

  const handleSetDefault = async (account: Account) => {
    setActionError(null)
    try {
      await setDefaultAccount(account.id)
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Failed to set default')
    }
    setOpenMenuId(null)
  }

  const [conversionProgress, setConversionProgress] = useState<{
    taskId: string | null;
    targetCurrency: 'BTC' | 'USD' | null;
    status: string;
    progress: number;
    message: string;
    total: number;
    current: number;
    sold: number;
    failed: number;
  }>({
    taskId: null,
    targetCurrency: null,
    status: 'idle',
    progress: 0,
    message: '',
    total: 0,
    current: 0,
    sold: 0,
    failed: 0,
  })

  // Poll for conversion progress
  useEffect(() => {
    if (!conversionProgress.taskId || conversionProgress.status === 'completed' || conversionProgress.status === 'failed') {
      return
    }

    const pollInterval = setInterval(async () => {
      try {
        const status = await accountApi.getConversionStatus(conversionProgress.taskId!)

        setConversionProgress({
          taskId: conversionProgress.taskId,
          targetCurrency: conversionProgress.targetCurrency,
          status: status.status,
          progress: status.progress_pct,
          message: status.message,
          total: status.total,
          current: status.current,
          sold: status.sold_count,
          failed: status.failed_count,
        })

        // If completed or failed, stop polling
        if (status.status === 'completed' || status.status === 'failed') {
          clearInterval(pollInterval)

          // Show completion message
          if (status.status === 'completed') {
            const successRate = status.total > 0 ? Math.round((status.sold_count / status.total) * 100) : 0
            let message = ''
            if (status.failed_count > 0) {
              message =
                `Portfolio Conversion Complete (with some errors):\n\n` +
                `✅ Successfully sold: ${status.sold_count}/${status.total} currencies (${successRate}%)\n` +
                `❌ Failed: ${status.failed_count} currencies\n\n` +
                (status.errors.length > 0 ? `Errors:\n${status.errors.slice(0, 5).join('\n')}` +
                (status.errors.length > 5 ? `\n... and ${status.errors.length - 5} more` : '') : '')
            } else {
              message =
                `✅ Portfolio Conversion Complete!\n\n` +
                `Successfully sold all ${status.sold_count} currencies to ${conversionProgress.targetCurrency}`
            }
            addToast({ type: status.failed_count > 0 ? 'error' : 'success', title: 'Conversion Complete', message })
            await refreshAccounts()
          } else {
            addToast({ type: 'error', title: 'Conversion Failed', message: status.message })
          }

          // Reset state
          setConversionProgress({
            taskId: null,
            targetCurrency: null,
            status: 'idle',
            progress: 0,
            message: '',
            total: 0,
            current: 0,
            sold: 0,
            failed: 0,
          })

          if (conversionProgress.targetCurrency === 'BTC') {
            setSellingToBTC(false)
          } else {
            setSellingToUSD(false)
          }
        }
      } catch (err) {
        console.error('Failed to fetch conversion status:', err)
      }
    }, 500) // Poll every 500ms for smooth progress updates

    return () => clearInterval(pollInterval)
  }, [conversionProgress.taskId, conversionProgress.status, conversionProgress.targetCurrency, refreshAccounts, addToast])

  const handleSellPortfolioToBase = async (account: Account, targetCurrency: 'BTC' | 'USD') => {
    const currencySetter = targetCurrency === 'BTC' ? setSellingToBTC : setSellingToUSD

    if (!await confirm({
      title: `Convert to ${targetCurrency}`,
      message: `This will sell ALL holdings on ${account.name} (ETH, ADA, etc.) to ${targetCurrency}.\n\nAll balances will be converted at MARKET price.\nThis action CANNOT be undone.`,
      variant: 'danger',
      confirmLabel: `Convert to ${targetCurrency}`,
    })) {
      return
    }

    currencySetter(true)
    setActionError(null)

    try {
      // Start the conversion (returns task_id immediately)
      const result = await accountApi.sellPortfolioToBase(targetCurrency, true, account.id)

      // Set up progress tracking
      setConversionProgress({
        taskId: result.task_id,
        targetCurrency,
        status: 'running',
        progress: 0,
        message: 'Starting conversion...',
        total: 0,
        current: 0,
        sold: 0,
        failed: 0,
      })

    } catch (err) {
      const errorMsg = err instanceof Error ? err.message : 'Unknown error'
      setActionError(`Failed to start portfolio conversion: ${errorMsg}`)
      addToast({ type: 'error', title: 'Conversion Error', message: errorMsg })
      currencySetter(false)
    }
  }

  const handleResetTradeHistory = (account: Account) => {
    setResetModalAccount(account)
    setOpenMenuId(null)
  }

  const handleResetTradeHistorySuccess = () => {
    addToast({ type: 'success', title: 'Trade History Reset', message: 'All trade history has been permanently deleted.' })
    refreshAccounts()
  }

  const cexAccounts = accounts.filter((a) => a.type === 'cex')
  const dexAccounts = accounts.filter((a) => a.type === 'dex')

  if (isLoading) {
    return (
      <div className="bg-slate-800 rounded-lg p-6 border border-slate-700">
        <div className="flex items-center justify-center">
          <RefreshCw className="w-5 h-5 text-slate-400 animate-spin" />
          <span className="ml-2 text-slate-400">Loading accounts...</span>
        </div>
      </div>
    )
  }

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div>
          <h3 className="text-xl font-bold text-white flex items-center gap-2">
            <Wallet className="w-5 h-5 text-blue-400" />
            Manage Accounts
          </h3>
          <p className="text-sm text-slate-400 mt-1">
            Configure CEX and DEX accounts for trading
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            onClick={refreshAccounts}
            className="p-2 hover:bg-slate-700 rounded-lg transition-colors"
            title="Refresh accounts"
          >
            <RefreshCw className="w-4 h-4 text-slate-400" />
          </button>
          {!isLiveRestricted && (
            <button
              onClick={onAddAccount}
              disabled={!canWriteAccounts}
              className={`px-4 py-2 bg-blue-600 hover:bg-blue-700 rounded-lg font-medium transition-colors ${!canWriteAccounts ? 'opacity-50 cursor-not-allowed' : ''}`}
              title={!canWriteAccounts ? 'Only admins can manage accounts' : undefined}
            >
              Add Account
            </button>
          )}
        </div>
      </div>

      {/* Error Message */}
      {(error || actionError) && (
        <div className="flex items-start space-x-2 p-3 bg-red-900/20 border border-red-700 rounded-lg">
          <AlertCircle className="w-5 h-5 text-red-400 flex-shrink-0 mt-0.5" />
          <p className="text-sm text-red-300">{error || actionError}</p>
        </div>
      )}

      {/* Live Account Restriction Notice */}
      {isLiveRestricted && (
        <div className="bg-amber-900/20 border border-amber-700/50 rounded-lg p-5">
          <div className="flex items-start gap-3">
            <Shield className="w-6 h-6 text-amber-400 flex-shrink-0 mt-0.5" />
            <div>
              <h4 className="text-amber-300 font-semibold mb-2">Live Trading Not Available</h4>
              <p className="text-slate-300 text-sm leading-relaxed mb-3">
                We're not accepting new live exchange connections at this time. Your account
                is set up for <span className="text-white font-medium">paper trading</span> so
                you can explore all features with simulated funds.
              </p>
              <p className="text-slate-400 text-sm leading-relaxed">
                Want to trade live? Deploy your own instance from the{' '}
                <a
                  href="https://github.com/lromero74/ZenithGrid"
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-blue-400 hover:text-blue-300 underline"
                >ZenithGrid repository</a>, or try commercial platforms like{' '}
                <a href="https://3commas.io" target="_blank" rel="noopener noreferrer" className="text-blue-400 hover:text-blue-300 underline">3Commas</a>{' '}
                or{' '}
                <a href="https://www.cryptohopper.com" target="_blank" rel="noopener noreferrer" className="text-blue-400 hover:text-blue-300 underline">Cryptohopper</a>.
              </p>
            </div>
          </div>
        </div>
      )}

      {/* No Accounts */}
      {accounts.length === 0 && !isLiveRestricted && (
        <div className="bg-slate-800 rounded-lg p-12 border border-slate-700 text-center">
          <Wallet className="w-16 h-16 text-slate-600 mx-auto mb-4" />
          <h4 className="text-xl font-semibold text-white mb-2">No Accounts Configured</h4>
          <p className="text-slate-400 mb-6">
            Add your first trading account to get started
          </p>
          <button
            onClick={onAddAccount}
            className="px-6 py-3 bg-blue-600 hover:bg-blue-700 rounded-lg font-medium transition-colors"
          >
            Add Your First Account
          </button>
        </div>
      )}

      {/* CEX Accounts */}
      {cexAccounts.length > 0 && (
        <div className="bg-slate-800 rounded-lg border border-slate-700">
          <div className="px-4 py-3 bg-slate-900 border-b border-slate-700">
            <h4 className="font-medium text-white flex items-center gap-2">
              <Building2 className="w-4 h-4 text-blue-400" />
              Centralized Exchanges ({cexAccounts.length})
            </h4>
          </div>
          <div className="divide-y divide-slate-700">
            {cexAccounts.map((account) => (
              <AccountRow
                key={account.id}
                account={account}
                isDeleting={deletingId === account.id}
                isMenuOpen={openMenuId === account.id}
                isExpanded={expandedIds.has(account.id)}
                onToggleExpand={() => toggleExpanded(account.id)}
                onMenuToggle={() => setOpenMenuId(openMenuId === account.id ? null : account.id)}
                onDelete={() => handleDelete(account)}
                onSetDefault={() => handleSetDefault(account)}
                onConvertToBTC={() => handleSellPortfolioToBase(account, 'BTC')}
                onConvertToUSD={() => handleSellPortfolioToBase(account, 'USD')}
                onResetTradeHistory={() => handleResetTradeHistory(account)}
                isConverting={sellingToBTC || sellingToUSD}
                onRefreshAccounts={refreshAccounts}
                readOnly={!canWriteAccounts}
                currentUserId={user?.id}
              />
            ))}
          </div>
        </div>
      )}

      {/* DEX Accounts */}
      {dexAccounts.length > 0 && (
        <div className="bg-slate-800 rounded-lg border border-slate-700">
          <div className="px-4 py-3 bg-slate-900 border-b border-slate-700">
            <h4 className="font-medium text-white flex items-center gap-2">
              <Wallet className="w-4 h-4 text-orange-400" />
              DEX Wallets ({dexAccounts.length})
            </h4>
          </div>
          <div className="divide-y divide-slate-700">
            {dexAccounts.map((account) => (
              <AccountRow
                key={account.id}
                account={account}
                isDeleting={deletingId === account.id}
                isMenuOpen={openMenuId === account.id}
                onMenuToggle={() => setOpenMenuId(openMenuId === account.id ? null : account.id)}
                onDelete={() => handleDelete(account)}
                onSetDefault={() => handleSetDefault(account)}
                readOnly={!canWriteAccounts}
              />
            ))}
          </div>
        </div>
      )}

      {/* Reset Trade History Modal */}
      {resetModalAccount && (
        <ResetTradeHistoryModal
          isOpen={true}
          onClose={() => setResetModalAccount(null)}
          accountId={resetModalAccount.id}
          accountName={resetModalAccount.name}
          onSuccess={handleResetTradeHistorySuccess}
        />
      )}
    </div>
  )
}

interface AccountRowProps {
  account: Account
  isDeleting: boolean
  isMenuOpen: boolean
  isExpanded?: boolean
  onToggleExpand?: () => void
  onMenuToggle: () => void
  onDelete: () => void
  onSetDefault: () => void
  onConvertToBTC?: () => void
  onConvertToUSD?: () => void
  onResetTradeHistory?: () => void
  isConverting?: boolean
  onRefreshAccounts?: () => Promise<void>
  readOnly?: boolean
  currentUserId?: number
}

function AccountRow({
  account,
  isDeleting,
  isMenuOpen,
  isExpanded,
  onToggleExpand,
  onMenuToggle,
  onDelete,
  onSetDefault,
  onConvertToBTC,
  onConvertToUSD,
  onResetTradeHistory,
  isConverting,
  onRefreshAccounts,
  readOnly,
  currentUserId,
}: AccountRowProps) {
  const [linking, setLinking] = useState(false)
  const [perpsError, setPerpsError] = useState<string | null>(null)
  const [feeSummary, setFeeSummary] = useState<FeeSummary | null>(null)
  const [feeLoading, setFeeLoading] = useState(false)

  const isCex = account.type === 'cex'
  const hasPerps = Boolean(account.perps_portfolio_uuid)
  const isLiveCoinbase = isCex && (!account.exchange || account.exchange === 'coinbase') && !account.is_paper_trading

  // Lazily fetch the exchange fee tier when the row is expanded (backend caches
  // it for an hour, so this is at most one Coinbase call per account per hour).
  useEffect(() => {
    if (!isExpanded || !isLiveCoinbase || feeSummary) return
    let cancelled = false
    setFeeLoading(true)
    accountApi.getFeeSummary(account.id)
      .then((s) => { if (!cancelled) setFeeSummary(s) })
      .catch(() => { if (!cancelled) setFeeSummary({ available: false, reason: 'Fee tier unavailable' }) })
      .finally(() => { if (!cancelled) setFeeLoading(false) })
    return () => { cancelled = true }
  }, [isExpanded, isLiveCoinbase, account.id, feeSummary])

  const handleLinkPerps = async () => {
    setLinking(true)
    setPerpsError(null)
    try {
      await api.post(`/accounts/${account.id}/link-perps-portfolio`)
      if (onRefreshAccounts) await onRefreshAccounts()
    } catch (err: unknown) {
      const e = err as { response?: { data?: { detail?: string } } }
      setPerpsError(e.response?.data?.detail || 'Failed to link portfolio')
    } finally {
      setLinking(false)
    }
  }

  return (
    <div className={`${isDeleting ? 'opacity-50' : ''}`}>
      <div className="flex items-center justify-between px-4 py-3">
        <div className="flex items-center space-x-3 min-w-0">
          {/* Expand/collapse chevron for CEX accounts */}
          {isCex && onToggleExpand ? (
            <button
              onClick={onToggleExpand}
              className="p-0.5 hover:bg-slate-700 rounded transition-colors flex-shrink-0"
            >
              {isExpanded ? (
                <ChevronDown className="w-4 h-4 text-slate-400" />
              ) : (
                <ChevronRight className="w-4 h-4 text-slate-400" />
              )}
            </button>
          ) : null}

          {isCex ? (
            <Building2 className="w-5 h-5 text-blue-400 flex-shrink-0" />
          ) : (
            <Wallet className="w-5 h-5 text-orange-400 flex-shrink-0" />
          )}
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <span className="font-medium text-white truncate">{account.name}</span>
              {account.is_default && (
                <span className="px-1.5 py-0.5 text-[10px] font-medium bg-blue-500/20 text-blue-300 rounded">
                  DEFAULT
                </span>
              )}
              {account.prop_firm && (
                <span className="px-1.5 py-0.5 text-[10px] font-medium bg-purple-500/20 text-purple-300 rounded flex items-center gap-1">
                  <Shield className="w-2.5 h-2.5" />
                  {account.prop_firm.toUpperCase()}
                </span>
              )}
            </div>
            <p className="text-sm text-slate-400">
              {isCex ? (
                <span className="capitalize">{account.exchange}</span>
              ) : (
                <>
                  {getChainName(account.chain_id || 1)}
                  {account.short_address && (
                    <span className="font-mono ml-1">{account.short_address}</span>
                  )}
                </>
              )}
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2">
          {/* Bot count badge */}
          {account.bot_count > 0 && (
            <span className="text-xs text-slate-400 bg-slate-700 px-2 py-1 rounded">
              {account.bot_count} bot{account.bot_count !== 1 ? 's' : ''}
            </span>
          )}

          {/* Actions menu */}
          <div className="relative">
            <button
              onClick={onMenuToggle}
              disabled={isDeleting}
              className="p-2 hover:bg-slate-700 rounded-lg transition-colors"
            >
              <MoreVertical className="w-4 h-4 text-slate-400" />
            </button>

            {isMenuOpen && (
              <div className="absolute right-0 bottom-full mb-1 w-56 bg-slate-800 rounded-lg shadow-xl border border-slate-700 z-50 py-1">
                <button
                  onClick={onSetDefault}
                  disabled={account.is_default || readOnly}
                  className="w-full flex items-center gap-2 px-4 py-2 text-sm text-left hover:bg-slate-700 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                >
                  {account.is_default ? (
                    <>
                      <StarOff className="w-4 h-4 text-slate-400" />
                      <span>Already Default</span>
                    </>
                  ) : (
                    <>
                      <Star className="w-4 h-4 text-yellow-400" />
                      <span>Set as Default</span>
                    </>
                  )}
                </button>

                {/* Portfolio Conversion Options (CEX only) */}
                {onConvertToBTC && onConvertToUSD && (
                  <>
                    <div className="border-t border-slate-700 my-1" />
                    <div className="px-3 py-1.5">
                      <p className="text-xs text-slate-500 uppercase font-semibold">Convert Portfolio</p>
                    </div>
                    <button
                      onClick={() => {
                        onMenuToggle()
                        onConvertToBTC()
                      }}
                      disabled={isConverting || readOnly}
                      className="w-full flex items-center gap-2 px-4 py-2 text-sm text-left text-orange-400 hover:bg-slate-700 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                    >
                      <ArrowRightLeft className="w-4 h-4" />
                      <span>Convert to BTC</span>
                    </button>
                    <button
                      onClick={() => {
                        onMenuToggle()
                        onConvertToUSD()
                      }}
                      disabled={isConverting || readOnly}
                      className="w-full flex items-center gap-2 px-4 py-2 text-sm text-left text-green-400 hover:bg-slate-700 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                    >
                      <ArrowRightLeft className="w-4 h-4" />
                      <span>Convert to USD</span>
                    </button>
                  </>
                )}

                <div className="border-t border-slate-700 my-1" />

                {/* Reset Trade History — CEX accounts only */}
                {onResetTradeHistory && (
                  <button
                    onClick={() => {
                      onMenuToggle()
                      onResetTradeHistory()
                    }}
                    disabled={readOnly}
                    className="w-full flex items-center gap-2 px-4 py-2 text-sm text-left text-amber-400 hover:bg-slate-700 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    <RotateCcw className="w-4 h-4" />
                    <span>Reset Trade History</span>
                  </button>
                )}

                <div className="border-t border-slate-700 my-1" />
                <button
                  onClick={onDelete}
                  disabled={account.bot_count > 0 || readOnly}
                  className="w-full flex items-center gap-2 px-4 py-2 text-sm text-left text-red-400 hover:bg-slate-700 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                >
                  <Trash2 className="w-4 h-4" />
                  <span>{account.bot_count > 0 ? 'Has Active Bots' : 'Delete Account'}</span>
                </button>
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Expanded section: Perpetual Futures (CEX only) */}
      {isCex && isExpanded && (
        <div className="px-4 pb-3">
          <div className="ml-10 space-y-3">
            {/* Exchange fee tier — drives the fee-adjusted take-profit floor */}
            {isLiveCoinbase && (
            <div className="p-3 bg-slate-900/50 rounded-lg border border-slate-700/50">
              <div className="flex items-center gap-2 mb-1">
                <Percent className="w-4 h-4 text-blue-400" />
                <span className="text-sm font-medium text-white">Exchange Fees</span>
              </div>
              {feeLoading && <div className="text-xs text-slate-400">Loading fee tier…</div>}
              {!feeLoading && feeSummary?.available && (
                <div className="space-y-0.5 text-xs">
                  <div className="text-slate-300">
                    Tier <span className="font-medium text-white">{feeSummary.tier}</span>
                    {' · '}Maker <span className="text-green-400">{((feeSummary.maker_rate ?? 0) * 100).toFixed(2)}%</span>
                    {' / '}Taker <span className="text-amber-400">{((feeSummary.taker_rate ?? 0) * 100).toFixed(2)}%</span>
                  </div>
                  <div className="text-slate-400">
                    30-day volume ${(feeSummary.volume_30d ?? 0).toLocaleString(undefined, { maximumFractionDigits: 0 })}
                    {' · '}fees ${(feeSummary.fees_30d ?? 0).toFixed(2)}
                  </div>
                </div>
              )}
              {!feeLoading && feeSummary && !feeSummary.available && (
                <div className="text-xs text-slate-500">{feeSummary.reason || 'Fee tier unavailable'}</div>
              )}
              <a
                href="https://www.coinbase.com/advanced-fees"
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1 mt-1.5 text-xs text-blue-400 hover:text-blue-300"
              >
                Check fee tier on Coinbase
                <ExternalLink className="w-3 h-3" />
              </a>
            </div>
            )}

            {/* Perpetual Futures (Coinbase INTX only) */}
            {(!account.exchange || account.exchange === 'coinbase') && (
            <div className="p-3 bg-slate-900/50 rounded-lg border border-slate-700/50">
              <div className="flex items-center gap-2 mb-2">
                <Link2 className="w-4 h-4 text-purple-400" />
                <span className="text-sm font-medium text-white">Perpetual Futures</span>
              </div>

              {hasPerps ? (
                <div className="space-y-1">
                  <div className="flex items-center gap-2 text-sm">
                    <CheckCircle className="w-3.5 h-3.5 text-green-400" />
                    <span className="text-green-400">INTX Portfolio Linked</span>
                  </div>
                  <div className="text-xs text-slate-400 font-mono">
                    UUID: {account.perps_portfolio_uuid}
                  </div>
                  <div className="text-xs text-slate-400">
                    Leverage: {account.default_leverage || 1}x | Margin: {account.margin_type || 'CROSS'}
                  </div>
                </div>
              ) : (
                <div className="space-y-2">
                  <p className="text-xs text-slate-400">
                    Link your Coinbase INTX perpetuals portfolio to enable futures trading.
                  </p>
                  {perpsError && (
                    <div className="flex items-center gap-2 text-xs text-red-400">
                      <AlertCircle className="w-3.5 h-3.5" />
                      {perpsError}
                    </div>
                  )}
                  <button
                    onClick={handleLinkPerps}
                    disabled={linking || readOnly}
                    className="px-3 py-1.5 bg-purple-600 hover:bg-purple-700 disabled:bg-slate-600 disabled:cursor-not-allowed text-white text-xs font-medium rounded-lg transition-colors"
                  >
                    {linking ? 'Discovering...' : 'Link Perpetuals Portfolio'}
                  </button>
                </div>
              )}
            </div>
            )}

            {/* PropGuard Status (prop firm accounts only) */}
            {account.prop_firm && (
              <PropGuardStatus account={account} />
            )}

            {/* Account Sharing — not shown to shadow members (read-only access, no management UI) */}
            {account.membership_role !== 'shadow' && (
              <AccountSharingPanel
                accountId={account.id}
                accountName={account.name}
                membershipRole={account.membership_role ?? 'owner'}
                currentUserId={currentUserId || 0}
                onLeave={onRefreshAccounts}
              />
            )}
          </div>
        </div>
      )}
    </div>
  )
}

export default AccountsManagement
