import { render, screen } from '@testing-library/react'
import { describe, expect, test, vi } from 'vitest'

import { ActiveSessions } from './ActiveSessions'

const perm = vi.hoisted(() => ({ canWrite: true }))

vi.mock('../../hooks/usePermission', () => ({
  useHasPermission: () => perm.canWrite,
}))

vi.mock('../../hooks/useSessions', () => ({
  useOtherSessions: () => ({
    data: [{ session_id: 's1', ip_address: '1.2.3.4', user_agent: 'Mozilla', created_at: '2026-01-01T00:00:00Z',
      last_activity_at: '2026-01-01T00:00:00Z' }],
    isLoading: false,
    error: null,
  }),
  useTerminateSessions: () => ({ mutate: vi.fn(), isPending: false }),
  useTerminateAllOtherSessions: () => ({ mutate: vi.fn(), isPending: false }),
}))

describe('ActiveSessions permission gating', () => {
  test('terminate controls disabled without preferences:write', () => {
    perm.canWrite = false
    render(<ActiveSessions />)
    expect(screen.getByTitle('Terminate session')).toBeDisabled()
  })

  test('terminate controls enabled with preferences:write', () => {
    perm.canWrite = true
    render(<ActiveSessions />)
    expect(screen.getByTitle('Terminate session')).not.toBeDisabled()
  })
})
