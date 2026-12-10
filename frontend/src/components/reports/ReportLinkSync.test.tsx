import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import {
  clearCachedDeltas,
  getCachedDelta,
  setCachedDelta,
} from '../shared/syncPreviewDelta'
import type { Account } from '../../../contexts/AccountContext'
import type { ReportGoal, ReportSchedule } from '../../../types'
import {
  isLiveAccount,
  isReportLinked,
  linkedAccountNames,
  linkTooltipText,
  defaultSyncTargetIds,
  syncRequiresTypedConfirm,
} from './reportLinkUtils'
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
const otherPaperAcc = {
  id: 3,
  name: 'Second Paper',
  is_active: true,
  is_paper_trading: true,
} as Account
const accounts = [paperAcc, liveAcc, otherPaperAcc]

const baseGoal = {
  id: 10,
  name: 'Retire Early',
  account_id: 1,
  link_group_id: 'grp-1',
  linked_account_ids: [1, 2],
  in_sync: true,
} as ReportGoal

const baseSchedule = {
  id: 20,
  name: 'Weekly Report',
  account_id: 1,
  link_group_id: 'grp-s',
  linked_account_ids: [1, 2],
  in_sync: true,
} as ReportSchedule

describe('reportLinkUtils', () => {
  it('treats paper accounts as not live and live accounts as live', () => {
    expect(isLiveAccount(accounts, 1)).toBe(false)
    expect(isLiveAccount(accounts, 2)).toBe(true)
  })

  it('treats an unknown account as live (fail closed)', () => {
    expect(isLiveAccount(accounts, 999)).toBe(true)
  })

  it('detects linked goals and schedules', () => {
    expect(isReportLinked(baseGoal)).toBe(true)
    expect(isReportLinked(baseSchedule)).toBe(true)
    expect(isReportLinked({ ...baseGoal, link_group_id: null })).toBe(true)
    expect(
      isReportLinked({ ...baseGoal, link_group_id: null, linked_account_ids: [] }),
    ).toBe(false)
  })

  it('resolves linked account names by id', () => {
    expect(linkedAccountNames(baseGoal, accounts)).toEqual([
      'Paper',
      'Coinbase Live',
    ])
  })

  it('builds an in-sync tooltip naming accounts', () => {
    expect(linkTooltipText(baseGoal, accounts)).toBe(
      'In sync with Paper, Coinbase Live',
    )
  })

  it('builds an out-of-sync tooltip naming accounts', () => {
    expect(linkTooltipText({ ...baseGoal, in_sync: false }, accounts)).toBe(
      'Out of sync with Paper, Coinbase Live',
    )
  })

  it('returns null tooltip for an unlinked item', () => {
    const goal = { ...baseGoal, link_group_id: null, linked_account_ids: [] }
    expect(linkTooltipText(goal, accounts)).toBeNull()
  })

  it('defaults sync targets to all siblings', () => {
    expect(defaultSyncTargetIds([{ id: 11 }, { id: 12 }])).toEqual([11, 12])
  })

  it('requires typed confirm when a selected target is live', () => {
    const siblings = [
      { id: 11, account_id: 1 },
      { id: 12, account_id: 2 },
    ]
    expect(syncRequiresTypedConfirm(siblings, [11, 12], accounts)).toBe(true)
    expect(syncRequiresTypedConfirm(siblings, [11], accounts)).toBe(false)
  })

  it('uses standard confirm for live->paper direction', () => {
    const siblings = [{ id: 11, account_id: 1 }]
    expect(syncRequiresTypedConfirm(siblings, [11], accounts)).toBe(false)
  })
})

describe('ReportLinkBadge', () => {
  it('hover tooltip shows names and in-sync drift state', () => {
    render(<ReportLinkBadge item={baseGoal} kind="goal" accounts={accounts} />)
    const badge = screen.getByTestId('report-link-badge')
    expect(badge).toHaveAttribute('title', 'In sync with Paper, Coinbase Live')
  })

  it('names accounts and drift state for schedules too', () => {
    render(
      <ReportLinkBadge
        item={{ ...baseSchedule, in_sync: false }}
        kind="schedule"
        accounts={accounts}
      />,
    )
    expect(screen.getByTestId('report-link-badge')).toHaveAttribute(
      'title',
      'Out of sync with Paper, Coinbase Live',
    )
  })

  it('renders nothing for an unlinked item', () => {
    const goal = { ...baseGoal, link_group_id: null, linked_account_ids: [] }
    const { container } = render(
      <ReportLinkBadge item={goal} accounts={accounts} />,
    )
    expect(container).toBeEmptyDOMElement()
  })

  it('renders a yellow chain when drifted', () => {
    render(
      <ReportLinkBadge
        item={{ ...baseGoal, in_sync: false }}
        kind="goal"
        accounts={accounts}
      />,
    )
    const badge = screen.getByTestId('report-link-badge')
    expect(badge.className).toMatch(/text-yellow-400/)
    expect(badge).toHaveAttribute(
      'title',
      'Out of sync with Paper, Coinbase Live',
    )
  })

  it('renders a neutral chain when in sync', () => {
    render(<ReportLinkBadge item={baseGoal} kind="goal" accounts={accounts} />)
    const badge = screen.getByTestId('report-link-badge')
    expect(badge.className).toMatch(/text-slate-400/)
    expect(badge.className).not.toMatch(/text-yellow-400/)
    expect(badge).toHaveAttribute('title', 'In sync with Paper, Coinbase Live')
  })
})

describe('delta cache invalidation', () => {
  beforeEach(() => {
    clearCachedDeltas()
  })

  it('clears every cached hover delta when called without a prefix', () => {
    setCachedDelta('goal:10', 'goal drift')
    setCachedDelta('schedule:20', 'schedule drift')
    setCachedDelta('bot:10', 'bot drift')
    clearCachedDeltas()
    expect(getCachedDelta('goal:10')).toBeUndefined()
    expect(getCachedDelta('schedule:20')).toBeUndefined()
    expect(getCachedDelta('bot:10')).toBeUndefined()
  })

  it('clears only keys with the given prefix', () => {
    setCachedDelta('goal:10', 'goal drift')
    setCachedDelta('bot:10', 'bot drift')
    clearCachedDeltas('goal:')
    expect(getCachedDelta('goal:10')).toBeUndefined()
    expect(getCachedDelta('bot:10')).toBe('bot drift')
  })

  it('hover serves the cached delta without refetching', () => {
    setCachedDelta('goal:10', 'stale drift')
    const fetchPreview = vi.fn().mockResolvedValue({})
    render(
      <ReportLinkBadge
        item={{ ...baseGoal, in_sync: false }}
        kind="goal"
        fetchPreview={fetchPreview}
        accounts={accounts}
      />,
    )
    fireEvent.mouseEnter(screen.getByTestId('report-link-badge'))
    expect(fetchPreview).not.toHaveBeenCalled()
    expect(screen.getByTestId('report-link-badge')).toHaveAttribute(
      'title',
      'stale drift',
    )
  })

  it('hover refetches after the cache is cleared', async () => {
    setCachedDelta('goal:10', 'stale drift')
    clearCachedDeltas()
    const fetchPreview = vi.fn().mockResolvedValue({})
    render(
      <ReportLinkBadge
        item={{ ...baseGoal, in_sync: false }}
        kind="goal"
        fetchPreview={fetchPreview}
        accounts={accounts}
      />,
    )
    fireEvent.mouseEnter(screen.getByTestId('report-link-badge'))
    await waitFor(() => {
      expect(fetchPreview).toHaveBeenCalledWith(10, 'all')
    })
  })
})

describe('ReportLinkBadge labeled hover', () => {
  const paperTradingAcc = {
    id: 1,
    name: 'Paper Trading',
    is_active: true,
    is_paper_trading: true,
  } as Account
  const mainAcc = {
    id: 2,
    name: 'Main',
    is_active: true,
    is_paper_trading: true,
  } as Account
  const hoverAccounts = [paperTradingAcc, mainAcc]
  const driftedGoal = {
    id: 10,
    name: 'AI Summary',
    account_id: 1,
    link_group_id: 'grp-1',
    linked_account_ids: [1, 2],
    in_sync: false,
  } as ReportGoal
  const driftEntry = {
    in_sync: false,
    field_diffs: [{ field: 'ai_provider', source: 'gemini', target: 'groq' }],
    added_items: [],
    removed_items: [],
    changed_items: [],
    sibling_account_id: 2,
    sibling_account_name: 'Main',
  }
  const driftPreview = { 21: driftEntry }

  beforeEach(() => {
    clearCachedDeltas()
  })

  it('test_hover_field_diff_labels_both_account_ends', async () => {
    const fetchPreview = vi.fn().mockResolvedValue(driftPreview)
    render(
      <ReportLinkBadge
        item={driftedGoal}
        kind="goal"
        fetchPreview={fetchPreview}
        accounts={hoverAccounts}
      />,
    )
    fireEvent.mouseEnter(screen.getByTestId('report-link-badge'))
    await waitFor(() => {
      expect(screen.getByTestId('report-link-badge')).toHaveAttribute(
        'title',
        'ai_provider — Paper Trading: gemini, Main: groq',
      )
    })
  })

  it('test_hover_field_diff_omits_direction_arrow', async () => {
    const fetchPreview = vi.fn().mockResolvedValue(driftPreview)
    render(
      <ReportLinkBadge
        item={driftedGoal}
        kind="goal"
        fetchPreview={fetchPreview}
        accounts={hoverAccounts}
      />,
    )
    fireEvent.mouseEnter(screen.getByTestId('report-link-badge'))
    await waitFor(() => {
      expect(fetchPreview).toHaveBeenCalledWith(10, 'all')
    })
    const title =
      screen.getByTestId('report-link-badge').getAttribute('title') ?? ''
    expect(title).not.toContain('→')
  })

  it('test_hover_missing_account_falls_back_to_account_label', async () => {
    const missingPreview = {
      21: {
        ...driftEntry,
        sibling_account_id: 99,
        sibling_account_name: 'Account 99',
      },
    }
    const fetchPreview = vi.fn().mockResolvedValue(missingPreview)
    render(
      <ReportLinkBadge
        item={driftedGoal}
        kind="goal"
        fetchPreview={fetchPreview}
        accounts={hoverAccounts}
      />,
    )
    fireEvent.mouseEnter(screen.getByTestId('report-link-badge'))
    await waitFor(() => {
      expect(screen.getByTestId('report-link-badge')).toHaveAttribute(
        'title',
        'ai_provider — Paper Trading: gemini, Account 99: groq',
      )
    })
  })
})

describe('SyncGoalModal', () => {
  const liveSibling = { id: 12, name: 'Twin Live', account_id: 2 } as ReportGoal
  const paperSibling = {
    id: 11,
    name: 'Twin Paper',
    account_id: 1,
  } as ReportGoal

  it('states push direction and defaults to all siblings', () => {
    render(
      <SyncGoalModal
        isOpen
        goal={baseGoal}
        siblings={[paperSibling, liveSibling]}
        accounts={accounts}
        onClose={() => {}}
        onSubmit={() => {}}
      />,
    )
    expect(screen.getByText(/this goal → chosen siblings/i)).toBeInTheDocument()
    const boxes = screen.getAllByRole('checkbox') as HTMLInputElement[]
    expect(boxes.length).toBe(2)
    expect(boxes.every((b) => b.checked)).toBe(true)
  })

  it('paper->live requires typing the goal name to confirm', () => {
    const onSubmit = vi.fn()
    render(
      <SyncGoalModal
        isOpen
        goal={baseGoal}
        siblings={[liveSibling]}
        accounts={accounts}
        onClose={() => {}}
        onSubmit={onSubmit}
      />,
    )
    const confirmBtn = screen.getByRole('button', { name: /push config/i })
    expect(confirmBtn).toBeDisabled()
    fireEvent.change(screen.getByLabelText(/type "retire early" to confirm/i), {
      target: { value: 'Wrong' },
    })
    expect(confirmBtn).toBeDisabled()
    fireEvent.change(screen.getByLabelText(/type "retire early" to confirm/i), {
      target: { value: 'Retire Early' },
    })
    expect(confirmBtn).not.toBeDisabled()
    fireEvent.click(confirmBtn)
    expect(onSubmit).toHaveBeenCalledWith([12], true, 'all')
  })

  it('paper->paper uses a standard confirm without typing', () => {
    const onSubmit = vi.fn()
    render(
      <SyncGoalModal
        isOpen
        goal={baseGoal}
        siblings={[paperSibling]}
        accounts={accounts}
        onClose={() => {}}
        onSubmit={onSubmit}
      />,
    )
    expect(
      screen.queryByLabelText(/type "retire early" to confirm/i),
    ).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /push config/i }))
    expect(onSubmit).toHaveBeenCalledWith([11], false, 'all')
  })
})

describe('SyncScheduleModal', () => {
  const liveSibling = {
    id: 22,
    name: 'Twin Live Sched',
    account_id: 2,
  } as ReportSchedule
  const paperSibling = {
    id: 21,
    name: 'Twin Paper Sched',
    account_id: 1,
  } as ReportSchedule

  it('states push direction and defaults to all siblings', () => {
    render(
      <SyncScheduleModal
        isOpen
        schedule={baseSchedule}
        siblings={[paperSibling, liveSibling]}
        accounts={accounts}
        onClose={() => {}}
        onSubmit={() => {}}
      />,
    )
    expect(
      screen.getByText(/this schedule → chosen siblings/i),
    ).toBeInTheDocument()
    const boxes = screen.getAllByRole('checkbox') as HTMLInputElement[]
    expect(boxes.length).toBe(2)
    expect(boxes.every((b) => b.checked)).toBe(true)
  })

  it('toward live requires typing the schedule name to confirm', () => {
    const onSubmit = vi.fn()
    render(
      <SyncScheduleModal
        isOpen
        schedule={baseSchedule}
        siblings={[liveSibling]}
        accounts={accounts}
        onClose={() => {}}
        onSubmit={onSubmit}
      />,
    )
    const confirmBtn = screen.getByRole('button', { name: /push config/i })
    expect(confirmBtn).toBeDisabled()
    fireEvent.change(
      screen.getByLabelText(/type "weekly report" to confirm/i),
      { target: { value: 'Weekly Report' } },
    )
    fireEvent.click(confirmBtn)
    expect(onSubmit).toHaveBeenCalledWith([22], true, 'all')
  })

  it('toward paper uses a standard confirm without typing', () => {
    const onSubmit = vi.fn()
    render(
      <SyncScheduleModal
        isOpen
        schedule={baseSchedule}
        siblings={[paperSibling]}
        accounts={accounts}
        onClose={() => {}}
        onSubmit={onSubmit}
      />,
    )
    expect(
      screen.queryByLabelText(/type "weekly report" to confirm/i),
    ).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /push config/i }))
    expect(onSubmit).toHaveBeenCalledWith([21], false, 'all')
  })
})
