import { describe, it, expect, vi } from 'vitest'
import { act, render, screen, fireEvent } from '@testing-library/react'
import '@testing-library/jest-dom'
import type { Account } from '../../contexts/AccountContext'
import type { ReportGoal, ReportSchedule } from '../../types'
import type { GoalSyncPreview, ScheduleSyncPreview } from '../../services/api/reports'
import {
  ReportLinkBadge,
  SyncGoalModal,
  SyncScheduleModal,
} from './ReportSyncModals'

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

describe('ReportLinkBadge drift preview', () => {
  it('fetches the goal preview on first hover and renders field/item lines', async () => {
    let resolvePreview!: (preview: GoalSyncPreview) => void
    const fetchPreview = vi.fn(
      () =>
        new Promise<GoalSyncPreview>((resolve) => {
          resolvePreview = resolve
        }),
    )
    const item = { ...baseGoal, id: 101 }
    render(
      <ReportLinkBadge
        item={item}
        kind="goal"
        fetchPreview={fetchPreview}
        accounts={accounts}
      />,
    )
    const badge = screen.getByTestId('report-link-badge')
    fireEvent.mouseEnter(badge)
    expect(fetchPreview).toHaveBeenCalledTimes(1)
    expect(fetchPreview).toHaveBeenCalledWith(101, 'all')
    expect(badge).toHaveAttribute('title', 'Loading…')
    resolvePreview(driftedPreview)
    const updated = await screen.findByTitle(/target_amount/)
    expect(updated).toHaveAttribute(
      'title',
      expect.stringContaining('target_amount — Paper: 100, Coinbase Live: 50'),
    )
    expect(updated).toHaveAttribute('title', expect.stringContaining('+ Coffee (added)'))
    expect(updated).toHaveAttribute('title', expect.stringContaining('- Rent (removed)'))
    expect(updated).toHaveAttribute(
      'title',
      expect.stringContaining('~ Groceries: amount'),
    )
  })

  it('fetches once: a second hover reuses the cached delta', async () => {
    const fetchPreview = vi.fn().mockResolvedValue(driftedPreview)
    const item = { ...baseGoal, id: 102 }
    render(
      <ReportLinkBadge
        item={item}
        kind="goal"
        fetchPreview={fetchPreview}
        accounts={accounts}
      />,
    )
    const badge = screen.getByTestId('report-link-badge')
    fireEvent.mouseEnter(badge)
    await screen.findByTitle(/target_amount/)
    fireEvent.mouseEnter(badge)
    expect(fetchPreview).toHaveBeenCalledTimes(1)
  })

  it('does not fetch when the item is in sync', () => {
    const fetchPreview = vi.fn()
    render(
      <ReportLinkBadge
        item={{ ...baseGoal, id: 103, in_sync: true }}
        kind="goal"
        fetchPreview={fetchPreview}
        accounts={accounts}
      />,
    )
    const badge = screen.getByTestId('report-link-badge')
    fireEvent.mouseEnter(badge)
    expect(fetchPreview).not.toHaveBeenCalled()
    expect(badge).toHaveAttribute('title', 'In sync with Paper, Coinbase Live')
  })

  it('falls back to the base tooltip when every sibling is in sync', async () => {
    const fetchPreview = vi.fn().mockResolvedValue({
      '11': {
        in_sync: true,
        field_diffs: [],
        added_items: [],
        removed_items: [],
        changed_items: [],
      },
    })
    const item = { ...baseGoal, id: 104 }
    render(
      <ReportLinkBadge
        item={item}
        kind="goal"
        fetchPreview={fetchPreview}
        accounts={accounts}
      />,
    )
    fireEvent.mouseEnter(screen.getByTestId('report-link-badge'))
    const badge = await screen.findByTitle('Out of sync with Paper, Coinbase Live')
    expect(badge).toBeInTheDocument()
  })
})

/** Flush the modal's in-flight preview promise so its setState lands in act. */
const settlePreview = () => act(async () => {})

describe('SyncGoalModal scope', () => {
  it('offers All / Definition only / Items only and previews in the chosen scope', async () => {
    const fetchPreview = vi.fn().mockResolvedValue({})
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
    await settlePreview()
    expect(screen.getByLabelText(/^all$/i)).toBeInTheDocument()
    expect(screen.getByLabelText(/definition only/i)).toBeInTheDocument()
    expect(screen.getByLabelText(/items only/i)).toBeInTheDocument()
    expect(fetchPreview).toHaveBeenCalledWith(10, 'all')
    fireEvent.click(screen.getByLabelText(/definition only/i))
    await settlePreview()
    expect(fetchPreview).toHaveBeenCalledWith(10, 'definition')
    fireEvent.click(screen.getByLabelText(/items only/i))
    await settlePreview()
    expect(fetchPreview).toHaveBeenCalledWith(10, 'items')
  })

  it('submits the chosen scope with the sync payload', async () => {
    const onSubmit = vi.fn()
    const fetchPreview = vi.fn().mockResolvedValue({})
    render(
      <SyncGoalModal
        isOpen
        goal={baseGoal}
        siblings={[paperSibling]}
        accounts={accounts}
        onClose={() => {}}
        onSubmit={onSubmit}
        fetchPreview={fetchPreview}
      />,
    )
    await settlePreview()
    fireEvent.click(screen.getByLabelText(/items only/i))
    await settlePreview()
    fireEvent.click(screen.getByRole('button', { name: /push config/i }))
    expect(onSubmit).toHaveBeenCalledWith([11], false, 'items')
  })

  it('renders the preview delta for the selected sibling', async () => {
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
    expect(
      await screen.findByText(/target_amount — Paper: 100, Coinbase Live: 50/),
    ).toBeInTheDocument()
  })

  it('labels both account ends on every modal preview line (no bare arrow)', async () => {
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
    const lines = await screen.findAllByText(/target_amount/)
    expect(lines.length).toBeGreaterThan(0)
    for (const line of lines) {
      expect(line.textContent).not.toContain('→')
    }
  })
})

const driftedSchedulePreview: ScheduleSyncPreview = {
  '21': {
    in_sync: false,
    field_diffs: [{ field: 'ai_provider', source: 'gemini', target: 'groq' }],
    added_goal_links: [],
    removed_goal_links: [],
    sibling_account_id: 2,
    sibling_account_name: 'Coinbase Live',
  },
}

describe('SyncScheduleModal scope', () => {
  it('offers All / Definition only / Items only for schedules too', async () => {
    const fetchPreview = vi.fn().mockResolvedValue({})
    render(
      <SyncScheduleModal
        isOpen
        schedule={{ id: 20, name: 'Weekly Report', account_id: 1 } as ReportSchedule}
        siblings={[{ id: 21, name: 'Twin Sched', account_id: 1 } as ReportSchedule]}
        accounts={accounts}
        onClose={() => {}}
        onSubmit={() => {}}
        fetchPreview={fetchPreview}
      />,
    )
    await settlePreview()
    expect(screen.getByLabelText(/^all$/i)).toBeInTheDocument()
    expect(screen.getByLabelText(/definition only/i)).toBeInTheDocument()
    expect(screen.getByLabelText(/items only/i)).toBeInTheDocument()
  })

  it('labels the ai_provider delta with both account names, not a bare arrow', async () => {
    const fetchPreview = vi.fn().mockResolvedValue(driftedSchedulePreview)
    render(
      <SyncScheduleModal
        isOpen
        schedule={{ id: 20, name: 'Weekly Report', account_id: 1 } as ReportSchedule}
        siblings={[{ id: 21, name: 'Twin Sched', account_id: 2 } as ReportSchedule]}
        accounts={accounts}
        onClose={() => {}}
        onSubmit={() => {}}
        fetchPreview={fetchPreview}
      />,
    )
    expect(
      await screen.findByText(/ai_provider — Paper: gemini, Coinbase Live: groq/),
    ).toBeInTheDocument()
  })
})
