import { describe, expect, it } from 'vitest'
import { isLiveAccountAccessRestricted } from './liveAccountAccess'

describe('isLiveAccountAccessRestricted', () => {
  it.each(['System Owners', 'Administrators', 'Traders'])(
    'allows members of the %s group',
    (name) => {
      expect(isLiveAccountAccessRestricted({
        is_superuser: false,
        groups: [{ id: 1, name, description: null }],
      })).toBe(false)
    }
  )

  it('allows superusers regardless of group membership', () => {
    expect(isLiveAccountAccessRestricted({
      is_superuser: true,
      groups: [],
    })).toBe(false)
  })

  it('restricts authenticated users without an eligible group', () => {
    expect(isLiveAccountAccessRestricted({
      is_superuser: false,
      groups: [{ id: 2, name: 'Viewers', description: null }],
    })).toBe(true)
  })

  it('does not restrict while the authenticated user is unresolved', () => {
    expect(isLiveAccountAccessRestricted(null)).toBe(false)
  })
})
