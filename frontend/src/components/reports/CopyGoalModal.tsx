import { useEffect, useState } from 'react'
import { ArrowRightLeft, Calendar, Link2 } from 'lucide-react'
import type { Account } from '../../contexts/AccountContext'
import type { ReportGoal, ReportSchedule } from '../../types'
import { ModalClose } from '../shared/ModalClose'

interface CopyGoalModalProps {
  goal: ReportGoal | null
  targetAccount: Account | null
  targetAccounts: Account[]
  relatedSchedules: ReportSchedule[]
  isSubmitting: boolean
  onClose: () => void
  onSelectTarget: (account: Account) => void
  onConfirm: (
    targetAccount: Account,
    scheduleIds: number[],
    linkMode: boolean,
    linkScheduleIds: number[],
    acknowledgeLiveRisk: boolean,
  ) => void
}

export function CopyGoalModal({
  goal,
  targetAccount,
  targetAccounts,
  relatedSchedules,
  isSubmitting,
  onClose,
  onSelectTarget,
  onConfirm,
}: CopyGoalModalProps) {
  const [selectedIds, setSelectedIds] = useState<Set<number>>(new Set())
  const [linkMode, setLinkMode] = useState(false)
  const [linkSchedules, setLinkSchedules] = useState(false)
  const [ackLiveRisk, setAckLiveRisk] = useState(false)

  useEffect(() => {
    setSelectedIds(new Set())
    setLinkMode(false)
    setLinkSchedules(false)
    setAckLiveRisk(false)
  }, [goal?.id, targetAccount?.id])

  if (!goal || !targetAccount) return null

  const allSelected = relatedSchedules.length > 0 && selectedIds.size === relatedSchedules.length
  const toggleSchedule = (id: number) => {
    setSelectedIds((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }
  const toggleAll = () => {
    setSelectedIds(allSelected ? new Set() : new Set(relatedSchedules.map((s) => s.id)))
  }

  const count = selectedIds.size
  const submitLabel = linkMode
    ? count === 0
      ? 'Link Goal…'
      : `Link Goal & ${count} Schedule${count === 1 ? '' : 's'}`
    : count === 0
      ? 'Copy Goal Only'
      : `Copy Goal & ${count} Schedule${count === 1 ? '' : 's'}`

  const targetIsLive = targetAccount.is_paper_trading !== true
  const canConfirm = !isSubmitting && (!targetIsLive || ackLiveRisk)

  const handleConfirm = () => {
    if (!canConfirm) return
    const ids = Array.from(selectedIds)
    onConfirm(targetAccount, ids, linkMode, linkSchedules ? ids : [], targetIsLive && ackLiveRisk)
  }

  return (
    <div className="fixed inset-0 modal-viewport bg-black/70 flex items-center justify-center z-50 p-4">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="copy-goal-title"
        className="flex flex-col w-full max-w-md max-h-full bg-slate-800 border border-slate-700 rounded-lg shadow-2xl"
      >
        <div className="flex items-center justify-between p-4 border-b border-slate-700">
          <div className="flex items-center gap-2">
            <ArrowRightLeft className="w-4 h-4 text-purple-400" />
            <h3 id="copy-goal-title" className="text-base font-semibold text-white">Copy Goal</h3>
          </div>
          <ModalClose onClose={onClose} label="Close copy goal dialog" />
        </div>

        <div className="min-h-0 overflow-y-auto p-4 space-y-4">
          <div
            role="group"
            aria-label="Copy or link mode"
            className="grid grid-cols-1 sm:grid-cols-2 gap-1 p-1 bg-slate-900/60 border border-slate-700 rounded-lg"
          >
            <button
              type="button"
              onClick={() => setLinkMode(false)}
              aria-pressed={!linkMode}
              className={`px-3 py-1.5 text-xs font-medium rounded-md transition-colors ${
                !linkMode
                  ? 'bg-purple-600 text-white'
                  : 'text-slate-400 hover:text-white'
              }`}
            >
              Copy (independent)
            </button>
            <button
              type="button"
              onClick={() => setLinkMode(true)}
              aria-pressed={linkMode}
              className={`px-3 py-1.5 text-xs font-medium rounded-md transition-colors ${
                linkMode
                  ? 'bg-purple-600 text-white'
                  : 'text-slate-400 hover:text-white'
              }`}
            >
              Link (manual sync)
            </button>
          </div>

          {linkMode && (
            <p className="text-xs text-slate-400 bg-slate-900/60 border border-slate-700 rounded-lg p-2.5">
              Linked. Changes apply only when you press Sync. Each account
              keeps its own progress and saved-so-far balances.
            </p>
          )}

          <div className="bg-slate-900/60 border border-slate-700 rounded-lg p-3">
            <p className="text-xs text-slate-400">Goal</p>
            <p className="text-sm font-medium text-white mt-0.5">{goal.name}</p>
          </div>

          <div>
            <label className="block text-xs font-medium text-slate-300 mb-1">
              Destination Account
            </label>
            {targetAccounts.length > 1 ? (
              <select
                value={targetAccount.id}
                onChange={(e) => {
                  const found = targetAccounts.find((a) => a.id === Number(e.target.value))
                  if (found) onSelectTarget(found)
                }}
                className="w-full px-3 py-2 bg-slate-900 border border-slate-600 rounded-lg text-sm text-white"
              >
                {targetAccounts.map((acc) => (
                  <option key={acc.id} value={acc.id}>
                    {acc.name}{acc.is_paper_trading ? ' (Paper)' : ''}
                  </option>
                ))}
              </select>
            ) : (
              <div className="px-3 py-2 bg-slate-900/60 border border-slate-700 rounded-lg text-sm text-white">
                {targetAccount.name}{targetAccount.is_paper_trading ? ' (Paper)' : ''}
              </div>
            )}
          </div>

          {targetIsLive && (
            <label className="flex items-start gap-2 text-xs text-amber-300">
              <input
                type="checkbox"
                aria-label="I understand this copies to a live account"
                checked={ackLiveRisk}
                onChange={(e) => setAckLiveRisk(e.target.checked)}
                className="mt-0.5"
              />
              <span>
                I understand this copies to a live account. Linked syncs can
                later push live config.
              </span>
            </label>
          )}

          {relatedSchedules.length > 0 && (
            <div>
              <div className="flex items-center justify-between mb-2">
                <span className="text-xs font-medium text-slate-300">
                  Also copy related schedule{relatedSchedules.length === 1 ? '' : 's'}
                </span>
                <button
                  type="button"
                  onClick={toggleAll}
                  className="text-xs text-blue-400 hover:text-blue-300"
                >
                  {allSelected ? 'Clear all' : 'Select all'}
                </button>
              </div>
              <div className="space-y-1.5 max-h-48 overflow-y-auto">
                {relatedSchedules.map((sched) => (
                  <label
                    key={sched.id}
                    className="flex items-center gap-2.5 p-2 rounded-lg bg-slate-900/60 border border-slate-700 hover:border-slate-600 cursor-pointer"
                  >
                    <input
                      type="checkbox"
                      checked={selectedIds.has(sched.id)}
                      onChange={() => toggleSchedule(sched.id)}
                      className="rounded border-slate-600 bg-slate-800 text-purple-500"
                    />
                    <Calendar className="w-3.5 h-3.5 text-slate-400 shrink-0" />
                    <div className="min-w-0 flex-1">
                      <p className="text-xs font-medium text-white truncate">{sched.name}</p>
                      <p className="text-[11px] text-slate-400 truncate">{sched.periodicity}</p>
                    </div>
                    <span
                      className={`text-[10px] px-1.5 py-0.5 rounded shrink-0 ${
                        sched.is_enabled
                          ? 'bg-emerald-900/40 text-emerald-300'
                          : 'bg-slate-700 text-slate-400'
                      }`}
                    >
                      {sched.is_enabled ? 'Enabled' : 'Paused'}
                    </span>
                  </label>
                ))}
              </div>
              {count > 0 && (
                <label className="flex items-center gap-2.5 mt-2 p-2 rounded-lg bg-slate-900/60 border border-slate-700 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={linkSchedules}
                    onChange={(e) => setLinkSchedules(e.target.checked)}
                    className="rounded border-slate-600 bg-slate-800 text-purple-500"
                  />
                  <Link2 className="w-3.5 h-3.5 text-slate-400 shrink-0" />
                  <span className="text-xs text-slate-300">
                    Link selected schedule{count === 1 ? '' : 's'} too
                  </span>
                </label>
              )}
            </div>
          )}
        </div>

        <div className="flex flex-wrap items-center justify-end gap-2 p-4 border-t border-slate-700">
          <button
            type="button"
            onClick={onClose}
            className="px-3 py-1.5 text-sm text-slate-300 hover:text-white rounded-lg"
          >
            Cancel
          </button>
          <button
            type="button"
            disabled={!canConfirm}
            onClick={handleConfirm}
            className="px-4 py-1.5 bg-purple-600 hover:bg-purple-700 text-white text-sm font-medium rounded-lg transition-colors disabled:opacity-50"
          >
            {isSubmitting ? (linkMode ? 'Linking…' : 'Copying…') : submitLabel}
          </button>
        </div>
      </div>
    </div>
  )
}
