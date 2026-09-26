import { describe, test, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import React from 'react'

vi.mock('../hooks/usePermission', () => ({ useIsAdmin: () => true }))
vi.mock('../contexts/AuthContext', () => ({ useAuth: vi.fn() }))
vi.mock('./admin/AdminUsers', () => ({ AdminUsers: () => React.createElement('div', null, 'users tab') }))
vi.mock('./admin/AdminGroups', () => ({ AdminGroups: () => null }))
vi.mock('./admin/AdminRoles', () => ({ AdminRoles: () => null }))
vi.mock('./admin/AdminDonations', () => ({ AdminDonations: () => null }))
vi.mock('./admin/AdminSecurity', () => ({ AdminSecurity: () => null }))
vi.mock('./admin/StreamWarmupCard', () => ({
  StreamWarmupCard: () => React.createElement('div', null, 'warmup card'),
}))

import Admin from './Admin'
import { useAuth } from '../contexts/AuthContext'

const asUser = (is_superuser: boolean) =>
  vi.mocked(useAuth).mockReturnValue({ user: { is_superuser } } as unknown as ReturnType<typeof useAuth>)

describe('Admin page quote warmup', () => {
  test('superusers see quote warmup progress above the tabs', () => {
    asUser(true)
    render(React.createElement(Admin))

    expect(screen.getByText('warmup card')).toBeInTheDocument()
    expect(screen.getByText('users tab')).toBeInTheDocument()
  })

  test('delegated admins do not see it (the stream telemetry is superuser-only)', () => {
    asUser(false)
    render(React.createElement(Admin))

    expect(screen.queryByText('warmup card')).not.toBeInTheDocument()
    expect(screen.getByText('users tab')).toBeInTheDocument()
  })
})
