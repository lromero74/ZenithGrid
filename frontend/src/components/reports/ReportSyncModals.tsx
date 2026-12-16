import { useEffect, useRef, useState } from 'react'
import { Link2 } from 'lucide-react'
import type { Account } from '../../contexts/AccountContext'
import type { ReportGoal, ReportSchedule } from '../../types'
import { ModalClose } from '../shared/ModalClose'
import {
  firstOutOfSyncHoverDelta,
  formatHoverDelta,
  getCachedDelta,
  goalPreviewToDelta,
  schedulePreviewToDelta,
  setCachedDelta,
  type PreviewDeltaInput,
} from '../shared/syncPreviewDelta'
import type {
  GoalSyncPreview,
  GoalSyncPreviewEntry,
  ReportSyncScope,
  ScheduleSyncPreview,
  ScheduleSyncPreviewEntry,
} from '../../services/api/reports'
import {
  accountDisplayName,
  defaultSyncTargetIds,
  isReportLinked,
  linkTooltipText,
  syncRequiresTypedConfirm,
  type LinkedReportItem,
} from './reportLinkUtils'

export type ReportSyncPreviewFetch = (
  sourceId: number,
  scope: ReportSyncScope,
) => Promise<GoalSyncPreview | ScheduleSyncPreview>

// Linked chain icon next to the item name. Yellow while drifted, neutral
// otherwise; the hover tooltip names linked accounts plus the drift state.
// On a drifted item the first hover lazily fetches the sync preview and swaps
// the tooltip for the first out-of-sync sibling's delta (cached per item).
// Hover field lines name both account ends and never use the modal's arrow.
export function ReportLinkBadge({
  item,
  kind,
  fetchPreview,
  accounts,
}: {
  item: LinkedReportItem
  kind: 'goal' | 'schedule'
  fetchPreview?: ReportSyncPreviewFetch
  accounts: Account[]
}) {
  const tooltip = linkTooltipText(item, accounts)
  const [detail, setDetail] = useState<{ id: number; text: string } | null>(null)
  if (!isReportLinked(item) || tooltip == null) return null
  const drifted = item.in_sync === false
  const shown = detail?.id === item.id ? detail.text : null
  const toDelta = (
    entry: GoalSyncPreviewEntry | ScheduleSyncPreviewEntry,
  ): PreviewDeltaInput =>
    kind === 'goal'
      ? goalPreviewToDelta(entry as GoalSyncPreviewEntry)
      : schedulePreviewToDelta(entry as ScheduleSyncPreviewEntry)
  const onEnter = () => {
    if (!drifted || shown != null || !fetchPreview) return
    const cacheKey = `${kind}:${item.id}`
    const cached = getCachedDelta(cacheKey)
    if (cached !== undefined) {
      setDetail({ id: item.id, text: cached })
      return
    }
    setDetail({ id: item.id, text: 'Loading…' })
    fetchPreview(item.id, 'all').then(
      (preview) => {
        const resolved =
          firstOutOfSyncHoverDelta(
            preview,
            toDelta,
            accountDisplayName(accounts, item.account_id),
            (_key, entry) =>
              accountDisplayName(
                accounts,
                entry.sibling_account_id,
                entry.sibling_account_name,
              ),
          ) ?? tooltip
        setCachedDelta(cacheKey, resolved)
        setDetail({ id: item.id, text: resolved })
      },
      () => setDetail({ id: item.id, text: tooltip }),
    )
  }
  return (
    <span
      data-testid="report-link-badge"
      title={shown ?? tooltip}
      aria-label={shown ?? tooltip}
      onMouseEnter={onEnter}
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

// With `fixedHeight`, the dialog keeps one height from open through
// confirmation: the body scrolls internally and the footer (confirm /
// cancel) is pinned below it, so async content arriving or refreshing
// never resizes the shell or moves the click targets.
function ModalShell({
  title,
  onClose,
  children,
  footer,
  fixedHeight = false,
}: {
  title: string
  onClose: () => void
  children: React.ReactNode
  footer?: React.ReactNode
  fixedHeight?: boolean
}) {
  return (
    <div className="fixed inset-0 modal-viewport z-50 flex items-center justify-center bg-black/50 p-2 sm:p-4">
      <div
        data-testid={fixedHeight ? 'sync-modal-shell' : undefined}
        className={[
          'mx-1 w-full max-w-lg rounded-lg border border-slate-700',
          'bg-slate-800 shadow-xl sm:mx-4',
          fixedHeight ? 'flex h-[min(90dvh,44rem)] flex-col' : '',
        ].join(' ')}
      >
        <div className="flex shrink-0 items-center justify-between border-b border-slate-700 p-4">
          <h2 className="text-xl font-semibold">{title}</h2>
          <ModalClose onClose={onClose} />
        </div>
        <div
          data-testid={fixedHeight ? 'sync-modal-body' : undefined}
          className={
            fixedHeight
              ? 'min-h-0 flex-1 space-y-4 overflow-y-auto p-4'
              : 'space-y-4 p-4'
          }
        >
          {children}
        </div>
        {footer != null && (
          <div
            data-testid="sync-modal-footer"
            className="shrink-0 border-t border-slate-700 p-4"
          >
            {footer}
          </div>
        )}
      </div>
    </div>
  )
}

export type SyncSibling = LinkedReportItem & { name: string }

interface SyncModalBase {
  isOpen: boolean
  // Nullable like the item types; the display helper falls back to
  // `Account <id>` exactly as it does for the sibling end.
  sourceAccountId: number | null | undefined
  siblings: SyncSibling[]
  accounts: Account[]
  onClose: () => void
  onSubmit: (
    targetIds: number[],
    acknowledgeLiveRisk: boolean,
    scope: ReportSyncScope,
  ) => void
  isPending?: boolean
  fetchPreview?: ReportSyncPreviewFetch
}

// Sync dialog: push direction is always this item → chosen siblings, all
// checked by default. Any live target escalates to type-the-name confirm.
// The scope radio drives both the live preview fetch and the sync payload.
function SyncReportModal({
  isOpen,
  itemName,
  itemKind,
  sourceId,
  sourceAccountId,
  siblings,
  accounts,
  onClose,
  onSubmit,
  isPending = false,
  fetchPreview,
}: SyncModalBase & { itemName: string; itemKind: 'goal' | 'schedule'; sourceId: number }) {
  const sourceAccountName = accountDisplayName(accounts, sourceAccountId)
  const [selected, setSelected] = useState<number[] | null>(null)
  const [typedName, setTypedName] = useState('')
  const [scope, setScope] = useState<ReportSyncScope>('all')
  const [preview, setPreview] = useState<GoalSyncPreview | ScheduleSyncPreview | null>(
    null,
  )
  const [previewState, setPreviewState] = useState<'idle' | 'loading' | 'error'>('idle')
  // The preview fetch must not re-run when the parent re-renders with a
  // new fetchPreview identity (call sites pass inline arrows). Route
  // the callback through a ref so the effect keys only on
  // open/source/scope; a refetch blanks the preview to its loading
  // line, which resized the modal.
  const fetchPreviewRef = useRef(fetchPreview)
  useEffect(() => {
    fetchPreviewRef.current = fetchPreview
  }, [fetchPreview])
  useEffect(() => {
    const fetch = fetchPreviewRef.current
    if (!isOpen || !fetch) return
    let cancelled = false
    setPreviewState('loading')
    fetch(sourceId, scope).then(
      (result) => {
        if (cancelled) return
        setPreview(result)
        setPreviewState('idle')
      },
      () => {
        if (!cancelled) setPreviewState('error')
      },
    )
    return () => {
      cancelled = true
    }
  }, [isOpen, sourceId, scope])
  if (!isOpen) return null

  const selectedIds = selected ?? defaultSyncTargetIds(siblings)
  const requiresTyping = syncRequiresTypedConfirm(siblings, selectedIds, accounts)
  const typedOk = typedName === itemName
  const canSubmit =
    selectedIds.length > 0 && (!requiresTyping || typedOk) && !isPending
  const toDelta = (
    entry: GoalSyncPreviewEntry | ScheduleSyncPreviewEntry,
  ): PreviewDeltaInput =>
    itemKind === 'goal'
      ? goalPreviewToDelta(entry as GoalSyncPreviewEntry)
      : schedulePreviewToDelta(entry as ScheduleSyncPreviewEntry)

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
    <ModalShell
      title={`Sync "${itemName}" to linked ${itemKind}s`}
      onClose={onClose}
      fixedHeight
      footer={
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
            onClick={() => onSubmit(selectedIds, requiresTyping, scope)}
            className={PRIMARY_BTN_CLS}
          >
            Push Config
          </button>
        </div>
      }
    >
      <p className="text-sm text-slate-300">
        This {itemKind} → chosen siblings. Only config is pushed; per-account
        progress and run state are never touched.
      </p>
      <div
        data-testid="sync-siblings-region"
        className="max-h-32 min-h-[3.5rem] overflow-y-auto"
      >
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
      </div>
      <fieldset>
        <legend className="text-sm font-medium text-slate-300">Sync scope</legend>
        <div className="mt-1 flex flex-wrap gap-4 text-sm text-slate-200">
          <label className="flex items-center gap-1">
            <input
              type="radio"
              name={`sync-scope-${itemKind}`}
              checked={scope === 'all'}
              onChange={() => setScope('all')}
            />
            All
          </label>
          <label className="flex items-center gap-1">
            <input
              type="radio"
              name={`sync-scope-${itemKind}`}
              checked={scope === 'definition'}
              onChange={() => setScope('definition')}
            />
            Definition only
          </label>
          <label className="flex items-center gap-1">
            <input
              type="radio"
              name={`sync-scope-${itemKind}`}
              checked={scope === 'items'}
              onChange={() => setScope('items')}
            />
            Items only
          </label>
        </div>
      </fieldset>
      {fetchPreview && (
        <div
          aria-live="polite"
          data-testid="sync-preview-region"
          className="h-44 overflow-y-auto rounded border border-slate-700 bg-slate-900 p-2 text-sm"
        >
          {previewState === 'loading' && <p className="text-slate-400">Loading preview…</p>}
          {previewState === 'error' && (
            <p className="text-amber-300">Preview unavailable.</p>
          )}
          {previewState === 'idle' && preview != null && (
            <div className="space-y-1">
              {selectedIds.map((id) => {
                const sibling = siblings.find((s) => s.id === id)
                const name = sibling?.name ?? `Item ${id}`
                const entry = preview[String(id)]
                if (!entry) {
                  return (
                    <p key={id} className="text-slate-400">
                      {name}: preview unavailable.
                    </p>
                  )
                }
                // Same both-ends-labeled lines as the badge hover: a bare
                // `a → b` line can never read as the direction of change.
                const lines = formatHoverDelta(
                  toDelta(entry),
                  sourceAccountName,
                  accountDisplayName(
                    accounts,
                    entry.sibling_account_id,
                    entry.sibling_account_name,
                  ),
                )
                if (lines == null) {
                  return (
                    <p key={id} className="text-slate-300">
                      {name}: in sync.
                    </p>
                  )
                }
                return (
                  <div key={id}>
                    <p className="text-slate-300">{name}:</p>
                    {lines.split('\n').map((line, i) => (
                      <p key={`${id}-${i}`} className="text-slate-400">
                        {line}
                      </p>
                    ))}
                  </div>
                )
              })}
            </div>
          )}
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
  fetchPreview,
}: Omit<SyncModalBase, 'siblings' | 'sourceAccountId'> & {
  goal: ReportGoal
  siblings: ReportGoal[]
  fetchPreview?: (sourceId: number, scope: ReportSyncScope) => Promise<GoalSyncPreview>
}) {
  return (
    <SyncReportModal
      isOpen={isOpen}
      itemName={goal.name}
      itemKind="goal"
      sourceId={goal.id}
      sourceAccountId={goal.account_id}
      siblings={siblings}
      accounts={accounts}
      onClose={onClose}
      onSubmit={onSubmit}
      isPending={isPending}
      fetchPreview={fetchPreview}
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
  fetchPreview,
}: Omit<SyncModalBase, 'siblings' | 'sourceAccountId'> & {
  schedule: ReportSchedule
  siblings: ReportSchedule[]
  fetchPreview?: (
    sourceId: number,
    scope: ReportSyncScope,
  ) => Promise<ScheduleSyncPreview>
}) {
  return (
    <SyncReportModal
      isOpen={isOpen}
      itemName={schedule.name}
      itemKind="schedule"
      sourceId={schedule.id}
      sourceAccountId={schedule.account_id}
      siblings={siblings}
      accounts={accounts}
      onClose={onClose}
      onSubmit={onSubmit}
      isPending={isPending}
      fetchPreview={fetchPreview}
    />
  )
}
