import { useEffect, useMemo, useRef, useState } from 'react'
import { Link2 } from 'lucide-react'
import type { Bot } from '../../../types'
import type { Account } from '../../../contexts/AccountContext'
import { ModalClose } from '../../../components/shared/ModalClose'
import {
  botPreviewToDelta,
  firstOutOfSyncHoverDelta,
  formatHoverDelta,
  getCachedDelta,
  setCachedDelta,
} from '../../../components/shared/syncPreviewDelta'
import type { BotSyncPreview, BotSyncScope } from '../../../services/api/bots'
import {
  accountDisplayName,
  defaultSyncTargetIds,
  isBotLinked,
  isLiveAccount,
  linkTooltipText,
  syncRequiresTypedConfirm,
} from './botLinkUtils'

export type BotSyncPreviewFetch = (
  sourceId: number,
  scope: BotSyncScope,
) => Promise<BotSyncPreview>

// Linked chain icon next to the bot name. Yellow while drifted, neutral
// otherwise; the hover tooltip names linked accounts plus the drift state.
// On a drifted bot the first hover lazily fetches the sync preview and swaps
// the tooltip for the first out-of-sync sibling's delta (cached per bot).
// Hover field lines name both account ends and never use the modal's arrow.
export function BotLinkBadge({
  bot,
  fetchPreview,
  accounts,
}: {
  bot: Bot
  fetchPreview?: BotSyncPreviewFetch
  accounts: Account[]
}) {
  const tooltip = linkTooltipText(bot, accounts)
  const [detail, setDetail] = useState<{ id: number; text: string } | null>(null)
  if (!isBotLinked(bot) || tooltip == null) return null
  const drifted = bot.in_sync === false
  const shown = detail?.id === bot.id ? detail.text : null
  const onEnter = () => {
    if (!drifted || shown != null || !fetchPreview) return
    const cacheKey = `bot:${bot.id}`
    const cached = getCachedDelta(cacheKey)
    if (cached !== undefined) {
      setDetail({ id: bot.id, text: cached })
      return
    }
    setDetail({ id: bot.id, text: 'Loading…' })
    fetchPreview(bot.id, 'all').then(
      (preview) => {
        const resolved =
          firstOutOfSyncHoverDelta(
            preview,
            botPreviewToDelta,
            accountDisplayName(accounts, bot.account_id),
            (_key, entry) =>
              accountDisplayName(
                accounts,
                entry.sibling_account_id,
                entry.sibling_account_name,
              ),
          ) ?? tooltip
        setCachedDelta(cacheKey, resolved)
        setDetail({ id: bot.id, text: resolved })
      },
      () => setDetail({ id: bot.id, text: tooltip }),
    )
  }
  return (
    <span
      data-testid="bot-link-badge"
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

// Link action: pick the target account. Copying config toward a live
// account requires ticking the live-risk acknowledgement first.
export function LinkBotModal({
  isOpen,
  bot,
  accounts,
  onClose,
  onSubmit,
  isPending = false,
}: {
  isOpen: boolean
  bot: Bot
  accounts: Account[]
  onClose: () => void
  onSubmit: (targetAccountId: number, acknowledgeLiveRisk: boolean) => void
  isPending?: boolean
}) {
  const targets = useMemo(
    () => accounts.filter((a) => a.is_active && a.id !== bot.account_id),
    [accounts, bot.account_id],
  )
  const [targetId, setTargetId] = useState<string>('')
  const [ackLiveRisk, setAckLiveRisk] = useState(false)
  if (!isOpen) return null

  const selectedId = targetId === '' ? null : Number(targetId)
  const targetIsLive = selectedId == null ? false : isLiveAccount(accounts, selectedId)
  const canSubmit = selectedId != null && (!targetIsLive || ackLiveRisk) && !isPending

  return (
    <ModalShell title={`Link "${bot.name}" to account`} onClose={onClose}>
      <p className="text-sm text-slate-400">
        Creates a linked config twin on the target account. The twin starts
        stopped with zero reserved balances.
      </p>
      <label className="block text-sm font-medium text-slate-300">
        Target account
        <select
          aria-label="Target account"
          value={targetId}
          onChange={(e) => {
            setTargetId(e.target.value)
            setAckLiveRisk(false)
          }}
          className={INPUT_CLS}
        >
          <option value="">Select an account…</option>
          {targets.map((a) => (
            <option key={a.id} value={a.id}>
              {a.name}
              {a.is_paper_trading ? ' (Paper)' : ' (Live)'}
            </option>
          ))}
        </select>
      </label>
      {targetIsLive && (
        <label className="flex items-start gap-2 text-sm text-amber-300">
          <input
            type="checkbox"
            aria-label="I understand this copies config to a live account"
            checked={ackLiveRisk}
            onChange={(e) => setAckLiveRisk(e.target.checked)}
            className="mt-0.5"
          />
          <span>
            I understand this copies config to a live account. Linked syncs can
            later push live-trading config.
          </span>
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
          onClick={() => selectedId != null && onSubmit(selectedId, targetIsLive)}
          className={PRIMARY_BTN_CLS}
        >
          Link Bot
        </button>
      </div>
    </ModalShell>
  )
}

// Sync dialog: push direction is always this bot → chosen siblings, all
// checked by default. Any live target escalates to type-the-name confirm.
// The scope radio drives both the live preview fetch and the sync payload.
// Bots have no items to sync, so only All / Definition only are offered.
export function SyncBotsModal({
  isOpen,
  bot,
  siblings,
  siblingsLoading = false,
  siblingsError = false,
  accounts,
  onClose,
  onSubmit,
  isPending = false,
  fetchPreview,
}: {
  isOpen: boolean
  bot: Bot
  siblings: Bot[]
  siblingsLoading?: boolean
  siblingsError?: boolean
  accounts: Account[]
  onClose: () => void
  onSubmit: (
    targetBotIds: number[],
    acknowledgeLiveRisk: boolean,
    scope: BotSyncScope,
  ) => void
  isPending?: boolean
  fetchPreview?: BotSyncPreviewFetch
}) {
  const [selected, setSelected] = useState<number[] | null>(null)
  const [typedName, setTypedName] = useState('')
  const [scope, setScope] = useState<BotSyncScope>('all')
  const [preview, setPreview] = useState<BotSyncPreview | null>(null)
  const [previewState, setPreviewState] = useState<'idle' | 'loading' | 'error'>(
    'idle',
  )
  // The preview fetch must not re-run when the parent re-renders with a
  // new fetchPreview identity (call sites pass inline arrows and the
  // Bots page re-renders on price/bot polling). Route the callback
  // through a ref so the effect keys only on open/bot/scope; a refetch
  // blanks the preview to its loading line, which resized the modal.
  const fetchPreviewRef = useRef(fetchPreview)
  useEffect(() => {
    fetchPreviewRef.current = fetchPreview
  }, [fetchPreview])
  useEffect(() => {
    const fetch = fetchPreviewRef.current
    if (!isOpen || !fetch) return
    let cancelled = false
    setPreviewState('loading')
    fetch(bot.id, scope).then(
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
  }, [isOpen, bot.id, scope])
  if (!isOpen) return null

  const selectedIds = selected ?? defaultSyncTargetIds(siblings)
  const requiresTyping = syncRequiresTypedConfirm(siblings, selectedIds, accounts)
  const typedOk = typedName === bot.name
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

  const siblingAccountName = (s: Bot) =>
    accounts.find((a) => a.id === s.account_id)?.name ?? `Account ${s.account_id}`

  return (
    <ModalShell
      title={`Sync "${bot.name}" to linked bots`}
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
        This bot → chosen siblings. Only config is pushed; positions, orders,
        balances, and enabled state are never touched.
      </p>
      <div
        data-testid="sync-siblings-region"
        className="max-h-32 min-h-[3.5rem] overflow-y-auto"
      >
        {siblings.length === 0 ? (
          <p className="text-sm text-slate-400">
            {siblingsLoading
              ? 'Loading linked bots…'
              : siblingsError
                ? 'Could not load linked bots. Close this dialog and try again.'
                : 'No linked siblings yet. Link this bot to another account first.'}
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
              name="sync-scope-bot"
              checked={scope === 'all'}
              onChange={() => setScope('all')}
            />
            All
          </label>
          <label className="flex items-center gap-1">
            <input
              type="radio"
              name="sync-scope-bot"
              checked={scope === 'definition'}
              onChange={() => setScope('definition')}
            />
            Definition only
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
                const name = sibling?.name ?? `Bot ${id}`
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
                  botPreviewToDelta(entry),
                  accountDisplayName(accounts, bot.account_id),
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
          {`Type "${bot.name}" to confirm — a selected target is live`}
          <input
            type="text"
            aria-label={`Type "${bot.name}" to confirm`}
            value={typedName}
            onChange={(e) => setTypedName(e.target.value)}
            placeholder={bot.name}
            className={INPUT_CLS}
          />
        </label>
      )}
    </ModalShell>
  )
}
