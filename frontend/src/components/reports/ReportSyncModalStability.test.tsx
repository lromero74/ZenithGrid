import { describe, it, expect, vi } from 'vitest'
import { act, render, screen, fireEvent } from '@testing-library/react'
import '@testing-library/jest-dom'
import type { Account } from '../../contexts/AccountContext'
import type { ReportGoal } from '../../types'
import type { GoalSyncPreview } from '../../services/api/reports'
import { SyncGoalModal } from './ReportSyncModals'

const paperAcc = {
  id: 1,
  name: 'Paper',
  is_active: true,
  is_paper_trading: true,
} as Account
const liveAcc = {
  id: 2,
  name: 'Coinbase Live',
  is_active: true,
  is_paper_trading: false,
} as Account
const accounts = [paperAcc, liveAcc]

const baseGoal = {
  id: 10,
  name: 'Retire Early',
  account_id: 1,
  link_group_id: 'grp-1',
  linked_account_ids: [1, 2],
  in_sync: false,
} as ReportGoal

const paperSibling = { id: 11, name: 'Twin Paper', account_id: 1 } as ReportGoal

const driftedPreview: GoalSyncPreview = {
  '11': {
    in_sync: false,
    field_diffs: [{ field: 'target_amount', source: 100, target: 50 }],
    added_items: [{ name: 'Coffee' }],
    removed_items: [{ name: 'Rent' }],
    changed_items: [{ name: 'Groceries', changed_fields: ['amount'] }],
    sibling_account_id: 2,
    sibling_account_name: 'Coinbase Live',
  },
}

const settlePreview = () => act(async () => {})

describe('SyncGoalModal dimensional stability', () => {
  it('keeps the shell fixed-height and the preview in a scroll region across loading and loaded', async () => {
    let resolvePreview!: (preview: GoalSyncPreview) => void
    const fetchPreview = vi.fn(
      () =>
        new Promise<GoalSyncPreview>((resolve) => {
          resolvePreview = resolve
        }),
    )
    render(
      <SyncGoalModal
        isOpen
        goal={baseGoal}
        siblings={[paperSibling]}
        accounts={accounts}
        onClose={() => {}}
        onSubmit={() => {}}
        fetchPreview={fetchPreview}
      />,
    )
    const shell = screen.getByTestId('sync-modal-shell')
    const previewRegion = screen.getByTestId('sync-preview-region')
    const pushButton = screen.getByRole('button', { name: /push config/i })
    expect(screen.getByText(/loading preview/i)).toBeInTheDocument()
    const shellClassWhileLoading = shell.className
    expect(shellClassWhileLoading).toContain('h-[min(90dvh,44rem)]')
    expect(previewRegion.className).toContain('h-44')
    expect(previewRegion.className).toContain('overflow-y-auto')
    expect(screen.getByTestId('sync-modal-footer')).toContainElement(pushButton)
    expect(screen.getByTestId('sync-modal-body')).not.toContainElement(pushButton)

    await act(async () => {
      resolvePreview(driftedPreview)
    })
    const diffLine = await screen.findByText(/target_amount — Paper: 100/)
    expect(shell.className).toBe(shellClassWhileLoading)
    expect(previewRegion).toContainElement(diffLine)
    expect(screen.getByRole('button', { name: /push config/i })).toBe(pushButton)
  })

  it('does not refetch when the parent re-renders with a new fetchPreview identity', async () => {
    const firstFetch = vi.fn().mockResolvedValue(driftedPreview)
    const secondFetch = vi.fn().mockResolvedValue(driftedPreview)
    const { rerender } = render(
      <SyncGoalModal
        isOpen
        goal={baseGoal}
        siblings={[paperSibling]}
        accounts={accounts}
        onClose={() => {}}
        onSubmit={() => {}}
        fetchPreview={firstFetch}
      />,
    )
    await screen.findByText(/target_amount — Paper: 100/)
    rerender(
      <SyncGoalModal
        isOpen
        goal={baseGoal}
        siblings={[paperSibling]}
        accounts={accounts}
        onClose={() => {}}
        onSubmit={() => {}}
        fetchPreview={secondFetch}
      />,
    )
    await settlePreview()
    expect(firstFetch).toHaveBeenCalledTimes(1)
    expect(secondFetch).not.toHaveBeenCalled()
    expect(screen.queryByText(/loading preview/i)).not.toBeInTheDocument()
  })

  it('keeps controls mounted across a scope-change refetch', async () => {
    const fetchPreview = vi.fn().mockResolvedValue(driftedPreview)
    render(
      <SyncGoalModal
        isOpen
        goal={baseGoal}
        siblings={[paperSibling]}
        accounts={accounts}
        onClose={() => {}}
        onSubmit={() => {}}
        fetchPreview={fetchPreview}
      />,
    )
    await screen.findByText(/target_amount — Paper: 100/)
    const pushButton = screen.getByRole('button', { name: /push config/i })
    fireEvent.click(screen.getByLabelText(/items only/i))
    await settlePreview()
    expect(fetchPreview).toHaveBeenCalledWith(10, 'items')
    expect(screen.getByRole('button', { name: /push config/i })).toBe(pushButton)
  })
})
