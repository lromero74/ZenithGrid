import type { Bot } from '../../../types'
import type { Account } from '../../../contexts/AccountContext'

/** A bot is linked when it belongs to a link group or names linked accounts. */
export function isBotLinked(bot: Bot): boolean {
  return (
    (bot.link_group_id != null && bot.link_group_id !== '') ||
    (bot.linked_account_ids?.length ?? 0) > 0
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
  bot: Bot,
  accounts: Pick<Account, 'id' | 'name'>[],
): string[] {
  const ids = bot.linked_account_ids ?? []
  return ids.map((id) => accountDisplayName(accounts, id))
}

/** Hover tooltip for the linked chain icon; null when the bot is unlinked. */
export function linkTooltipText(
  bot: Bot,
  accounts: Pick<Account, 'id' | 'name'>[],
): string | null {
  if (!isBotLinked(bot)) return null
  const names = linkedAccountNames(bot, accounts)
  const drift = bot.in_sync === false ? 'Out of sync with' : 'In sync with'
  return `${drift} ${names.join(', ')}`
}

/**
 * Linked siblings of a bot within a bot list: same non-empty link group,
 * excluding the bot itself. Link groups span accounts by construction, so
 * callers must pass an all-accounts list; the account-scoped page list
 * never contains cross-account counterparts.
 */
export function syncSiblingsFromBots(bot: Bot, bots: Bot[]): Bot[] {
  if (!bot.link_group_id) return []
  return bots.filter(
    (b) => b.link_group_id === bot.link_group_id && b.id !== bot.id,
  )
}

/** Sync targets default to every linked sibling. */
export function defaultSyncTargetIds(siblings: Pick<Bot, 'id'>[]): number[] {
  return siblings.map((s) => s.id)
}

/**
 * Typed (type-the-bot-name) confirmation is required when ANY selected
 * target sits on a live account. Paper-only selections use standard confirm.
 */
export function syncRequiresTypedConfirm(
  siblings: Pick<Bot, 'id' | 'account_id'>[],
  selectedIds: number[],
  accounts: Pick<Account, 'id' | 'is_paper_trading'>[],
): boolean {
  const selected = siblings.filter((s) => selectedIds.includes(s.id))
  return selected.some((s) => isLiveAccount(accounts, s.account_id))
}
