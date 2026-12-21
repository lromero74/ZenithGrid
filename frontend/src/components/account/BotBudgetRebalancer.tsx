/**
 * BotBudgetRebalancer
 *
 * Allows users to distribute total budget allocation across bots in each
 * quote-currency group (e.g. USDC Bots, BTC Bots) using sliders.
 * Saving writes budget_percentage directly onto each participating bot.
 *
 * Lock feature: locking a bot's slider pins its allocation; only unlocked
 * bots absorb the redistribution when another slider is moved.
 */

import { useState, useEffect, useCallback, useRef } from 'react'
import { ChevronDown, ChevronUp, AlertTriangle, Save, RefreshCw, Lock, LockOpen, Link, Link2 } from 'lucide-react'
import {
  ADAPTIVE_INTENSITIES,
  getRebalancerLedger,
  getRebalancerState,
  normalizeAdaptiveIntensity,
  saveRebalancerGroup,
  type AdaptiveIntensity,
  type RebalancerCurrencyGroup,
  type RebalancerBot,
} from '../../services/botRebalancerApi'
import { fetchGroupRelationships } from './dealExchange'
import { DealExchangeAuditPanel } from './DealExchangeAuditPanel'
import { DealExchangeBotLines, DealExchangeToggle } from './DealExchangeBotLines'

const ADAPTIVE_INTENSITY_HINTS: Record<AdaptiveIntensity, string> = {
  light: 'Gentle: borrowers ask one deal per pass, lenders keep a two-deal reserve.',
  medium: 'Balanced: borrowers ask one deal per pass, lenders keep a one-deal reserve.',
  heavy: 'Aggressive: borrowers ask two deals per pass, lenders keep a one-deal reserve.',
}
import { useNotifications } from '../../contexts/NotificationContext'
import { proportionalFill, redistributeSlots } from './rebalancerMath'
import { useConfirm } from '../../contexts/ConfirmContext'
import { usePermission } from '../../hooks/usePermission'

interface BotBudgetRebalancerProps {
  accountId: number
  botsRevision?: string
}

interface BotSlotState {
  bot_id: number
  enabled: boolean
  target_pct: number
  locked: boolean
  bound: boolean
}

interface GroupState {
  base_currency: string
  max_total_pct: number
  overweight_tolerance_pct: number
  enabled: boolean
  adaptiveEnabled: boolean
  // Deal exchange: toggle staged here, carried in the save payload (step 1f).
  dealExchangeEnabled: boolean
  adaptiveIntensity: AdaptiveIntensity
  bots: RebalancerBot[]
  slots: BotSlotState[]
  expanded: boolean
  saving: boolean
  // Raw string drafts while user is typing — avoids clamping fighting backspace
  maxTotalDraft: string
  toleranceDraft: string
  max_floor_pct: number
  dynamicMaxEnabled: boolean
  dynamicMaxSuggestOnly: boolean
  effectiveMaxPct: number | null
  stress: number | null
  calmStreak: number
  dynamicMaxState: string | null
  floorDraft: string
}

// A live-vs-target gap worth showing (percentage points).
const LIVE_DELTA_THRESHOLD = 0.05

// Soft-block v1.1 hover copy (exact, gentle). The adjusted sizes shown are
// mirrored from the server's effective weights — never re-derived here.
const SOFT_BLOCK_REDISTRIBUTION_COPY =
  'Blocked pairs sit out, so the rest run a little hotter while blocks are active. ' +
  'Turn soft-block off (or let coins earn their way out) to restore prior sizes.'

function liveDelta(bot: RebalancerBot, slot: BotSlotState): number {
  if (!slot.enabled) return 0
  return bot.budget_percentage - slot.target_pct
}

function buildSlots(group: RebalancerCurrencyGroup): BotSlotState[] {
  return group.bots.map((b) => ({
    bot_id: b.id,
    enabled: b.bot_rebalancer_enabled,
    target_pct: b.bot_rebalancer_target_pct,
    locked: false,
    bound: false,
  }))
}

/** Percent of a group's max, safe at a zero ceiling (M7): a group
 *  with max_total_pct 0 has no scale — bars/markers render at 0,
 *  never Infinity/NaN. */
function pctOfMax(value: number, max: number): number {
  return max > 0 ? (value / max) * 100 : 0
}

function totalEnabled(slots: BotSlotState[]): number {
  return slots.filter((s) => s.enabled).reduce((sum, s) => sum + s.target_pct, 0)
}

export function BotBudgetRebalancer({ accountId, botsRevision }: BotBudgetRebalancerProps) {
  const { addToast } = useNotifications()
  const confirm = useConfirm()
  const canWrite = usePermission('bots', 'write')
  const [groups, setGroups] = useState<GroupState[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // Open lender/borrower relationship lines per currency, replayed from
  // the group's full ledger; null = replay unavailable, lines omitted.
  // Only loaded for deal-exchange groups (unflagged: no ledger calls).
  const [relationships, setRelationships] = useState<
    Record<string, Map<number, string[]> | null>
  >({})
  const relationshipsRequested = useRef<Set<string>>(new Set())
  const fetchGeneration = useRef(0)
  const currentScope = `${accountId}:${botsRevision ?? ''}`
  const currentScopeRef = useRef(currentScope)
  currentScopeRef.current = currentScope

  const fetchState = useCallback(async () => {
    const requestScope = currentScope
    const generation = ++fetchGeneration.current
    setLoading(true)
    setError(null)
    try {
      const res = await getRebalancerState(accountId)
      if (
        generation !== fetchGeneration.current ||
        currentScopeRef.current !== requestScope
      ) return
      relationshipsRequested.current = new Set()
      setRelationships({})
      setGroups(
        res.map((g) => {
          const floor =
            typeof g.max_floor_pct === 'number' && g.max_floor_pct > 0
              ? g.max_floor_pct
              : g.max_total_pct
          return {
            base_currency: g.base_currency,
            max_total_pct: g.max_total_pct,
            overweight_tolerance_pct: g.overweight_tolerance_pct,
            enabled: g.enabled,
            adaptiveEnabled: g.adaptive_enabled ?? false,
            dealExchangeEnabled: g.deal_exchange_enabled ?? false,
            adaptiveIntensity: normalizeAdaptiveIntensity(g.adaptive_intensity),
            bots: g.bots,
            slots: buildSlots(g),
            expanded: false,
            saving: false,
            maxTotalDraft: String(g.max_total_pct),
            toleranceDraft: String(g.overweight_tolerance_pct),
            max_floor_pct: floor,
            dynamicMaxEnabled: g.dynamic_max_enabled ?? false,
            dynamicMaxSuggestOnly: g.dynamic_max_suggest_only ?? true,
            effectiveMaxPct:
              typeof g.effective_max_pct === 'number' ? g.effective_max_pct : null,
            stress: typeof g.stress === 'number' ? g.stress : null,
            calmStreak: typeof g.calm_streak === 'number' ? g.calm_streak : 0,
            dynamicMaxState: typeof g.dynamic_max_state === 'string' ? g.dynamic_max_state : null,
            floorDraft: String(floor),
          }
        })
      )
    } catch (err) {
      if (
        generation !== fetchGeneration.current ||
        currentScopeRef.current !== requestScope
      ) return
      setError('Failed to load rebalancer state.')
      console.error(err)
    } finally {
      if (
        generation === fetchGeneration.current &&
        currentScopeRef.current === requestScope
      ) {
        setLoading(false)
      }
    }
  }, [accountId, currentScope])

  useEffect(() => {
    fetchState()
  }, [botsRevision, fetchState])

  const loadRelationships = useCallback(
    async (currency: string, bots: RebalancerBot[]) => {
      if (relationshipsRequested.current.has(currency)) return
      relationshipsRequested.current.add(currency)
      const scope = currentScope
      const nameOf = (botId: number) =>
        bots.find((b) => b.id === botId)?.name ?? `Bot #${botId}`
      try {
        const lines = await fetchGroupRelationships(
          (limit, offset) => getRebalancerLedger(accountId, limit, offset),
          currency,
          nameOf
        )
        if (currentScopeRef.current !== scope) return
        setRelationships((prev) => ({ ...prev, [currency]: lines }))
      } catch (err) {
        if (currentScopeRef.current !== scope) return
        console.error(err)
        relationshipsRequested.current.delete(currency)
        setRelationships((prev) => ({ ...prev, [currency]: null }))
      }
    },
    [accountId, currentScope]
  )

  function toggleExpand(idx: number) {
    const group = groups[idx]
    setGroups((prev) =>
      prev.map((g, i) => (i === idx ? { ...g, expanded: !g.expanded } : g))
    )
    if (group && !group.expanded && group.dealExchangeEnabled) {
      void loadRelationships(group.base_currency, group.bots)
    }
  }

  function updateDraft(idx: number, field: 'maxTotalDraft' | 'toleranceDraft' | 'floorDraft', raw: string) {
    setGroups((prev) =>
      prev.map((g, i) => (i === idx ? { ...g, [field]: raw } : g))
    )
  }

  function commitDraft(idx: number, field: 'maxTotalDraft' | 'toleranceDraft' | 'floorDraft') {
    const before = groups[idx]
    setGroups((prev) =>
      prev.map((g, i) => {
        if (i !== idx) return g
        if (field === 'maxTotalDraft') {
          const v = Math.min(300, Math.max(1, parseFloat(g.maxTotalDraft) || 100))
          // The floor can never sit above the ceiling — pull it down with it.
          const floor = Math.min(g.max_floor_pct, v)
          return { ...g, max_total_pct: v, maxTotalDraft: String(v), max_floor_pct: floor, floorDraft: String(floor) }
        } else if (field === 'floorDraft') {
          const v = Math.min(g.max_total_pct, Math.min(300, Math.max(1, parseFloat(g.floorDraft) || g.max_total_pct)))
          return { ...g, max_floor_pct: v, floorDraft: String(v) }
        } else {
          const v = Math.min(50, Math.max(0, parseFloat(g.toleranceDraft) || 5))
          return { ...g, overweight_tolerance_pct: v, toleranceDraft: String(v) }
        }
      })
    )
    // After a ceiling change, offer to rescale sliders proportionally. The
    // ceiling alone never moves sliders (by design), so without this prompt a
    // raised max silently does nothing until every slider is dragged by hand.
    if (field === 'maxTotalDraft' && before) {
      const v = Math.min(300, Math.max(1, parseFloat(before.maxTotalDraft) || 100))
      if (v !== before.max_total_pct) {
        const filled = proportionalFill(before.slots, v)
        const changed = filled.some((s, i) => s.target_pct !== before.slots[i].target_pct)
        if (changed) {
          const saveScope = currentScope
          const verb = v > before.max_total_pct ? 'fill' : 'fit into'
          void Promise.resolve(confirm({
            title: 'Redistribute sliders?',
            message: `Ceiling changed ${before.max_total_pct}% → ${v}%. Scale sliders proportionally to ${verb} ${v}%? (Locked bots keep their values. Nothing is saved until you press Save.)`,
            confirmLabel: 'Redistribute',
            variant: 'default',
          })).then((ok) => {
            if (!ok || currentScopeRef.current !== saveScope) return
            setGroups((prev) => prev.map((g, i) => (i === idx ? { ...g, slots: filled } : g)))
          })
        }
      }
    }
  }

  function toggleBotEnabled(groupIdx: number, botId: number) {
    setGroups((prev) =>
      prev.map((g, i) => {
        if (i !== groupIdx) return g
        return {
          ...g,
          slots: g.slots.map((s) =>
            s.bot_id === botId ? { ...s, enabled: !s.enabled, locked: false, bound: false } : s
          ),
        }
      })
    )
  }

  function toggleBotLocked(groupIdx: number, botId: number) {
    setGroups((prev) =>
      prev.map((g, i) => {
        if (i !== groupIdx) return g
        return {
          ...g,
          slots: g.slots.map((s) =>
            s.bot_id === botId ? { ...s, locked: !s.locked, bound: false } : s
          ),
        }
      })
    )
  }

  function toggleAdaptive(groupIdx: number) {
    if (!canWrite) return
    setGroups((prev) =>
      prev.map((g, i) => {
        if (i !== groupIdx) return g
        return { ...g, adaptiveEnabled: !g.adaptiveEnabled }
      })
    )
  }

  function toggleDealExchange(groupIdx: number) {
    if (!canWrite) return
    setGroups((prev) => prev.map((g, i) => (i === groupIdx ? { ...g, dealExchangeEnabled: !g.dealExchangeEnabled } : g)))
  }

  function setAdaptiveIntensity(groupIdx: number, intensity: AdaptiveIntensity) {
    if (!canWrite) return
    setGroups((prev) =>
      prev.map((g, i) => {
        if (i !== groupIdx) return g
        return { ...g, adaptiveIntensity: intensity }
      })
    )
  }

  async function toggleDynamicMax(groupIdx: number) {
    if (!canWrite) return
    const g = groups[groupIdx]
    if (!g) return
    // Turning enforcement ON (enabling while not in suggest-only preview)
    // lets the rebalancer move live bot budgets — confirm the money at stake.
    if (!g.dynamicMaxEnabled && !g.dynamicMaxSuggestOnly) {
      const ok = await confirm({
        title: 'Enforce dynamic max?',
        message: `This lets the rebalancer automatically scale ${g.base_currency} bot budgets between the ${g.max_floor_pct}% floor and the ${g.max_total_pct}% ceiling when safety-order depth rises. This moves real money on the next monitor cycle. Nothing is saved until you press Save.`,
        confirmLabel: 'Enforce',
        variant: 'danger',
      })
      if (!ok) return
    }
    setGroups((prev) =>
      prev.map((grp, i) => {
        if (i !== groupIdx) return grp
        return { ...grp, dynamicMaxEnabled: !grp.dynamicMaxEnabled }
      })
    )
  }

  async function toggleDynamicMaxSuggestOnly(groupIdx: number) {
    if (!canWrite) return
    const g = groups[groupIdx]
    if (!g) return
    // Turning enforcement ON (leaving suggest-only preview) lets the
    // rebalancer move live bot budgets — confirm the money at stake.
    if (g.dynamicMaxSuggestOnly && g.dynamicMaxEnabled) {
      const ok = await confirm({
        title: 'Enforce dynamic max?',
        message: `This stops previewing and lets the rebalancer automatically scale ${g.base_currency} bot budgets between the ${g.max_floor_pct}% floor and the ${g.max_total_pct}% ceiling when safety-order depth rises. This moves real money on the next monitor cycle. Nothing is saved until you press Save.`,
        confirmLabel: 'Enforce',
        variant: 'danger',
      })
      if (!ok) return
    }
    setGroups((prev) =>
      prev.map((grp, i) => {
        if (i !== groupIdx) return grp
        return { ...grp, dynamicMaxSuggestOnly: !grp.dynamicMaxSuggestOnly }
      })
    )
  }

  function toggleBotBound(groupIdx: number, botId: number) {
    setGroups((prev) =>
      prev.map((g, i) => {
        if (i !== groupIdx) return g
        return {
          ...g,
          slots: g.slots.map((s) =>
            s.bot_id === botId ? { ...s, bound: !s.bound, locked: false } : s
          ),
        }
      })
    )
  }

  function linkAllSliders(groupIdx: number) {
    setGroups((prev) =>
      prev.map((g, i) => {
        if (i !== groupIdx) return g
        
        // Get all enabled bots in this group
        const enabledBots = g.slots.filter(s => s.enabled && !s.locked)
        
        if (enabledBots.length === 0) {
          addToast({
            type: 'error',
            title: 'No Enabled Bots',
            message: 'Please enable at least one bot before linking all sliders.',
          })
          return g
        }
        
        // Bind all enabled bots together
        const nextSlots = g.slots.map(s => {
          if (s.enabled && !s.locked) {
            return { ...s, bound: true }
          }
          return s
        })
        
        addToast({
          type: 'success',
          title: 'All Sliders Linked',
          message: `Linked ${enabledBots.length} slider${enabledBots.length > 1 ? 's' : ''} together.`,
        })
        
        return { ...g, slots: nextSlots }
      })
    )
  }

  function unlinkAllSliders(groupIdx: number) {
    setGroups((prev) =>
      prev.map((g, i) => {
        if (i !== groupIdx) return g
        
        // Unbind all enabled bots in this group
        const nextSlots = g.slots.map(s => ({
          ...s,
          bound: false,
          locked: false
        }))
        
        addToast({
          type: 'success',
          title: 'All Links Removed',
          message: `Unlinked all sliders in ${g.base_currency} group.`,
        })
        
        return { ...g, slots: nextSlots }
      })
    )
  }

  function handleSliderChange(groupIdx: number, botId: number, newValue: number) {
    setGroups((prev) =>
      prev.map((g, i) => {
        if (i !== groupIdx) return g
        const nextSlots = redistributeSlots(g.slots, g.max_total_pct, botId, newValue)
        return { ...g, slots: nextSlots }
      })
    )
  }

  async function saveGroup(groupIdx: number) {
    if (!canWrite) return
    const g = groups[groupIdx]
    const saveScope = currentScope
    const total = totalEnabled(g.slots)
    if (total > g.max_total_pct + 0.01) {
      addToast({
        type: 'error',
        title: 'Over Budget',
        message: `Total ${total.toFixed(1)}% exceeds max ${g.max_total_pct.toFixed(1)}%. Adjust sliders first.`,
      })
      return
    }

    setGroups((prev) =>
      prev.map((grp, i) => (i === groupIdx ? { ...grp, saving: true } : grp))
    )

    try {
      await saveRebalancerGroup({
        account_id: accountId,
        base_currency: g.base_currency,
        max_total_pct: g.max_total_pct,
        overweight_tolerance_pct: g.overweight_tolerance_pct,
        adaptive_enabled: g.adaptiveEnabled,
        deal_exchange_enabled: g.dealExchangeEnabled,
        adaptive_intensity: g.adaptiveIntensity,
        max_floor_pct: g.max_floor_pct,
        dynamic_max_enabled: g.dynamicMaxEnabled,
        dynamic_max_suggest_only: g.dynamicMaxSuggestOnly,
        bots: g.slots.map((s) => ({
          bot_id: s.bot_id,
          enabled: s.enabled,
          // Snap to 0.5 step on save — cleans up any legacy sub-step values from DB
          target_pct: Math.round(s.target_pct * 2) / 2,
        })),
      })
      if (currentScopeRef.current !== saveScope) return
      addToast({
        type: 'success',
        title: 'Rebalancer Saved',
        message: `${g.base_currency} rebalancer saved.`,
      })
      await fetchState()
    } catch (err: unknown) {
      if (currentScopeRef.current !== saveScope) return
      const msg =
        (err as { detail?: string })?.detail ??
        'Save failed.'
      addToast({ type: 'error', title: 'Save Failed', message: msg })
    } finally {
      if (currentScopeRef.current === saveScope) {
        setGroups((prev) =>
          prev.map((grp, i) => (i === groupIdx ? { ...grp, saving: false } : grp))
        )
      }
    }
  }

  if (loading) {
    return (
      <div className="mt-6 p-4 bg-slate-800 rounded-lg border border-slate-700">
        <div className="flex items-center gap-2 text-slate-400">
          <RefreshCw className="w-4 h-4 animate-spin" />
          <span className="text-sm">Loading Bot Budget Rebalancer…</span>
        </div>
      </div>
    )
  }

  if (error) {
    return (
      <div className="mt-6 p-4 bg-red-900/20 rounded-lg border border-red-700/50">
        <div className="flex items-center gap-2 text-red-400">
          <AlertTriangle className="w-4 h-4" />
          <span className="text-sm">{error}</span>
        </div>
      </div>
    )
  }

  if (groups.length === 0) {
    return null
  }

  return (
    <div className="mt-6">
      <div className="flex items-center justify-between mb-3">
        <h2 className="text-base font-semibold text-white flex items-center gap-2">
          <Lock className="w-4 h-4 text-emerald-400" />
          Bot Budget Rebalancer
        </h2>
        <button
          onClick={fetchState}
          className="text-slate-400 hover:text-white transition-colors"
          title="Refresh"
        >
          <RefreshCw className="w-4 h-4" />
        </button>
      </div>
      <p className="text-xs text-slate-400 mb-4">
        Distribute budget allocation across bots per currency group. Saving writes{' '}
        <span className="text-emerald-300">Budget %</span> directly to each participating bot.
      </p>

      <div className="space-y-3">
        {groups.map((group, groupIdx) => {
          const total = totalEnabled(group.slots)
          const overBudget = total > group.max_total_pct + 0.01
          const nearLimit = !overBudget && total > group.max_total_pct * 0.9
          const hasOverweight = group.bots.some((b) => b.rebalancer_bot_overweight)
          const hasActiveWithPositions = group.bots.some(
            (b) => b.is_active && b.open_positions_count > 0 &&
              group.slots.find((s) => s.bot_id === b.id)?.enabled
          )
          const anyLocked = group.slots.some((s) => s.enabled && s.locked)
          const anyBound = group.slots.some((s) => s.enabled && s.bound)
          const adaptiveLive = group.adaptiveEnabled && group.bots.some((b) => {
            const slot = group.slots.find((s) => s.bot_id === b.id)
            return slot !== undefined && Math.abs(liveDelta(b, slot)) >= LIVE_DELTA_THRESHOLD
          })

          return (
            <div
              key={group.base_currency}
              className="bg-slate-800 rounded-lg border border-slate-700 overflow-hidden"
            >
              {/* Group header */}
              <div
                role="button"
                tabIndex={0}
                className="w-full flex items-center justify-between px-4 py-3 hover:bg-slate-700/50 transition-colors"
                onClick={() => toggleExpand(groupIdx)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' || event.key === ' ') {
                    event.preventDefault()
                    toggleExpand(groupIdx)
                  }
                }}
              >
                <div className="flex items-center gap-3">
                  <span className="font-medium text-white">
                    {group.base_currency} Bots
                  </span>
                  <span className="text-xs text-slate-400">
                    {group.bots.length} bot{group.bots.length !== 1 ? 's' : ''}
                  </span>
                  {hasOverweight && (
                    <span className="text-xs px-2 py-0.5 rounded-full bg-amber-900/40 text-amber-400 border border-amber-700/50">
                      Overweight
                    </span>
                  )}
                  {anyLocked && (
                    <span className="text-xs px-2 py-0.5 rounded-full bg-blue-900/40 text-blue-400 border border-blue-700/50">
                      Pinned
                    </span>
                  )}
                  {anyBound && (
                    <span className="text-xs px-2 py-0.5 rounded-full bg-indigo-900/40 text-indigo-400 border border-indigo-700/50">
                      Bound
                    </span>
                  )}
                  {group.adaptiveEnabled && (
                    <span
                      className={`text-xs px-2 py-0.5 rounded-full border ${
                        adaptiveLive
                          ? 'bg-emerald-900/40 text-emerald-300 border-emerald-700/50'
                          : 'bg-slate-700/60 text-slate-400 border-slate-600/60'
                      }`}
                      title={
                        adaptiveLive
                          ? 'Adaptive is moving budget between bots right now'
                          : 'Adaptive is on but every bot sits at its target'
                      }
                    >
                      Adaptive{adaptiveLive ? ' • live' : ''}
                    </span>
                  )}
                  {group.dealExchangeEnabled && (
                    <span
                      className="text-xs px-2 py-0.5 rounded-full bg-emerald-900/40 text-emerald-300 border border-emerald-700/50"
                      title="Deal exchange is on for this group: bots borrow and lend deal slots, percentages follow the slots. The exchange never edits configured % or max deals."
                    >
                      Deal exchange
                    </span>
                  )}
                </div>

                <div className="flex items-center gap-3">
                  <span
                    className={`text-sm font-mono ${
                      overBudget
                        ? 'text-red-400'
                        : nearLimit
                        ? 'text-amber-400'
                        : 'text-emerald-400'
                    }`}>
                    {total.toFixed(1)}% / {group.max_total_pct.toFixed(0)}%
                  </span>
                  
                  {/* Link all/unlink all buttons */}
                  <div className="flex items-center gap-2">
                    <button
                      onClick={(e) => {
                        e.stopPropagation()
                        linkAllSliders(groupIdx)
                      }}
                      title={anyBound ? 'Click to unbind all sliders' : 'Link all enabled sliders together'}
                      className={`p-1 rounded transition-colors ${
                        anyBound
                          ? 'text-indigo-400 hover:text-indigo-300'
                          : 'text-slate-500 hover:text-slate-300'
                      }`}
                    >
                      {anyBound ? (
                        <Link className="w-3.5 h-3.5" />
                      ) : (
                        <Link2 className="w-3.5 h-3.5 opacity-60" />
                      )}
                    </button>
                    
                    <span className="text-slate-500 text-xs">|</span>
                    
                    <button
                      onClick={(e) => {
                        e.stopPropagation()
                        unlinkAllSliders(groupIdx)
                      }}
                      title="Unlink all sliders in this group"
                      className="p-1 rounded transition-colors text-slate-500 hover:text-slate-300"
                    >
                      <Link2 className="w-3.5 h-3.5" />
                    </button>
                  </div>
                  
                  {group.expanded ? (
                    <ChevronUp className="w-4 h-4 text-slate-400" />
                  ) : (
                    <ChevronDown className="w-4 h-4 text-slate-400" />
                  )}
                </div>
              </div>

              {group.expanded && (
                <div className="px-4 pb-4 border-t border-slate-700 pt-4 space-y-4">
                  {/* Allocation bar */}
                  <div>
                    <div className="flex justify-between text-xs text-slate-400 mb-1">
                      <span>Total allocated</span>
                      <span
                        className={
                          overBudget ? 'text-red-400' : nearLimit ? 'text-amber-400' : ''
                        }
                      >
                        {total.toFixed(1)}% / {group.max_total_pct.toFixed(0)}%
                      </span>
                    </div>
                    <div className="h-2 rounded-full bg-slate-700 overflow-hidden">
                      <div
                        className={`h-full rounded-full transition-all ${
                          overBudget
                            ? 'bg-red-500'
                            : nearLimit
                            ? 'bg-amber-500'
                            : 'bg-emerald-500'
                        }`}
                        style={{
                          width: `${Math.min(100, pctOfMax(total, group.max_total_pct))}%`,
                        }}
                      />
                    </div>
                  </div>

                  {/* Read-only for users without bots:write (e.g. demo/Observers); server enforces too */}
                  {!canWrite && (
                    <p className="text-xs text-slate-400">
                      View only: your account cannot change allocation settings.
                    </p>
                  )}
                  <fieldset disabled={!canWrite} className="contents">
                  {/* Warning: live bots with open positions */}
                  {hasActiveWithPositions && (
                    <div className="flex items-start gap-2 p-3 rounded bg-amber-900/20 border border-amber-700/30">
                      <AlertTriangle className="w-4 h-4 text-amber-400 mt-0.5 shrink-0" />
                      <p className="text-xs text-amber-300">
                        One or more active bots have open positions. Saving will update{' '}
                        <strong>Budget %</strong> live — changes take effect on the next monitor
                        cycle.
                      </p>
                    </div>
                  )}

                  {/* Group settings */}
                  <div className="grid grid-cols-2 gap-4">
                    <div>
                      <label className="block text-xs font-medium text-slate-300 mb-1">
                        Max Total Allocation (%)
                      </label>
                      <input
                        type="number"
                        min={1}
                        max={300}
                        step={1}
                        value={group.maxTotalDraft}
                        onChange={(e) => updateDraft(groupIdx, 'maxTotalDraft', e.target.value)}
                        onBlur={() => commitDraft(groupIdx, 'maxTotalDraft')}
                        className="w-full rounded border border-slate-600 bg-slate-700 px-2 py-1.5 text-white text-sm font-mono"
                      />
                      <p className="text-xs text-slate-500 mt-0.5">
                        1–300%. Default 100%.
                      </p>
                    </div>
                    <div>
                      <label className="block text-xs font-medium text-slate-300 mb-1">
                        Overweight Tolerance (%)
                      </label>
                      <input
                        type="number"
                        min={0}
                        max={50}
                        step={0.5}
                        value={group.toleranceDraft}
                        onChange={(e) => updateDraft(groupIdx, 'toleranceDraft', e.target.value)}
                        onBlur={() => commitDraft(groupIdx, 'toleranceDraft')}
                        className="w-full rounded border border-slate-600 bg-slate-700 px-2 py-1.5 text-white text-sm font-mono"
                      />
                      <p className="text-xs text-slate-500 mt-0.5">
                        Gate fires when actual exceeds target + this value.
                      </p>
                    </div>
                  </div>

                  {/* Adaptive mode */}
                  <div className="flex items-center gap-3 rounded border border-slate-600/50 bg-slate-700/30 px-3 py-2.5">
                    <button
                      role="switch"
                      aria-checked={group.adaptiveEnabled}
                      aria-label={`Adaptive allocation for ${group.base_currency} group`}
                      onClick={() => toggleAdaptive(groupIdx)}
                      className={`relative h-5 w-9 shrink-0 rounded-full transition-colors ${
                        group.adaptiveEnabled ? 'bg-emerald-600' : 'bg-slate-600'
                      }`}
                    >
                      <span
                        className={`absolute top-0.5 h-4 w-4 rounded-full bg-white transition-all ${
                          group.adaptiveEnabled ? 'left-[18px]' : 'left-0.5'
                        }`}
                      />
                    </button>
                    <div className="min-w-0">
                      <p className="text-xs font-medium text-slate-200">
                        Adaptive allocation
                      </p>
                      <p className="text-xs text-slate-500">
                        Lend idle bots&apos; unused share to full bots as a temporary
                        soft-ceiling bump. Reverses automatically — totals stay under
                        Max Total Allocation.
                      </p>
                    </div>
                  </div>

                  {/* Lend strength: how hard idle share is lent each pass */}
                  {group.adaptiveEnabled && (
                    <div
                      className="flex items-center gap-1.5 px-1"
                      role="group"
                      aria-label={`Lend strength for ${group.base_currency} group`}
                    >
                      <span className="text-xs text-slate-500">Strength</span>
                      {ADAPTIVE_INTENSITIES.map((level) => (
                        <button
                          key={level}
                          type="button"
                          aria-pressed={group.adaptiveIntensity === level}
                          title={ADAPTIVE_INTENSITY_HINTS[level]}
                          onClick={() => setAdaptiveIntensity(groupIdx, level)}
                          className={`text-xs px-2.5 py-1 rounded-full border transition-colors ${
                            group.adaptiveIntensity === level
                              ? 'bg-emerald-900/40 text-emerald-300 border-emerald-700/50'
                              : 'bg-slate-700/60 text-slate-400 border-slate-600/60 hover:text-slate-200'
                          }`}
                        >
                          {level.charAt(0).toUpperCase() + level.slice(1)}
                        </button>
                      ))}
                    </div>
                  )}

                  {/* Dynamic max */}
                  <div className="flex items-center gap-3 rounded border border-slate-600/50 bg-slate-700/30 px-3 py-2.5">
                    <button
                      role="switch"
                      aria-checked={group.dynamicMaxEnabled}
                      aria-label={`Dynamic max for ${group.base_currency} group`}
                      onClick={() => void toggleDynamicMax(groupIdx)}
                      className={`relative h-5 w-9 shrink-0 rounded-full transition-colors ${
                        group.dynamicMaxEnabled ? 'bg-emerald-600' : 'bg-slate-600'
                      }`}
                    >
                      <span
                        className={`absolute top-0.5 h-4 w-4 rounded-full bg-white transition-all ${
                          group.dynamicMaxEnabled ? 'left-[18px]' : 'left-0.5'
                        }`}
                      />
                    </button>
                    <div className="min-w-0">
                      <p className="text-xs font-medium text-slate-200">
                        Dynamic max
                      </p>
                      <p className="text-xs text-slate-500">
                        Tighten the ceiling toward the floor when safety-order depth
                        rises. Suggest-only previews without moving budgets.
                      </p>
                    </div>
                  </div>

                  {group.dynamicMaxEnabled && (
                    <div className="space-y-3 rounded border border-slate-600/50 bg-slate-700/30 px-3 py-2.5">
                      <p className="text-xs text-slate-400">
                        Dynamic max {group.effectiveMaxPct !== null ? `${group.effectiveMaxPct.toFixed(1)}%` : '—'} of {group.max_total_pct.toFixed(0)}% ceiling · stress {group.stress !== null ? group.stress.toFixed(2) : '—'} · {group.dynamicMaxState ?? '—'} · calm streak {group.calmStreak}
                        {group.dynamicMaxSuggestOnly && (
                          <span className="ml-1 px-1.5 py-0.5 rounded bg-slate-700 text-slate-300 border border-slate-600/60">
                            suggest-only
                          </span>
                        )}
                      </p>
                      <div>
                        <label className="block text-xs font-medium text-slate-300 mb-1">
                          Dynamic Max Floor (%)
                        </label>
                        <input
                          type="number"
                          min={1}
                          max={300}
                          step={1}
                          value={group.floorDraft}
                          onChange={(e) => updateDraft(groupIdx, 'floorDraft', e.target.value)}
                          onBlur={() => commitDraft(groupIdx, 'floorDraft')}
                          className="w-full rounded border border-slate-600 bg-slate-700 px-2 py-1.5 text-white text-sm font-mono"
                        />
                        <p className="text-xs text-slate-500 mt-0.5">
                          1–300%, at most the ceiling.
                        </p>
                      </div>
                      <div className="flex items-center gap-3">
                        <button
                          role="switch"
                          aria-checked={group.dynamicMaxSuggestOnly}
                          aria-label={`Suggest-only preview for ${group.base_currency} group`}
                          onClick={() => void toggleDynamicMaxSuggestOnly(groupIdx)}
                          className={`relative h-5 w-9 shrink-0 rounded-full transition-colors ${
                            group.dynamicMaxSuggestOnly ? 'bg-emerald-600' : 'bg-slate-600'
                          }`}
                        >
                          <span
                            className={`absolute top-0.5 h-4 w-4 rounded-full bg-white transition-all ${
                              group.dynamicMaxSuggestOnly ? 'left-[18px]' : 'left-0.5'
                            }`}
                          />
                        </button>
                        <div className="min-w-0">
                          <p className="text-xs font-medium text-slate-200">
                            Suggest-only preview
                          </p>
                          <p className="text-xs text-slate-500">
                            Off means the rebalancer enforces the dynamic max on live budgets.
                          </p>
                        </div>
                      </div>
                    </div>
                  )}

                  <DealExchangeToggle enabled={group.dealExchangeEnabled} baseCurrency={group.base_currency} onToggle={() => toggleDealExchange(groupIdx)} />

                  {/* Per-bot rows */}
                  <div className="space-y-3">
                    {group.bots.map((bot) => {
                      const slot = group.slots.find((s) => s.bot_id === bot.id)
                      if (!slot) return null
                      const delta = group.adaptiveEnabled ? liveDelta(bot, slot) : 0
                      // Deal-exchange groups are slot-first (§9): the
                      // headline % is the server-derived effective % and
                      // the adaptive live tick does not apply (the two
                      // engines never co-own a group).
                      const dxEffectivePct =
                        group.dealExchangeEnabled &&
                        typeof bot.deal_exchange_effective_pct === 'number'
                          ? bot.deal_exchange_effective_pct
                          : null
                      const showLive =
                        !group.dealExchangeEnabled &&
                        Math.abs(delta) >= LIVE_DELTA_THRESHOLD
                      // Server-mirrored effective size (soft-block v1.1). Shown
                      // only when it differs from the slider target; the UI
                      // performs no redistribution math of its own.
                      const effectivePct =
                        typeof bot.effective_pct === 'number' ? bot.effective_pct : null
                      const showEffective =
                        slot.enabled &&
                        effectivePct !== null &&
                        Math.abs(effectivePct - slot.target_pct) >= LIVE_DELTA_THRESHOLD
                      const livePct = bot.budget_percentage
                      // Slider tick marker: the exchange effective % for
                      // flagged groups, the adaptive live % otherwise.
                      const markerPct = group.dealExchangeEnabled
                        ? dxEffectivePct
                        : showLive
                        ? livePct
                        : null
                      const markerLeft =
                        markerPct !== null
                          ? Math.min(
                              100,
                              Math.max(0, pctOfMax(markerPct, group.max_total_pct))
                            )
                          : 0
                      return (
                        <div
                          key={bot.id}
                          className={`flex flex-col gap-1.5 p-3 rounded border transition-colors ${
                            slot.locked
                              ? 'bg-blue-900/10 border-blue-700/40'
                              : slot.bound
                              ? 'bg-indigo-900/10 border-indigo-700/40'
                              : 'bg-slate-700/50 border-slate-600/50'
                          }`}
                        >
                          <div className="flex items-center justify-between gap-2">
                            <div className="flex items-center gap-2 min-w-0">
                              <input
                                type="checkbox"
                                checked={slot.enabled}
                                onChange={() => toggleBotEnabled(groupIdx, bot.id)}
                                className="rounded border-slate-500 shrink-0"
                              />
                              <span className="text-sm font-medium text-white truncate">
                                {bot.name}
                              </span>
                              {bot.is_active ? (
                                <span className="text-xs px-1.5 py-0.5 rounded bg-emerald-900/40 text-emerald-400 border border-emerald-700/40 shrink-0">
                                  Active
                                </span>
                              ) : (
                                <span className="text-xs px-1.5 py-0.5 rounded bg-slate-700 text-slate-400 shrink-0">
                                  Stopped
                                </span>
                              )}
                              {bot.rebalancer_bot_overweight && (
                                <span className="text-xs px-1.5 py-0.5 rounded bg-amber-900/40 text-amber-400 border border-amber-700/40 shrink-0">
                                  ⚠ Overweight
                                </span>
                              )}
                              {bot.open_positions_count > 0 && (
                                <span className="text-xs text-slate-400 shrink-0">
                                  {bot.open_positions_count} open
                                </span>
                              )}
                            </div>
                            <span className="flex items-center gap-1.5 shrink-0">
                              {showLive && (
                                <span
                                  className={`text-xs px-1.5 py-0.5 rounded border font-mono ${
                                    delta > 0
                                      ? 'bg-emerald-900/40 text-emerald-300 border-emerald-700/40'
                                      : 'bg-slate-700 text-slate-300 border-slate-600/60'
                                  }`}
                                  title={
                                    delta > 0
                                      ? 'Adaptive boost: idle bots lent this bot extra budget'
                                      : 'Adaptive lent: this bot gave unused budget to a full bot'
                                  }
                                >
                                  {delta > 0 ? `+${delta.toFixed(1)}` : `−${Math.abs(delta).toFixed(1)}`}
                                </span>
                              )}
                              <span
                                className={`text-sm font-mono ${
                                  slot.enabled ? 'text-emerald-400' : 'text-slate-500'
                                }`}
                                title={
                                  group.dealExchangeEnabled
                                    ? dxEffectivePct !== null
                                      ? `Deal-exchange effective ${dxEffectivePct.toFixed(1)}% (configured ${slot.target_pct.toFixed(1)}%)`
                                      : 'Deal-exchange effective % not computable'
                                    : showLive
                                    ? `Live ${livePct.toFixed(1)}% (target ${slot.target_pct.toFixed(1)}%)`
                                    : undefined
                                }
                              >
                                {group.dealExchangeEnabled
                                  ? dxEffectivePct !== null
                                    ? `${dxEffectivePct.toFixed(1)}%`
                                    : '—'
                                  : `${showLive ? livePct.toFixed(1) : slot.target_pct.toFixed(1)}%`}
                              </span>
                              {showLive && (
                                <span className="text-xs font-mono text-slate-500">
                                  tgt {slot.target_pct.toFixed(1)}
                                </span>
                              )}
                              {showEffective && effectivePct !== null && (
                                <span
                                  className="text-xs font-mono text-slate-400"
                                  title={SOFT_BLOCK_REDISTRIBUTION_COPY}
                                >
                                  runs {effectivePct.toFixed(1)}
                                </span>
                              )}
                            </span>
                          </div>
                          {group.dealExchangeEnabled && (
                            <DealExchangeBotLines
                              bot={bot}
                              targetPct={slot.target_pct}
                              relationshipLines={
                                relationships[group.base_currency]?.get(bot.id)
                              }
                            />
                          )}
                          <div className="flex items-center gap-2">
                            <div className="relative flex-1">
                              <input
                                type="range"
                                min={0}
                                max={group.max_total_pct}
                                step={0.5}
                                value={slot.target_pct}
                                disabled={!slot.enabled || slot.locked}
                                onChange={(e) =>
                                  handleSliderChange(groupIdx, bot.id, parseFloat(e.target.value))
                                }
                                className={`w-full h-1.5 rounded-full appearance-none ${
                                  !slot.enabled
                                    ? 'opacity-40 cursor-not-allowed'
                                    : slot.locked
                                    ? 'opacity-60 cursor-not-allowed accent-blue-500'
                                    : slot.bound
                                    ? 'cursor-pointer accent-indigo-500'
                                    : 'cursor-pointer accent-emerald-500'
                                }`}
                              />
                              {markerPct !== null && (
                                <span
                                  title={
                                    group.dealExchangeEnabled
                                      ? `Deal-exchange effective ${markerPct.toFixed(1)}%`
                                      : `Live allocation ${markerPct.toFixed(1)}%`
                                  }
                                  className="pointer-events-none absolute top-1/2 h-3 w-0.5 -translate-y-1/2 rounded bg-white/80"
                                  style={{ left: `${markerLeft}%` }}
                                />
                              )}
                            </div>
                            {slot.enabled && (
                              <div className="flex items-center gap-1 shrink-0">
                                <button
                                  onClick={() => toggleBotBound(groupIdx, bot.id)}
                                  title={slot.bound ? 'Bound — click to unbind' : 'Click to bind this slider with others'}
                                  className={`p-1 rounded transition-colors ${
                                    slot.bound
                                      ? 'text-indigo-400 hover:text-indigo-300'
                                      : 'text-slate-500 hover:text-slate-300'
                                  }`}
                                >
                                  {slot.bound ? (
                                    <Link className="w-3.5 h-3.5" />
                                  ) : (
                                    <Link2 className="w-3.5 h-3.5 opacity-60" />
                                  )}
                                </button>
                                <button
                                  onClick={() => toggleBotLocked(groupIdx, bot.id)}
                                  title={slot.locked ? 'Pinned — click to unpin' : 'Click to pin this allocation'}
                                  className={`p-1 rounded transition-colors ${
                                    slot.locked
                                      ? 'text-blue-400 hover:text-blue-300'
                                      : 'text-slate-500 hover:text-slate-300'
                                  }`}
                                >
                                  {slot.locked ? (
                                    <Lock className="w-3.5 h-3.5" />
                                  ) : (
                                    <LockOpen className="w-3.5 h-3.5" />
                                  )}
                                </button>
                              </div>
                            )}
                          </div>
                        </div>
                      )
                    })}
                  </div>

                  {/* Group audit panel (flagged groups only; the panel
                      fetches the ledger itself, so unflagged groups make
                      no ledger requests) */}
                  {group.dealExchangeEnabled && (
                    <DealExchangeAuditPanel
                      accountId={accountId}
                      baseCurrency={group.base_currency}
                      bots={group.bots}
                    />
                  )}

                  {/* Save button */}
                  <div className="flex justify-end pt-1">
                    <button
                      onClick={() => saveGroup(groupIdx)}
                      disabled={group.saving || overBudget}
                      className={`flex items-center gap-2 px-4 py-2 rounded font-medium text-sm transition-colors ${
                        group.saving || overBudget
                          ? 'bg-slate-600 text-slate-400 cursor-not-allowed'
                          : 'bg-emerald-600 hover:bg-emerald-700 text-white'
                      }`}
                    >
                      {group.saving ? (
                        <RefreshCw className="w-4 h-4 animate-spin" />
                      ) : (
                        <Save className="w-4 h-4" />
                      )}
                      {group.saving ? 'Saving…' : `Save ${group.base_currency} Group`}
                    </button>
                  </div>
                  </fieldset>
                </div>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}

export default BotBudgetRebalancer
