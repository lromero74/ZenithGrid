import type { User } from '../../contexts/AuthContext'

const LIVE_ACCOUNT_GROUPS = new Set(['System Owners', 'Administrators', 'Traders'])

export function isLiveAccountAccessRestricted(
  user: Pick<User, 'is_superuser' | 'groups'> | null
): boolean {
  if (!user || user.is_superuser) return false
  return !(user.groups || []).some((group) => LIVE_ACCOUNT_GROUPS.has(group.name))
}
