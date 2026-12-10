import type { Account } from '../../contexts/AccountContext'
import type { ReportGoal, ReportSchedule } from '../../types'

/** Goals and schedules share the manual-sync link fields. */
export type LinkedReportItem = Pick<
  ReportGoal | ReportSchedule,
  'id' | 'account_id' | 'link_group_id' | 'linked_account_ids' | 'in_sync'
>
type LinkedSibling = Pick<LinkedReportItem, 'id' | 'account_id'>

/** An item is linked when it belongs to a link group or names linked accounts. */
export function isReportLinked(item: LinkedReportItem): boolean {
  return (
    (item.link_group_id != null && item.link_group_id !== '') ||
    (item.linked_account_ids?.length ?? 0) > 0
  )
}

/**
 * True when pushes to this account must carry a live-risk acknowledgement.
 * Unknown accounts fail closed (treated as live).
 */
export function isLiveAccount(
  accounts: Pick<Account, 'id' | 'is_paper_trading'>[],
  accountId: number | null | undefined,
): boolean {
  if (accountId == null) return true
  const account = accounts.find((a) => a.id === accountId)
  if (!account) return true
  return account.is_paper_trading !== true
}

/**
 * Display name for one account: the stored name when known, `Account <id>`
 * otherwise (mirrors the backend sync-preview sibling fallback).
 */
export function accountDisplayName(
  accounts: Pick<Account, 'id' | 'name'>[],
  accountId: number | null | undefined,
  fallback?: string,
): string {
  return (
    accounts.find((a) => a.id === accountId)?.name ??
    fallback ??
    `Account ${accountId}`
  )
}

/** Linked account names in stable linked_account_ids order. */
export function linkedAccountNames(
  item: LinkedReportItem,
  accounts: Pick<Account, 'id' | 'name'>[],
): string[] {
  const ids = item.linked_account_ids ?? []
  return ids.map((id) => accountDisplayName(accounts, id))
}

/** Hover tooltip for the linked badge; null when the item is unlinked. */
export function linkTooltipText(
  item: LinkedReportItem,
  accounts: Pick<Account, 'id' | 'name'>[],
): string | null {
  if (!isReportLinked(item)) return null
  const names = linkedAccountNames(item, accounts)
  const drift = item.in_sync === false ? 'Out of sync with' : 'In sync with'
  return `${drift} ${names.join(', ')}`
}

/** Sync targets default to every linked sibling. */
export function defaultSyncTargetIds(siblings: Pick<LinkedSibling, 'id'>[]): number[] {
  return siblings.map((s) => s.id)
}

/**
 * Typed (type-the-name) confirmation is required when ANY selected target
 * sits on a live account. Paper-only selections use standard confirm.
 */
export function syncRequiresTypedConfirm(
  siblings: LinkedSibling[],
  selectedIds: number[],
  accounts: Pick<Account, 'id' | 'is_paper_trading'>[],
): boolean {
  const selected = siblings.filter((s) => selectedIds.includes(s.id))
  return selected.some((s) => isLiveAccount(accounts, s.account_id))
}
