/**
 * Portfolio Management Component
 *
 * Combined settings for Auto-Buy BTC and Portfolio Rebalancing.
 * These features are mutually exclusive — enabling one disables the other.
 * A 3-way mode selector lets users pick: Off, Auto-Buy BTC, or Rebalancing.
 */

import {
  Clock, Save, RefreshCw, AlertTriangle, Loader2,
  DollarSign, TrendingUp, PieChart as PieChartIcon, BarChart3, Briefcase, Trash2,
} from 'lucide-react'
import { PieChart, Pie, Cell, Tooltip, ResponsiveContainer } from 'recharts'
import type { RebalanceStatus } from '../../services/api'
import {
  CURRENCIES, CURRENCY_HEX, MIN_BALANCE_CONFIG, INTERVAL_OPTIONS, MODE_OPTIONS,
} from './PortfolioManagement.helpers'
import { usePortfolioManagement, type Account } from './usePortfolioManagement'
import { DriftControls, type DriftLimitsPatch } from './DriftLimitsEditor'

interface PortfolioManagementProps {
  accounts: Account[]
  userId: number
}

// ─── Component ───────────────────────────────────────────────────────────────

export function PortfolioManagement({ accounts, userId }: PortfolioManagementProps) {
  const {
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
  } = usePortfolioManagement(accounts, userId)

  // A cleared override is sent as the clear flag (NULL on the server) and shown as empty locally.
  const applyDriftPatch = (accountId: number, patch: DriftLimitsPatch) => {
    const { clear_drift_over_pct, clear_drift_under_pct, ...rest } = patch
    updateRB(accountId, {
      ...rest,
      ...(clear_drift_over_pct ? { drift_over_pct: null, clear_drift_over_pct: true } : {}),
      ...(clear_drift_under_pct ? { drift_under_pct: null, clear_drift_under_pct: true } : {}),
    })
  }

  // ─── Render ─────────────────────────────────────────────────────────────────

  if (cexAccounts.length === 0) {
    return (
      <div className="bg-slate-800 rounded-lg p-6 border border-slate-700">
        <h2 className="text-xl font-semibold text-white flex items-center gap-2">
          <Briefcase size={20} />
          Portfolio Management
        </h2>
        <p className="text-slate-400 mt-2">No CEX accounts available. Add an exchange account to use portfolio management.</p>
      </div>
    )
  }

  if (loading) {
    return (
      <div className="bg-slate-800 rounded-lg p-6 border border-slate-700">
        <h2 className="text-xl font-semibold text-white flex items-center gap-2">
          <Briefcase size={20} />
          Portfolio Management
        </h2>
        <div className="flex items-center gap-2 mt-4 text-slate-400">
          <Loader2 size={18} className="animate-spin" />
          <span className="text-sm">Loading portfolio settings...</span>
        </div>
      </div>
    )
  }

  return (
    <div className="bg-slate-800 rounded-lg p-6 border border-slate-700">
      <div className="mb-6">
        <h2 className="text-xl font-semibold text-white flex items-center gap-2">
          <Briefcase size={20} />
          Portfolio Management
        </h2>
        <p className="text-sm text-slate-400 mt-1">
          Auto-buy BTC from stablecoins or maintain target allocations across currencies.
          Only one mode can be active at a time.
        </p>
      </div>

      {message && (
        <div className={`mb-4 p-3 rounded text-sm ${
          message.type === 'success'
            ? 'bg-green-900/30 border border-green-700 text-green-400'
            : 'bg-red-900/30 border border-red-700 text-red-400'
        }`}>
          {message.text}
        </div>
      )}

      <div className="space-y-6">
        {cexAccounts.map(account => {
          const ab = autoBuySettings[account.id]
          const rb = rebalanceSettings[account.id]
          if (!ab && !rb) return null

          const isObserver = account.membership_role === 'shadow'
          const canWriteAccount = canWrite && !isObserver
          const mode = getMode(account.id)
          const status = statuses[account.id]
          const hasWarning = hasStablecoinBots(account.id)

          return (
            <div key={account.id} className="bg-slate-700/50 rounded-lg p-4 border border-slate-600">
              {/* Account header */}
              <div className="flex items-center gap-2 mb-3">
                <h3 className="text-lg font-medium text-white">{account.name}</h3>
                {isObserver && (
                  <span className="text-xs text-violet-400 bg-violet-900/40 px-2 py-0.5 rounded-full">
                    Observer — Read-Only
                  </span>
                )}
              </div>

              {/* Mode selector */}
              <div className="flex rounded-lg overflow-hidden border border-slate-600 mb-4">
                {MODE_OPTIONS.map(opt => (
                  <button
                    key={opt.value}
                    onClick={() => canWriteAccount && handleModeChange(account.id, opt.value)}
                    disabled={!canWriteAccount}
                    className={`flex-1 px-3 py-2.5 text-sm font-medium transition-colors ${
                      mode === opt.value
                        ? opt.value === 'off'
                          ? 'bg-slate-600 text-white'
                          : 'bg-emerald-600 text-white'
                        : 'bg-slate-800 text-slate-400 hover:text-white hover:bg-slate-700'
                    } ${!canWriteAccount ? 'cursor-not-allowed opacity-50' : ''}`}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>

              {/* ───── Blacklisted coins ───── */}
              <div className="border-t border-slate-600 pt-3 mb-4">
                <label className={`flex items-center gap-2 ${!canWriteAccount ? 'cursor-not-allowed' : 'cursor-pointer'}`}>
                  <input
                    type="checkbox"
                    checked={blacklistLiquidation[account.id]?.auto_liquidate_blacklisted ?? false}
                    onChange={(e) => handleBlacklistLiquidationSave(account.id, { auto_liquidate_blacklisted: e.target.checked })}
                    disabled={!canWriteAccount}
                    className="w-4 h-4"
                  />
                  <span className="text-sm font-medium text-slate-200">Auto-sell positions in blacklisted coins</span>
                </label>
                <p className="text-xs text-slate-500 mt-1 ml-6">
                  When a coin is blacklisted (by you or the coin review), open positions in it are closed at market. Coins newly blacklisted are closed automatically.
                </p>
              </div>

              {/* ───── Auto-Buy Panel ───── */}
              {mode === 'autobuy' && ab && (
                <div className="space-y-4">
                  {hasWarning && (
                    <div className="bg-yellow-900/30 border border-yellow-700 rounded p-3">
                      <div className="flex items-start gap-2">
                        <AlertTriangle size={18} className="text-yellow-400 mt-0.5 flex-shrink-0" />
                        <div className="text-sm text-yellow-300">
                          <strong>Warning:</strong> This account has bots trading USD/USDC/USDT pairs.
                          Auto-buying BTC may interfere with bot operations by converting their quote currency.
                        </div>
                      </div>
                    </div>
                  )}

                  {/* Check Interval & Order Type */}
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                    <div>
                      <label className="block text-sm font-medium text-slate-300 mb-1">
                        <Clock size={14} className="inline mr-1" />
                        Check Every (minutes)
                      </label>
                      <input
                        type="number"
                        min="1"
                        max="1440"
                        value={ab.check_interval_minutes}
                        onChange={(e) => updateAB(account.id, {
                          check_interval_minutes: parseInt(e.target.value) || 5,
                        })}
                        disabled={!canWriteAccount}
                        className="w-full bg-slate-700 text-white px-3 py-2 rounded border border-slate-600"
                      />
                    </div>
                    <div>
                      <label className="block text-sm font-medium text-slate-300 mb-1">
                        <TrendingUp size={14} className="inline mr-1" />
                        Order Type
                      </label>
                      <select
                        value={ab.order_type}
                        onChange={(e) => updateAB(account.id, { order_type: e.target.value })}
                        disabled={!canWriteAccount}
                        className="w-full bg-slate-700 text-white px-3 py-2 rounded border border-slate-600"
                      >
                        <option value="market">Market (Immediate)</option>
                        <option value="limit">Limit (Auto-Repriced)</option>
                      </select>
                    </div>
                  </div>

                  {/* Per-stablecoin settings */}
                  <div className="space-y-3">
                    <h4 className="text-sm font-semibold text-slate-300">
                      <DollarSign size={14} className="inline mr-1" />
                      Stablecoins
                    </h4>

                    {([
                      { label: 'USD', enabledKey: 'usd_enabled' as const, minKey: 'usd_min' as const },
                      { label: 'USDC', enabledKey: 'usdc_enabled' as const, minKey: 'usdc_min' as const },
                      { label: 'USDT', enabledKey: 'usdt_enabled' as const, minKey: 'usdt_min' as const },
                    ]).map(coin => (
                      <div key={coin.label} className="flex items-center gap-4 bg-slate-800/50 p-3 rounded">
                        <label className={`flex items-center gap-2 flex-shrink-0 ${!canWriteAccount ? 'cursor-not-allowed' : 'cursor-pointer'}`}>
                          <input
                            type="checkbox"
                            checked={ab[coin.enabledKey]}
                            onChange={(e) => updateAB(account.id, { [coin.enabledKey]: e.target.checked })}
                            disabled={!canWriteAccount}
                            className="w-4 h-4"
                          />
                          <span className="text-white font-medium">{coin.label}</span>
                        </label>
                        <div className="flex items-center gap-2 flex-1">
                          <span className="text-slate-400 text-sm">Min:</span>
                          <input
                            type="number"
                            min="1"
                            step="1"
                            disabled={!canWriteAccount || !ab[coin.enabledKey]}
                            value={ab[coin.minKey]}
                            onChange={(e) => updateAB(account.id, {
                              [coin.minKey]: parseFloat(e.target.value) || 10,
                            })}
                            className={`w-24 px-2 py-1 rounded border text-sm ${
                              canWriteAccount && ab[coin.enabledKey]
                                ? 'bg-slate-700 text-white border-slate-600'
                                : 'bg-slate-800 text-slate-500 border-slate-700 cursor-not-allowed'
                            }`}
                          />
                          <span className="text-slate-400 text-sm">{coin.label}</span>
                        </div>
                      </div>
                    ))}
                  </div>

                  {/* Save */}
                  <button
                    onClick={() => handleSaveAutoBuy(account.id)}
                    disabled={saving === account.id || !canWriteAccount}
                    className="w-full bg-emerald-600 hover:bg-emerald-700 disabled:bg-slate-600 disabled:cursor-not-allowed text-white px-4 py-2 rounded flex items-center justify-center gap-2"
                  >
                    <Save size={16} />
                    {saving === account.id ? 'Saving...' : 'Save Settings'}
                  </button>
                </div>
              )}

              {/* ───── Rebalance Panel ───── */}
              {mode === 'rebalance' && rb && (
                <div className="space-y-5">
                  {/* Allocation bar */}
                  {(() => {
                    const deployFrac = (status && status.total_value_usd > 0)
                      ? Math.min(1, status.deployable_value_usd / status.total_value_usd)
                      : 1
                    const reservePct = Math.max(0, (1 - deployFrac) * 100)
                    return (
                      <div className="h-3 rounded-full overflow-hidden flex">
                        {CURRENCIES.map(({ key, bgColor }) => (
                          <div
                            key={key}
                            className={`${bgColor} transition-all`}
                            style={{ width: `${rb[key] * deployFrac}%` }}
                          />
                        ))}
                        {reservePct > 0 && (
                          <div
                            className="bg-slate-600 transition-all"
                            style={{ width: `${reservePct}%` }}
                            title={`${reservePct.toFixed(1)}% reserved`}
                          />
                        )}
                      </div>
                    )
                  })()}

                  {/* Sliders */}
                  {(() => {
                    const deployFrac = (status && status.total_value_usd > 0)
                      ? Math.min(1, status.deployable_value_usd / status.total_value_usd)
                      : 1
                    const hasReserve = hasAnyReserve(rb) && deployFrac < 1
                    return (
                      <div className="space-y-3">
                        {CURRENCIES.map(({ key, label, color }) => {
                          const effectivePct = (rb[key] * deployFrac)
                          return (
                            <div key={key} className="flex items-center gap-3">
                              <span className={`w-10 text-sm font-medium ${color}`}>{label}</span>
                              <input
                                type="range"
                                min="0"
                                max="100"
                                value={rb[key]}
                                onChange={(e) => handleSliderChange(account.id, key, parseInt(e.target.value))}
                                disabled={!canWriteAccount}
                                className="flex-1 h-2 bg-slate-600 rounded-lg appearance-none cursor-pointer accent-slate-400"
                              />
                              {hasReserve ? (
                                <span className="w-20 text-right text-sm font-mono leading-tight">
                                  <span className="text-white">{effectivePct.toFixed(1)}%</span>
                                  <span className="text-slate-500 text-xs"> ({rb[key]}%)</span>
                                </span>
                              ) : (
                                <span className="w-12 text-right text-sm text-white font-mono">{rb[key]}%</span>
                              )}
                            </div>
                          )
                        })}
                      </div>
                    )
                  })()}
                  {/* Deployable pool context — shown when reserves exist */}
                  {hasAnyReserve(rb) && status && (
                    <p className="text-xs text-slate-400 mt-1">
                      Targets are % of your deployable balance
                      {status.deployable_value_usd > 0 && (
                        <> (${status.deployable_value_usd.toLocaleString(undefined, { maximumFractionDigits: 0 })} of ${status.total_value_usd.toLocaleString(undefined, { maximumFractionDigits: 0 })} total — ${status.reserve_value_usd.toLocaleString(undefined, { maximumFractionDigits: 0 })} reserved)</>
                      )}.
                      Bots in overweight currencies are paused until rebalancing restores the target.
                    </p>
                  )}

                  {/* Settings row */}
                  <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
                    <div>
                      <label className="block text-sm font-medium text-slate-300 mb-1">
                        <Clock size={14} className="inline mr-1" />
                        Check Interval
                      </label>
                      <select
                        value={rb.check_interval_minutes}
                        onChange={(e) => updateRB(account.id, { check_interval_minutes: parseInt(e.target.value) })}
                        disabled={!canWriteAccount}
                        className="w-full bg-slate-700 text-white px-3 py-2 rounded border border-slate-600 text-sm"
                      >
                        {INTERVAL_OPTIONS.map(opt => (
                          <option key={opt.value} value={opt.value}>{opt.label}</option>
                        ))}
                      </select>
                    </div>
                    <div className="sm:col-span-2">
                      <DriftControls
                        threshold={rb.drift_threshold_pct}
                        over={rb.drift_over_pct ?? null}
                        under={rb.drift_under_pct ?? null}
                        disabled={!canWriteAccount}
                        onThresholdChange={(v) => updateRB(account.id, { drift_threshold_pct: v })}
                        onPatch={(patch) => applyDriftPatch(account.id, patch)}
                        onClear={() => applyDriftPatch(account.id, { clear_drift_over_pct: true, clear_drift_under_pct: true })}
                      />
                    </div>
                    <div>
                      <label className="block text-sm font-medium text-slate-300 mb-1">
                        Min Trade Size
                      </label>
                      <div className="flex items-center gap-2">
                        <input
                          type="range" min="1" max="25"
                          value={rb.min_trade_pct}
                          onChange={(e) => updateRB(account.id, { min_trade_pct: parseInt(e.target.value) })}
                          disabled={!canWriteAccount}
                          className="flex-1 h-2 bg-slate-600 rounded-lg appearance-none cursor-pointer accent-slate-400"
                        />
                        <span className="text-sm text-white font-mono w-8 text-right">{rb.min_trade_pct}%</span>
                      </div>
                    </div>
                  </div>

                  {/* Minimum Balance Reserves */}
                  <details
                    className="group border-t border-slate-600 pt-3"
                    open={reservesOpen[account.id] ?? false}
                    onToggle={(e) => {
                      const isOpen = (e.target as HTMLDetailsElement).open
                      if (isOpen !== (reservesOpen[account.id] ?? false)) {
                        toggleReservesOpen(account.id)
                      }
                    }}
                  >
                    <summary className="cursor-pointer text-sm font-medium text-slate-300 hover:text-white select-none flex items-center gap-1">
                      <span className="text-xs text-slate-500 group-open:rotate-90 transition-transform">&#9654;</span>
                      Minimum Balance Reserves
                      <span className="text-xs text-slate-500 font-normal ml-1">(optional)</span>
                    </summary>
                    <p className="text-xs text-slate-500 mt-2 mb-3">
                      Maintain a minimum free balance per currency. The rebalancer will top up from other currencies if needed.
                    </p>
                    <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                      {CURRENCIES.map(c => {
                        const cfg = MIN_BALANCE_CONFIG[c.label]
                        if (!cfg) return null
                        return (
                          <div key={cfg.key}>
                            <label className={`block text-xs ${c.color} mb-1 font-medium`}>
                              Min {c.label}
                            </label>
                            <input
                              type="number"
                              value={(rb[cfg.key] as number) || ''}
                              onChange={(e) => {
                                const val = e.target.value === '' ? 0 : parseFloat(e.target.value)
                                updateRB(account.id, { [cfg.key]: val })
                              }}
                              step={cfg.step}
                              min="0"
                              placeholder={cfg.placeholder}
                              disabled={!canWriteAccount}
                              className="w-full bg-slate-700 text-white px-2 py-1.5 rounded border border-slate-600 text-sm font-mono"
                            />
                          </div>
                        )
                      })}
                    </div>
                  </details>

                  {/* Current allocation status */}
                  <div className="bg-slate-800/50 rounded p-3">
                    <div className="flex items-center justify-between mb-2">
                      <span className="text-xs text-slate-400 uppercase tracking-wide">Current Allocation</span>
                      <div className="flex items-center gap-2">
                        {status && (
                          <div className="flex bg-slate-700 rounded overflow-hidden">
                            <button
                              onClick={() => setChartView('bar')}
                              className={`p-1 ${chartView === 'bar' ? 'bg-slate-500 text-white' : 'text-slate-400 hover:text-white'}`}
                              title="Stacked bar"
                            >
                              <BarChart3 size={14} />
                            </button>
                            <button
                              onClick={() => setChartView('pie')}
                              className={`p-1 ${chartView === 'pie' ? 'bg-slate-500 text-white' : 'text-slate-400 hover:text-white'}`}
                              title="Pie chart"
                            >
                              <PieChartIcon size={14} />
                            </button>
                          </div>
                        )}
                        <button
                          onClick={() => fetchStatus(account.id)}
                          disabled={loadingStatus === account.id}
                          className="text-xs text-slate-400 hover:text-white flex items-center gap-1"
                        >
                          <RefreshCw size={12} className={loadingStatus === account.id ? 'animate-spin' : ''} />
                          Refresh
                        </button>
                      </div>
                    </div>
                    {status ? (
                      <div>
                        {(() => {
                          const deployFrac = status.total_value_usd > 0
                            ? Math.min(1, status.deployable_value_usd / status.total_value_usd)
                            : 1
                          // current_*_pct are % of deployable — scale each to % of total for display
                          const perCurrency = CURRENCIES.map(c => {
                            const resPctKey = `reserve_${c.label.toLowerCase()}_pct` as keyof RebalanceStatus
                            return {
                              ...c,
                              deployDisplayPct: parseFloat(((status[`current_${c.label.toLowerCase()}_pct` as keyof RebalanceStatus] as number) * deployFrac).toFixed(1)),
                              targetDisplayPct: parseFloat((rb[c.key] * deployFrac).toFixed(1)),
                              reserveDisplayPct: parseFloat(((status[resPctKey] as number) || 0).toFixed(1)),
                            }
                          })
                          const hasAnyReserveInChart = perCurrency.some(c => c.reserveDisplayPct > 0)

                          // Build pie data: interleaved deployable + reserve slices per currency
                          const pieData = perCurrency.flatMap(c => [
                            ...(c.deployDisplayPct > 0 ? [{ name: c.label, value: c.deployDisplayPct, color: CURRENCY_HEX[c.label], isReserve: false }] : []),
                            ...(c.reserveDisplayPct > 0 ? [{ name: `${c.label} (reserved)`, value: c.reserveDisplayPct, color: CURRENCY_HEX[c.label], isReserve: true }] : []),
                          ])

                          return chartView === 'pie' ? (
                            <div className="flex items-center justify-center gap-4">
                              <div className="w-[140px] h-[140px]">
                                <ResponsiveContainer width="100%" height="100%">
                                  <PieChart>
                                    <Pie
                                      data={pieData}
                                      cx="50%" cy="50%"
                                      innerRadius={35} outerRadius={60}
                                      paddingAngle={2} dataKey="value" strokeWidth={0}
                                    >
                                      {pieData.map((entry, i) => (
                                        <Cell key={i} fill={entry.isReserve ? `${entry.color}66` : entry.color} />
                                      ))}
                                    </Pie>
                                    <Tooltip
                                      contentStyle={{ backgroundColor: '#1e293b', border: '1px solid #475569', borderRadius: '6px' }}
                                      itemStyle={{ color: '#e2e8f0' }}
                                      formatter={(value) => [`${Number(value ?? 0).toFixed(1)}%`, '']}
                                      labelFormatter={(label) => label ?? ''}
                                    />
                                  </PieChart>
                                </ResponsiveContainer>
                              </div>
                              <div className="space-y-2">
                                {perCurrency.map(c => (
                                  <div key={c.key} className="flex items-center gap-2">
                                    <div className={`w-3 h-3 rounded-full ${c.bgColor}`} />
                                    <span className={`${c.color} font-mono text-sm`}>
                                      {c.deployDisplayPct.toFixed(1)}%
                                      {c.reserveDisplayPct > 0 && (
                                        <span className="text-[10px] ml-0.5" style={{ color: `${CURRENCY_HEX[c.label]}88` }}>
                                          +{c.reserveDisplayPct.toFixed(1)}%
                                        </span>
                                      )}
                                    </span>
                                    <span className="text-xs text-slate-500">{c.label}</span>
                                    <span className="text-xs text-slate-600">target {c.targetDisplayPct.toFixed(1)}%</span>
                                  </div>
                                ))}
                              </div>
                            </div>
                          ) : (
                            <div className="space-y-2">
                              <div>
                                <div className="text-[10px] text-slate-500 mb-1">CURRENT</div>
                                <div className="h-7 rounded overflow-hidden flex">
                                  {perCurrency.flatMap(c => [
                                    c.deployDisplayPct > 0 && (
                                      <div
                                        key={`${c.key}-deploy`}
                                        className="flex items-center justify-center text-[10px] font-mono text-white transition-all"
                                        style={{ width: `${c.deployDisplayPct}%`, backgroundColor: `${CURRENCY_HEX[c.label]}cc` }}
                                      >
                                        {c.deployDisplayPct >= 8 && `${c.deployDisplayPct}%`}
                                      </div>
                                    ),
                                    c.reserveDisplayPct > 0 && (
                                      <div
                                        key={`${c.key}-reserve`}
                                        className="flex items-center justify-center text-[10px] font-mono transition-all"
                                        style={{
                                          width: `${c.reserveDisplayPct}%`,
                                          backgroundColor: `${CURRENCY_HEX[c.label]}44`,
                                          borderTop: `2px dashed ${CURRENCY_HEX[c.label]}cc`,
                                          borderBottom: `2px dashed ${CURRENCY_HEX[c.label]}cc`,
                                          color: `${CURRENCY_HEX[c.label]}cc`,
                                        }}
                                      >
                                        {c.reserveDisplayPct >= 8 && `${c.reserveDisplayPct}%`}
                                      </div>
                                    ),
                                  ])}
                                </div>
                              </div>
                              <div>
                                <div className="text-[10px] text-slate-500 mb-1">TARGET</div>
                                <div className="h-7 rounded overflow-hidden flex">
                                  {perCurrency.flatMap(c => [
                                    c.targetDisplayPct > 0 && (
                                      <div
                                        key={`${c.key}-target`}
                                        className="flex items-center justify-center text-[10px] font-mono transition-all"
                                        style={{
                                          width: `${c.targetDisplayPct}%`,
                                          backgroundColor: `${CURRENCY_HEX[c.label]}30`,
                                          border: `1px solid ${CURRENCY_HEX[c.label]}80`,
                                          color: `${CURRENCY_HEX[c.label]}cc`,
                                        }}
                                      >
                                        {c.targetDisplayPct >= 8 && `${c.targetDisplayPct}%`}
                                      </div>
                                    ),
                                    c.reserveDisplayPct > 0 && (
                                      <div
                                        key={`${c.key}-reserve`}
                                        className="flex items-center justify-center text-[10px] font-mono transition-all"
                                        style={{
                                          width: `${c.reserveDisplayPct}%`,
                                          backgroundColor: `${CURRENCY_HEX[c.label]}22`,
                                          borderTop: `2px dashed ${CURRENCY_HEX[c.label]}80`,
                                          borderBottom: `2px dashed ${CURRENCY_HEX[c.label]}80`,
                                          color: `${CURRENCY_HEX[c.label]}88`,
                                        }}
                                      >
                                        {c.reserveDisplayPct >= 8 && `${c.reserveDisplayPct}%`}
                                      </div>
                                    ),
                                  ])}
                                </div>
                              </div>
                              <div className="flex flex-wrap justify-center gap-x-4 gap-y-1 mt-1">
                                {CURRENCIES.map(c => (
                                  <span key={c.key} className="flex items-center gap-1 text-[10px]">
                                    <span className={`w-2.5 h-2.5 rounded-sm ${c.bgColor} inline-block`} />
                                    <span className="text-slate-400">{c.label}</span>
                                  </span>
                                ))}
                                {hasAnyReserveInChart && (
                                  <span className="flex items-center gap-1 text-[10px]">
                                    <span className="w-2.5 h-2.5 rounded-sm inline-block border border-dashed border-slate-400 bg-slate-700" />
                                    <span className="text-slate-400">Reserved (same color, dashed)</span>
                                  </span>
                                )}
                              </div>
                            </div>
                          )
                        })()}
                        <div className="text-xs text-slate-500 text-center mt-2">
                          Total value: ${status.total_value_usd.toLocaleString(undefined, { maximumFractionDigits: 2 })}
                        </div>
                      </div>
                    ) : (
                      <p className="text-xs text-slate-500 text-center py-2">
                        Click Refresh to see current allocation
                      </p>
                    )}
                  </div>

                  {/* Dust Sweep */}
                  {(() => {
                    const dust = dustSettings[account.id]
                    if (!dust) return null
                    const totalDustUsd = dust.dust_positions.reduce((sum, d) => sum + d.usd_value, 0)
                    return (
                      <details
                        className="group border-t border-slate-600 pt-3"
                        open={dustOpen[account.id] ?? false}
                        onToggle={(e) => {
                          const isOpen = (e.target as HTMLDetailsElement).open
                          if (isOpen !== (dustOpen[account.id] ?? false)) {
                            toggleDustOpen(account.id)
                          }
                        }}
                      >
                        <summary className="cursor-pointer text-sm font-medium text-slate-300 hover:text-white select-none flex items-center gap-1">
                          <span className="text-xs text-slate-500 group-open:rotate-90 transition-transform">&#9654;</span>
                          <Trash2 size={14} className="mr-1" />
                          Dust Sweep
                          {dust.dust_positions.length > 0 && (
                            <span className="text-xs text-slate-500 font-normal ml-1">
                              ({dust.dust_positions.length} coin{dust.dust_positions.length !== 1 ? 's' : ''}, ~${totalDustUsd.toFixed(2)})
                            </span>
                          )}
                        </summary>
                        <div className="mt-3 space-y-3">
                          <p className="text-xs text-slate-500">
                            Sell non-target dust positions into the most underweight target currency.
                          </p>

                          {/* Controls row */}
                          <div className="flex flex-wrap items-center gap-4">
                            <label className={`flex items-center gap-2 ${!canWriteAccount ? 'cursor-not-allowed' : 'cursor-pointer'}`}>
                              <input
                                type="checkbox"
                                checked={dust.enabled}
                                onChange={(e) => handleDustSettingsSave(account.id, { enabled: e.target.checked })}
                                disabled={!canWriteAccount}
                                className="w-4 h-4"
                              />
                              <span className="text-sm text-slate-300">Auto-sweep monthly</span>
                            </label>
                            <div className="flex items-center gap-2">
                              <span className="text-xs text-slate-400">Threshold:</span>
                              <div className="flex items-center">
                                <span className="text-xs text-slate-400 mr-1">$</span>
                                <input
                                  type="number"
                                  min="1"
                                  max="1000"
                                  step="1"
                                  value={dust.threshold_usd}
                                  onChange={(e) => {
                                    const val = parseFloat(e.target.value) || 5
                                    setDustSettings(prev => ({
                                      ...prev,
                                      [account.id]: { ...prev[account.id], threshold_usd: val },
                                    }))
                                  }}
                                  onBlur={(e) => {
                                    const val = parseFloat(e.target.value) || 5
                                    handleDustSettingsSave(account.id, { threshold_usd: val })
                                  }}
                                  disabled={!canWriteAccount}
                                  className="w-16 bg-slate-700 text-white px-2 py-1 rounded border border-slate-600 text-sm font-mono"
                                />
                              </div>
                            </div>
                          </div>

                          {/* Dust positions list */}
                          {dust.dust_positions.length > 0 ? (
                            <div className="bg-slate-800/50 rounded p-2">
                              <div className="space-y-1">
                                {dust.dust_positions.map(pos => (
                                  <div key={pos.coin} className="flex items-center justify-between text-sm px-2 py-1">
                                    <span className="text-white font-medium w-12">{pos.coin}</span>
                                    <span className="text-slate-400 font-mono flex-1 text-right mr-4">{pos.amount}</span>
                                    <span className="text-slate-300 font-mono w-20 text-right">${pos.usd_value.toFixed(2)}</span>
                                  </div>
                                ))}
                              </div>
                            </div>
                          ) : (
                            <p className="text-xs text-slate-500 text-center py-2">No dust positions above threshold</p>
                          )}

                          {/* Sweep Now + last swept */}
                          <div className="flex items-center justify-between">
                            <button
                              onClick={() => handleSweepNow(account.id)}
                              disabled={sweeping === account.id || !canWriteAccount || dust.dust_positions.length === 0}
                              className="bg-amber-600 hover:bg-amber-700 disabled:bg-slate-600 disabled:cursor-not-allowed text-white px-4 py-1.5 rounded text-sm flex items-center gap-2"
                            >
                              <Trash2 size={14} />
                              {sweeping === account.id ? 'Sweeping...' : 'Sweep Now'}
                            </button>
                            <span className="text-xs text-slate-500">
                              Last swept: {dust.last_sweep_at
                                ? new Date(dust.last_sweep_at).toLocaleDateString()
                                : 'never'}
                            </span>
                          </div>
                          <p className="text-[10px] text-slate-600">
                            Sells into the most underweight target currency to help rebalancing.
                          </p>
                        </div>
                      </details>
                    )
                  })()}

                  {/* Save */}
                  <button
                    onClick={() => handleSaveRebalance(account.id)}
                    disabled={saving === account.id || !canWriteAccount}
                    className="w-full bg-emerald-600 hover:bg-emerald-700 disabled:bg-slate-600 disabled:cursor-not-allowed text-white px-4 py-2 rounded flex items-center justify-center gap-2 text-sm"
                  >
                    <Save size={16} />
                    {saving === account.id ? 'Saving...' : 'Save Settings'}
                  </button>
                </div>
              )}

              {/* Off mode message */}
              {mode === 'off' && (
                <p className="text-sm text-slate-500 text-center py-4">
                  Select a mode above to configure automatic portfolio management.
                </p>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}
