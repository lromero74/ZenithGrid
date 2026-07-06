import { useState } from 'react'
import { Zap, Gauge } from 'lucide-react'
import type { Position } from '../../../types'
import { positionsApi } from '../../../services/api'
import { useConfirm } from '../../../contexts/ConfirmContext'
import { useNotifications } from '../../../contexts/NotificationContext'
import { useQueryClient } from '@tanstack/react-query'

const POST_ONLY = 'post_only_limit'
const MARKET = 'market'

/**
 * Per-deal execution-mode switch: flip a single deal between Market (taker,
 * immediate) and Post-Only limit (maker, ~0.60% guaranteed, passive fills).
 * Confirms before changing live-trading behavior. A null override shows as
 * "Market" (the bot default) but the toggle always writes an explicit mode.
 */
export function ExecutionModeToggle({ position }: { position: Position }) {
  const confirm = useConfirm()
  const { addToast } = useNotifications()
  const queryClient = useQueryClient()
  const [busy, setBusy] = useState(false)

  const isPostOnly = position.execution_override === POST_ONLY
  const target = isPostOnly ? MARKET : POST_ONLY

  const handleClick = async () => {
    if (busy) return
    const toPostOnly = target === POST_ONLY
    const ok = await confirm({
      title: toPostOnly ? 'Switch to Post-Only?' : 'Switch to Market?',
      message: toPostOnly
        ? 'This deal will place maker-only limit orders (guaranteed ~0.60% fee, passive fills). '
          + 'Any resting order is re-placed passively; fills may be slower and are not guaranteed immediately.'
        : 'This deal will place market orders (taker, ~1.20% fee, immediate fill). '
          + 'Any resting post-only order will be canceled.',
      variant: toPostOnly ? 'default' : 'danger',
      confirmLabel: toPostOnly ? 'Use Post-Only' : 'Use Market',
    })
    if (!ok) return
    setBusy(true)
    try {
      await positionsApi.setExecutionMode(position.id, target)
      await queryClient.invalidateQueries({ queryKey: ['positions'] })
      addToast({
        type: 'success',
        title: 'Execution mode changed',
        message: `Deal #${position.user_deal_number ?? position.id} → ${toPostOnly ? 'Post-Only' : 'Market'}`,
      })
    } catch {
      addToast({ type: 'error', title: 'Error', message: 'Failed to change execution mode' })
    } finally {
      setBusy(false)
    }
  }

  return (
    <button
      type="button"
      onClick={handleClick}
      disabled={busy}
      title={isPostOnly
        ? 'Post-Only (maker ~0.60%). Click to switch this deal to Market.'
        : 'Market (taker ~1.20%). Click to switch this deal to Post-Only maker.'}
      className={`inline-flex items-center gap-1 px-2 py-0.5 rounded text-xs font-medium border transition-colors
        ${isPostOnly
          ? 'bg-green-900/40 border-green-700 text-green-300 hover:bg-green-900/60'
          : 'bg-slate-800 border-slate-600 text-slate-300 hover:bg-slate-700'}
        ${busy ? 'opacity-50 cursor-wait' : ''}`}
    >
      {isPostOnly ? <Zap className="w-3 h-3" /> : <Gauge className="w-3 h-3" />}
      {isPostOnly ? 'Post-Only' : 'Market'}
    </button>
  )
}
