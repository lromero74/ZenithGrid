import { useState } from 'react'
import { Link2 } from 'lucide-react'
import type { Account } from '../../contexts/AccountContext'
import type { ReportGoal, ReportSchedule } from '../../types'
import { ModalClose } from '../shared/ModalClose'
import {
  defaultSyncTargetIds,
  isReportLinked,
  linkTooltipText,
  syncRequiresTypedConfirm,
  type LinkedReportItem,
} from './reportLinkUtils'

// Linked chain icon next to the item name. Yellow while drifted, neutral
// otherwise; the hover tooltip names linked accounts plus the drift state.
export function ReportLinkBadge({
  item,
  accounts,
}: {
  item: LinkedReportItem
  accounts: Account[]
}) {
  const tooltip = linkTooltipText(item, accounts)
  if (!isReportLinked(item) || tooltip == null) return null
  const drifted = item.in_sync === false
  return (
    <span
      data-testid="report-link-badge"
      title={tooltip}
      aria-label={tooltip}
      className={drifted ? 'text-yellow-400' : 'text-slate-400'}
    >
      <Link2 className="inline h-3.5 w-3.5" />
    </span>
  )
}

const INPUT_CLS =
  'mt-1 w-full rounded border border-slate-600 bg-slate-900 p-2 text-sm text-slate-200'
const PRIMARY_BTN_CLS =
  'rounded bg-blue-600 px-4 py-2 transition-colors hover:bg-blue-700 disabled:opacity-50'
const CANCEL_BTN_CLS =
  'rounded bg-slate-700 px-4 py-2 transition-colors hover:bg-slate-600'

function ModalShell({
  title,
  onClose,
  children,
}: {
  title: string
  onClose: () => void
  children: React.ReactNode
}) {
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-2 sm:p-4">
      <div
        className={[
          'mx-1 w-full max-w-lg rounded-lg border border-slate-700',
          'bg-slate-800 shadow-xl sm:mx-4',
        ].join(' ')}
      >
        <div className="flex items-center justify-between border-b border-slate-700 p-4">
          <h2 className="text-xl font-semibold">{title}</h2>
          <ModalClose onClose={onClose} />
        </div>
        <div className="space-y-4 p-4">{children}</div>
      </div>
    </div>
  )
}

export type SyncSibling = LinkedReportItem & { name: string }

interface SyncModalBase {
  isOpen: boolean
  siblings: SyncSibling[]
  accounts: Account[]
  onClose: () => void
  onSubmit: (targetIds: number[], acknowledgeLiveRisk: boolean) => void
  isPending?: boolean
}

// Sync dialog: push direction is always this item → chosen siblings, all
// checked by default. Any live target escalates to type-the-name confirm.
function SyncReportModal({
  isOpen,
  itemName,
  itemKind,
  siblings,
  accounts,
  onClose,
  onSubmit,
  isPending = false,
}: SyncModalBase & { itemName: string; itemKind: 'goal' | 'schedule' }) {
  const [selected, setSelected] = useState<number[] | null>(null)
  const [typedName, setTypedName] = useState('')
  if (!isOpen) return null

  const selectedIds = selected ?? defaultSyncTargetIds(siblings)
  const requiresTyping = syncRequiresTypedConfirm(siblings, selectedIds, accounts)
  const typedOk = typedName === itemName
  const canSubmit =
    selectedIds.length > 0 && (!requiresTyping || typedOk) && !isPending

  const toggle = (id: number) => {
    setSelected((prev) => {
      const current = prev ?? defaultSyncTargetIds(siblings)
      return current.includes(id)
        ? current.filter((s) => s !== id)
        : [...current, id]
    })
  }

  const siblingAccountName = (s: LinkedReportItem) =>
    accounts.find((a) => a.id === s.account_id)?.name ?? `Account ${s.account_id}`

  return (
    <ModalShell title={`Sync "${itemName}" to linked ${itemKind}s`} onClose={onClose}>
      <p className="text-sm text-slate-300">
        This {itemKind} → chosen siblings. Only config is pushed; per-account
        progress and run state are never touched.
      </p>
      {siblings.length === 0 ? (
        <p className="text-sm text-slate-400">
          No linked siblings yet. Link this {itemKind} to another account first.
        </p>
      ) : (
        <div className="space-y-2">
          {siblings.map((s) => (
            <label key={s.id} className="flex items-center gap-2 text-sm text-slate-200">
              <input
                type="checkbox"
                checked={selectedIds.includes(s.id)}
                onChange={() => toggle(s.id)}
              />
              <span>
                {s.name}{' '}
                <span className="text-slate-400">({siblingAccountName(s)})</span>
                {s.in_sync === false && (
                  <span className="ml-1 text-yellow-400">(out of sync)</span>
                )}
              </span>
            </label>
          ))}
        </div>
      )}
      {requiresTyping && selectedIds.length > 0 && (
        <label className="block text-sm font-medium text-amber-300">
          {`Type "${itemName}" to confirm — a selected target is live`}
          <input
            type="text"
            aria-label={`Type "${itemName}" to confirm`}
            value={typedName}
            onChange={(e) => setTypedName(e.target.value)}
            placeholder={itemName}
            className={INPUT_CLS}
          />
        </label>
      )}
      <div className="flex justify-end gap-2">
        <button
          type="button"
          onClick={onClose}
          className={CANCEL_BTN_CLS}
        >
          Cancel
        </button>
        <button
          type="button"
          disabled={!canSubmit}
          onClick={() => onSubmit(selectedIds, requiresTyping)}
          className={PRIMARY_BTN_CLS}
        >
          Push Config
        </button>
      </div>
    </ModalShell>
  )
}

export function SyncGoalModal({
  isOpen,
  goal,
  siblings,
  accounts,
  onClose,
  onSubmit,
  isPending = false,
}: Omit<SyncModalBase, 'siblings'> & {
  goal: ReportGoal
  siblings: ReportGoal[]
}) {
  return (
    <SyncReportModal
      isOpen={isOpen}
      itemName={goal.name}
      itemKind="goal"
      siblings={siblings}
      accounts={accounts}
      onClose={onClose}
      onSubmit={onSubmit}
      isPending={isPending}
    />
  )
}

export function SyncScheduleModal({
  isOpen,
  schedule,
  siblings,
  accounts,
  onClose,
  onSubmit,
  isPending = false,
}: Omit<SyncModalBase, 'siblings'> & {
  schedule: ReportSchedule
  siblings: ReportSchedule[]
}) {
  return (
    <SyncReportModal
      isOpen={isOpen}
      itemName={schedule.name}
      itemKind="schedule"
      siblings={siblings}
      accounts={accounts}
      onClose={onClose}
      onSubmit={onSubmit}
      isPending={isPending}
    />
  )
}
