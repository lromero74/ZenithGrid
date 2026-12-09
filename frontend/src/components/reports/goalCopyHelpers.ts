import type { Account } from '../../contexts/AccountContext'

export interface CopyGoalTargetResult {
  targets: Account[]
  pairedTarget: Account | null
}

/**
 * Determine valid target accounts for copying a goal and sort the paired
 * Paper/Live account first so single-target copies are one click and multi-target
 * dropdowns surface the natural counterpart at the top.
 */
export function getCopyTargetAccounts(
  accounts: Account[],
  goalAccountId?: number | null,
  selectedAccount?: Account | null,
): CopyGoalTargetResult {
  const originAccountId = goalAccountId ?? selectedAccount?.id ?? null
  const originAccount = accounts.find((acc) => acc.id === originAccountId) ?? selectedAccount ?? null

  const candidates = accounts.filter(
    (acc) => acc.is_active && acc.membership_role !== 'shadow' && acc.id !== originAccountId,
  )

  if (candidates.length === 0) {
    return { targets: [], pairedTarget: null }
  }

  let pairedTarget: Account | null = null
  if (originAccount?.is_paper_trading) {
    pairedTarget =
      candidates.find((acc) => acc.type === 'cex' && !acc.is_paper_trading && acc.is_default) ??
      candidates.find((acc) => acc.type === 'cex' && !acc.is_paper_trading) ??
      null
  } else {
    // Prefer an owned paper account over a shared (manager-role) one; fall back to any
    // paper account so manager-only users still get a target.
    pairedTarget = candidates.find((acc) => acc.is_paper_trading && !acc.membership_role)
      ?? candidates.find((acc) => acc.is_paper_trading) ?? null
  }

  const targets = pairedTarget
    ? [pairedTarget, ...candidates.filter((acc) => acc.id !== pairedTarget.id)]
    : candidates

  return { targets, pairedTarget }
}
