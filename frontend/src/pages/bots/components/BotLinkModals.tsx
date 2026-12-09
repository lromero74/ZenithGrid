import { useMemo, useState } from 'react'
import { Link2 } from 'lucide-react'
import type { Bot } from '../../../types'
import type { Account } from '../../../contexts/AccountContext'
import { ModalClose } from '../../../components/shared/ModalClose'
import {
  defaultSyncTargetIds,
  isBotLinked,
  isLiveAccount,
  linkTooltipText,
  syncRequiresTypedConfirm,
} from './botLinkUtils'

// Linked chain icon next to the bot name. Yellow while drifted, neutral
// otherwise; the hover tooltip names linked accounts plus the drift state.
export function BotLinkBadge({
  bot,
  accounts,
}: {
  bot: Bot
  accounts: Account[]
}) {
  const tooltip = linkTooltipText(bot, accounts)
  if (!isBotLinked(bot) || tooltip == null) return null
  const drifted = bot.in_sync === false
  return (
    <span
      data-testid="bot-link-badge"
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
export function SyncBotsModal({
  isOpen,
  bot,
  siblings,
  accounts,
  onClose,
  onSubmit,
  isPending = false,
}: {
  isOpen: boolean
  bot: Bot
  siblings: Bot[]
  accounts: Account[]
  onClose: () => void
  onSubmit: (targetBotIds: number[], acknowledgeLiveRisk: boolean) => void
  isPending?: boolean
}) {
  const [selected, setSelected] = useState<number[] | null>(null)
  const [typedName, setTypedName] = useState('')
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
    <ModalShell title={`Sync "${bot.name}" to linked bots`} onClose={onClose}>
      <p className="text-sm text-slate-300">
        This bot → chosen siblings. Only config is pushed; positions, orders,
        balances, and enabled state are never touched.
      </p>
      {siblings.length === 0 ? (
        <p className="text-sm text-slate-400">
          No linked siblings yet. Link this bot to another account first.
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
