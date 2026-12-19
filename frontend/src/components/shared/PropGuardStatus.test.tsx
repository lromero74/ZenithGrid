import { render, screen, waitFor } from '@testing-library/react'
import { describe, expect, test, vi } from 'vitest'

import { PropGuardStatus } from './PropGuardStatus'
import type { Account } from '../../contexts/AccountContext'

const perm = vi.hoisted(() => ({ canWrite: true, killed: false, omitLimits: false }))

vi.mock('../../hooks/usePermission', () => ({
  useHasPermission: () => perm.canWrite,
}))
vi.mock('../../contexts/ConfirmContext', () => ({ useConfirm: () => vi.fn() }))
vi.mock('../../services/api', () => ({
  authFetch: vi.fn(async () => ({
    ok: true,
    status: 200,
    json: async () => ({
      account_id: 1, prop_firm: 'ftmo', status: 'active', is_killed: perm.killed,
      kill_reason: 'x', initial_deposit: 1000, current_equity: 1000, daily_start_equity: 1000,
      daily_drawdown_pct: 1, total_drawdown_pct: 2,
      ...(perm.omitLimits ? {} : { daily_drawdown_limit: 5, total_drawdown_limit: 10 }),
      daily_pnl: 0, total_pnl: 0,
    }),
  })),
}))

const account = { id: 1, prop_firm: 'ftmo' } as unknown as Account

describe('PropGuardStatus permission gating', () => {
  test('kill switch disabled without bots:write', async () => {
    perm.canWrite = false
    perm.killed = false
    render(<PropGuardStatus account={account} />)
    await waitFor(() => expect(screen.getByText(/Emergency Kill/)).toBeInTheDocument())
    expect(screen.getByText(/Emergency Kill/).closest('button')).toBeDisabled()
  })

  test('reset disabled without bots:write', async () => {
    perm.canWrite = false
    perm.killed = true
    render(<PropGuardStatus account={account} />)
    await waitFor(() => expect(screen.getByText(/Reset Kill Switch/)).toBeInTheDocument())
    expect(screen.getByText(/Reset Kill Switch/).closest('button')).toBeDisabled()
  })

  test('missing drawdown limits render "limit not loaded", never fabricated defaults', async () => {
    perm.canWrite = true
    perm.killed = false
    perm.omitLimits = true
    const { container } = render(<PropGuardStatus account={account} />)
    await waitFor(() => expect(screen.getAllByText(/limit not loaded/i)).toHaveLength(2))
    expect(container.textContent).not.toContain('4.5%')
    expect(container.textContent).not.toContain('9.0%')
    perm.omitLimits = false
  })

  test('kill switch enabled with bots:write', async () => {
    perm.canWrite = true
    perm.killed = false
    render(<PropGuardStatus account={account} />)
    await waitFor(() => expect(screen.getByText(/Emergency Kill/)).toBeInTheDocument())
    expect(screen.getByText(/Emergency Kill/).closest('button')).not.toBeDisabled()
  })
})
