/**
 * Risk Alerts Manager
 *
 * Lets a user create, toggle, and delete configurable risk-alert rules.
 * Rules are evaluated server-side on a schedule; when a threshold is breached
 * the backend pushes a `risk_alert` WebSocket message that surfaces as a toast.
 *
 * Rule types:
 *  - bot_inactivity_hours          — a bot with an open position hasn't traded in N hours
 *  - account_drawdown_pct          — account value fell N% from its 30-day peak
 *  - position_safety_orders_remaining — a position has ≤ N safety orders left to deploy
 */

import { useState, useEffect, useCallback } from 'react'
import { ShieldAlert, Plus, Trash2, AlertCircle, RefreshCw } from 'lucide-react'
import {
  alertRulesApi,
  AlertRule,
  AlertRuleType,
} from '../../services/api'
import { useAccount } from '../../contexts/AccountContext'
import { useHasPermission } from '../../hooks/usePermission'

interface RuleTypeMeta {
  label: string
  unit: string
  help: string
  defaultThreshold: number
}

const RULE_TYPE_META: Record<AlertRuleType, RuleTypeMeta> = {
  bot_inactivity_hours: {
    label: 'Bot inactivity',
    unit: 'hours',
    help: 'Alert when a bot with an open position has not traded for this many hours.',
    defaultThreshold: 24,
  },
  account_drawdown_pct: {
    label: 'Account drawdown',
    unit: '%',
    help: 'Alert when account value falls this far below its 30-day peak.',
    defaultThreshold: 15,
  },
  position_safety_orders_remaining: {
    label: 'Safety orders running low',
    unit: 'left',
    help: 'Alert when an open position has this many (or fewer) safety orders left to deploy.',
    defaultThreshold: 1,
  },
}

const RULE_TYPES = Object.keys(RULE_TYPE_META) as AlertRuleType[]

export function RiskAlertsManager() {
  const canWritePrefs = useHasPermission('preferences:write')
  const { accounts } = useAccount()
  const [rules, setRules] = useState<AlertRule[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)

  // New-rule form state
  const [newType, setNewType] = useState<AlertRuleType>('account_drawdown_pct')
  const [newThreshold, setNewThreshold] = useState<number>(RULE_TYPE_META.account_drawdown_pct.defaultThreshold)
  const [newAccountId, setNewAccountId] = useState<number | ''>('')
  const [newCooldown, setNewCooldown] = useState<number>(360)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      setRules(await alertRulesApi.getAll())
    } catch {
      setError('Failed to load alert rules.')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    load()
  }, [load])

  const onTypeChange = (t: AlertRuleType) => {
    setNewType(t)
    setNewThreshold(RULE_TYPE_META[t].defaultThreshold)
  }

  const accountName = (id: number | null) =>
    id == null ? 'All accounts' : (accounts.find((a) => a.id === id)?.name ?? `Account #${id}`)

  const handleCreate = async () => {
    if (!Number.isFinite(newThreshold) || newThreshold < 0) {
      setError('Threshold must be 0 or greater.')
      return
    }
    setSaving(true)
    setError(null)
    try {
      const created = await alertRulesApi.create({
        rule_type: newType,
        threshold: newThreshold,
        account_id: newAccountId === '' ? null : newAccountId,
        cooldown_minutes: Math.max(1, newCooldown),
      })
      setRules((prev) => [...prev, created])
    } catch {
      setError('Failed to create the rule.')
    } finally {
      setSaving(false)
    }
  }

  const handleToggle = async (rule: AlertRule) => {
    try {
      const updated = await alertRulesApi.update(rule.id, { enabled: !rule.enabled })
      setRules((prev) => prev.map((r) => (r.id === rule.id ? updated : r)))
    } catch {
      setError('Failed to update the rule.')
    }
  }

  const handleDelete = async (rule: AlertRule) => {
    try {
      await alertRulesApi.remove(rule.id)
      setRules((prev) => prev.filter((r) => r.id !== rule.id))
    } catch {
      setError('Failed to delete the rule.')
    }
  }

  return (
    <div className="card p-6">
      <div className="flex items-center justify-between mb-6">
        <div className="flex items-center space-x-3">
          <ShieldAlert className="w-6 h-6 text-amber-400" />
          <h3 className="text-xl font-semibold">Risk Alerts</h3>
        </div>
        <button
          type="button"
          onClick={load}
          className="text-slate-400 hover:text-white transition-colors"
          title="Refresh"
        >
          <RefreshCw className="w-4 h-4" />
        </button>
      </div>

      <p className="text-sm text-slate-400 mb-5">
        Get notified when something needs your attention. Rules are checked every few minutes;
        a triggered rule shows a pop-up and respects a per-rule cooldown so you are not spammed.
      </p>

      {error && (
        <div className="flex items-center space-x-2 text-sm text-red-400 mb-4">
          <AlertCircle className="w-4 h-4" />
          <span>{error}</span>
        </div>
      )}

      {/* New rule form */}
      <div className="rounded-lg border border-slate-700 p-4 mb-6">
        <p className="text-sm font-medium text-white mb-3">Add a rule</p>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <label className="text-xs text-slate-400">
            Condition
            <select
              value={newType}
              onChange={(e) => onTypeChange(e.target.value as AlertRuleType)}
              className="input mt-1 w-full"
            >
              {RULE_TYPES.map((t) => (
                <option key={t} value={t}>{RULE_TYPE_META[t].label}</option>
              ))}
            </select>
          </label>

          <label className="text-xs text-slate-400">
            Threshold ({RULE_TYPE_META[newType].unit})
            <input
              type="number"
              min={0}
              step="any"
              value={newThreshold}
              onChange={(e) => setNewThreshold(parseFloat(e.target.value))}
              className="input mt-1 w-full"
            />
          </label>

          <label className="text-xs text-slate-400">
            Account
            <select
              value={newAccountId}
              onChange={(e) => setNewAccountId(e.target.value === '' ? '' : Number(e.target.value))}
              className="input mt-1 w-full"
            >
              <option value="">All accounts</option>
              {accounts.map((a) => (
                <option key={a.id} value={a.id}>{a.name}</option>
              ))}
            </select>
          </label>

          <label className="text-xs text-slate-400">
            Cooldown (minutes)
            <input
              type="number"
              min={1}
              step={1}
              value={newCooldown}
              onChange={(e) => setNewCooldown(parseInt(e.target.value, 10) || 1)}
              className="input mt-1 w-full"
            />
          </label>
        </div>
        <p className="text-xs text-slate-500 mt-2">{RULE_TYPE_META[newType].help}</p>
        <button
          type="button"
          onClick={handleCreate}
          disabled={saving || !canWritePrefs}
          title={canWritePrefs ? undefined : 'Not available for this account'}
          className="btn-primary mt-3 inline-flex items-center space-x-2 disabled:opacity-50"
        >
          <Plus className="w-4 h-4" />
          <span>{saving ? 'Adding…' : 'Add rule'}</span>
        </button>
      </div>

      {/* Existing rules */}
      {loading ? (
        <p className="text-sm text-slate-400">Loading…</p>
      ) : rules.length === 0 ? (
        <p className="text-sm text-slate-400">No alert rules yet. Add one above.</p>
      ) : (
        <ul className="space-y-2">
          {rules.map((rule) => (
            <li
              key={rule.id}
              className="flex items-center justify-between rounded-lg border border-slate-700 px-4 py-3"
            >
              <div className="pr-4">
                <p className="text-sm font-medium text-white">
                  {RULE_TYPE_META[rule.rule_type]?.label ?? rule.rule_type}
                  {' '}
                  <span className="text-slate-400">
                    ≥ {rule.threshold} {RULE_TYPE_META[rule.rule_type]?.unit ?? ''}
                  </span>
                </p>
                <p className="text-xs text-slate-500 mt-0.5">
                  {accountName(rule.account_id)} · cooldown {rule.cooldown_minutes}m
                  {rule.last_triggered_at
                    ? ` · last fired ${new Date(rule.last_triggered_at).toLocaleString()}`
                    : ' · never fired'}
                </p>
              </div>
              <div className="flex items-center space-x-3 flex-shrink-0">
                <button
                  type="button"
                  role="switch"
                  aria-checked={rule.enabled}
                  onClick={() => handleToggle(rule)}
                  disabled={!canWritePrefs}
                  className={`relative inline-flex h-6 w-11 flex-shrink-0 items-center rounded-full transition-colors ${
                    rule.enabled ? 'bg-cyan-600' : 'bg-slate-600'
                  }`}
                  title={rule.enabled ? 'Disable' : 'Enable'}
                >
                  <span
                    className={`inline-block h-5 w-5 transform rounded-full bg-white transition-transform ${
                      rule.enabled ? 'translate-x-5' : 'translate-x-0.5'
                    }`}
                  />
                </button>
                <button
                  type="button"
                  onClick={() => handleDelete(rule)}
                  disabled={!canWritePrefs}
                  className="text-slate-400 hover:text-red-400 transition-colors"
                  title="Delete rule"
                >
                  <Trash2 className="w-4 h-4" />
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
