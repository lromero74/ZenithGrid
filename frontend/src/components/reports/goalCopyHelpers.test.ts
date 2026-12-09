import { describe, expect, test } from 'vitest'
import type { Account } from '../../contexts/AccountContext'
import { getCopyTargetAccounts } from './goalCopyHelpers'

const makeAccount = (overrides: Partial<Account> = {}): Account => ({
  id: 1,
  name: 'Coinbase (Primary)',
  type: 'cex',
  is_default: true,
  is_active: true,
  is_paper_trading: false,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
  ...overrides,
})

describe('getCopyTargetAccounts', () => {
  test('returns single paired paper target when live account has one paper account', () => {
    const live = makeAccount({ id: 1, name: 'Coinbase (Primary)', is_paper_trading: false })
    const paper = makeAccount({ id: 3, name: 'Paper Trading', is_paper_trading: true, is_default: false })

    const { targets, pairedTarget } = getCopyTargetAccounts([live, paper], 1, live)
    expect(pairedTarget?.id).toBe(3)
    expect(targets.map(a => a.id)).toEqual([3])
  })

  test('returns default live CEX target first when copying from paper account with multiple targets', () => {
    const liveDefault = makeAccount({ id: 1, name: 'Coinbase (Primary)', is_default: true, is_paper_trading: false })
    const dex = makeAccount({ id: 2, name: 'My MetaMask Wallet', type: 'dex', is_default: false, is_paper_trading: false })
    const paper = makeAccount({ id: 3, name: 'Paper Trading', is_default: false, is_paper_trading: true })

    const { targets, pairedTarget } = getCopyTargetAccounts([dex, paper, liveDefault], 3, paper)
    expect(pairedTarget?.id).toBe(1)
    expect(targets.map(a => a.id)).toEqual([1, 2])
  })

  test('prefers an owned paper account over a manager-role paper account', () => {
    const live = makeAccount({ id: 1, name: 'Coinbase (Primary)' })
    const sharedPaper = makeAccount({
      id: 2,
      name: 'Demo USD Paper',
      is_paper_trading: true,
      is_default: false,
      membership_role: 'manager',
    })
    const ownedPaper = makeAccount({
      id: 3,
      name: 'Paper Trading',
      is_paper_trading: true,
      is_default: false,
    })

    const { targets, pairedTarget } = getCopyTargetAccounts(
      [live, sharedPaper, ownedPaper], 1, live,
    )
    expect(pairedTarget?.id).toBe(3)
    expect(targets.map(a => a.id)).toEqual([3, 2])
  })

  test('still returns a manager-role paper account when it is the only paper target', () => {
    const live = makeAccount({ id: 1, name: 'Coinbase (Primary)' })
    const sharedPaper = makeAccount({
      id: 2,
      name: 'Demo USD Paper',
      is_paper_trading: true,
      is_default: false,
      membership_role: 'manager',
    })

    const { targets, pairedTarget } = getCopyTargetAccounts([live, sharedPaper], 1, live)
    expect(pairedTarget?.id).toBe(2)
    expect(targets.map(a => a.id)).toEqual([2])
  })

  test('excludes inactive and shadow (read-only) accounts', () => {
    const live = makeAccount({ id: 1, name: 'Coinbase (Primary)' })
    const inactive = makeAccount({ id: 2, name: 'Inactive Paper', is_paper_trading: true, is_active: false })
    const shadow = makeAccount({ id: 4, name: 'Shared Paper', is_paper_trading: true, membership_role: 'shadow' })

    const { targets, pairedTarget } = getCopyTargetAccounts([live, inactive, shadow], 1, live)
    expect(pairedTarget).toBeNull()
    expect(targets).toEqual([])
  })
})
