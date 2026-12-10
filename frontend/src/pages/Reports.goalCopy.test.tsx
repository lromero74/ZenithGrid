import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, test, vi } from 'vitest'
import type { Account } from '../contexts/AccountContext'
import type { ReportGoal } from '../types'
import {
  clearCachedDeltas,
  getCachedDelta,
  setCachedDelta,
} from '../components/shared/syncPreviewDelta'
import Reports from './Reports'

const {
  mockUseAccount,
  mockUsePermission,
  mockAddToast,
  mockConfirm,
  mockReportsApi,
} = vi.hoisted(() => ({
  mockUseAccount: vi.fn(),
  mockUsePermission: vi.fn(),
  mockAddToast: vi.fn(),
  mockConfirm: vi.fn(),
  mockReportsApi: {
    getGoals: vi.fn(),
    createGoal: vi.fn(),
    updateGoal: vi.fn(),
    deleteGoal: vi.fn(),
    copyGoalToAccount: vi.fn(),
    linkGoalToAccount: vi.fn(),
    unlinkGoal: vi.fn(),
    unlinkSchedule: vi.fn(),
    syncGoalToLinked: vi.fn(),
    syncScheduleToLinked: vi.fn(),
    getGoalSyncPreview: vi.fn().mockResolvedValue({}),
    getScheduleSyncPreview: vi.fn().mockResolvedValue({}),
    copyScheduleToAccount: vi.fn(),
    getSchedules: vi.fn(),
    createSchedule: vi.fn(),
    updateSchedule: vi.fn(),
    deleteSchedule: vi.fn(),
    getHistory: vi.fn(),
    generateReport: vi.fn(),
    previewReport: vi.fn(),
    deleteReport: vi.fn(),
    bulkDeleteReports: vi.fn(),
    downloadPdf: vi.fn(),
    getReport: vi.fn(),
  },
}))

vi.mock('../contexts/AccountContext', () => ({
  useAccount: () => mockUseAccount(),
}))

vi.mock('../hooks/usePermission', () => ({
  usePermission: () => mockUsePermission(),
}))

vi.mock('../contexts/NotificationContext', () => ({
  useNotifications: () => ({ addToast: mockAddToast }),
}))

vi.mock('../contexts/ConfirmContext', () => ({
  useConfirm: () => mockConfirm,
}))

vi.mock('../services/api', () => ({
  reportsApi: mockReportsApi,
}))

vi.mock('../components/reports/GoalForm', () => ({
  GoalForm: () => null,
}))

vi.mock('../components/reports/ScheduleForm', () => ({
  ScheduleForm: () => null,
}))

vi.mock('../components/reports/ReportViewModal', () => ({
  ReportViewModal: () => null,
}))

vi.mock('../components/reports/GoalTrendChart', () => ({
  GoalTrendChart: () => null,
}))

vi.mock('../components/reports/ExpenseItemsEditor', () => ({
  ExpenseItemsEditor: () => null,
}))

const LIVE_ACCOUNT: Account = {
  id: 1,
  name: 'Coinbase (Primary)',
  type: 'cex',
  is_default: true,
  is_active: true,
  is_paper_trading: false,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
}

const PAPER_ACCOUNT: Account = {
  id: 3,
  name: 'Paper Trading',
  type: 'cex',
  is_default: false,
  is_active: true,
  is_paper_trading: true,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
}

const DEX_ACCOUNT: Account = {
  id: 2,
  name: 'My MetaMask Wallet',
  type: 'dex',
  is_default: false,
  is_active: true,
  is_paper_trading: false,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
}

const SAMPLE_GOAL: ReportGoal = {
  id: 4,
  account_id: 1,
  name: 'Make Employment Optional',
  target_type: 'expenses',
  target_currency: 'USD',
  target_value: 4322.27,
  expense_period: 'monthly',
  time_horizon_months: 27,
  start_date: '2026-09-14T00:00:00',
  target_date: '2028-12-31T23:59:59',
  is_active: true,
  achieved_at: null,
  created_at: '2026-02-22T16:08:30',
}

function renderReports() {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: false } },
  })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={['/reports?tab=goals']}>
        <Reports />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('Reports goal copy to account', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockUsePermission.mockReturnValue(true)
    mockReportsApi.getGoals.mockResolvedValue([SAMPLE_GOAL])
    mockReportsApi.getSchedules.mockResolvedValue([])
    mockReportsApi.getHistory.mockResolvedValue({ total: 0, reports: [] })
    mockReportsApi.copyGoalToAccount.mockResolvedValue({
      ...SAMPLE_GOAL,
      id: 22,
      account_id: 3,
    })
  })

  test('single target opens modal so schedule-less goals can be linked', async () => {
    mockUseAccount.mockReturnValue({
      accounts: [LIVE_ACCOUNT, PAPER_ACCOUNT],
      selectedAccount: LIVE_ACCOUNT,
    })

    renderReports()

    const copyBtn = await screen.findByRole('button', { name: /Copy to Paper Trading/i })
    fireEvent.click(copyBtn)

    expect(await screen.findByText('Copy Goal')).toBeInTheDocument()
    expect(mockReportsApi.copyGoalToAccount).not.toHaveBeenCalled()
  })

  test('opens dropdown with paired account first when multiple target accounts exist', async () => {
    mockUseAccount.mockReturnValue({
      accounts: [LIVE_ACCOUNT, DEX_ACCOUNT, PAPER_ACCOUNT],
      selectedAccount: LIVE_ACCOUNT,
    })

    renderReports()

    const menuBtn = await screen.findByRole('button', { name: /Copy goal to another account/i })
    fireEvent.click(menuBtn)

    const paperOption = await screen.findByRole('button', { name: /Copy to Paper Trading/i })
    expect(paperOption).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Copy to My MetaMask Wallet/i })).toBeInTheDocument()

    fireEvent.click(paperOption)

    expect(await screen.findByText('Copy Goal')).toBeInTheDocument()
    expect(mockReportsApi.copyGoalToAccount).not.toHaveBeenCalled()
  })

  test('schedule-less goal opens modal and linking submits linkMode=true', async () => {
    mockUseAccount.mockReturnValue({
      accounts: [LIVE_ACCOUNT, PAPER_ACCOUNT],
      selectedAccount: LIVE_ACCOUNT,
    })
    mockReportsApi.getSchedules.mockResolvedValue([])

    renderReports()

    const copyBtn = await screen.findByRole('button', { name: /Copy to Paper Trading/i })
    fireEvent.click(copyBtn)

    expect(await screen.findByText('Copy Goal')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Link \(manual sync\)/i }))
    fireEvent.click(screen.getByRole('button', { name: /Link Goal/i }))

    await waitFor(() => {
      expect(mockReportsApi.copyGoalToAccount).toHaveBeenCalledWith(4, 3, {
        link: true,
      })
    })
  })

  test('hides copy button for read-only shadow accounts', async () => {
    mockUseAccount.mockReturnValue({
      accounts: [{ ...LIVE_ACCOUNT, membership_role: 'shadow' }, PAPER_ACCOUNT],
      selectedAccount: { ...LIVE_ACCOUNT, membership_role: 'shadow' },
    })

    renderReports()

    await screen.findByText('Make Employment Optional')
    expect(screen.queryByRole('button', { name: /Copy/i })).not.toBeInTheDocument()
  })

  test('opens modal with related schedules when goal is linked to schedules', async () => {
    mockUseAccount.mockReturnValue({
      accounts: [LIVE_ACCOUNT, PAPER_ACCOUNT],
      selectedAccount: LIVE_ACCOUNT,
    })
    mockReportsApi.getSchedules.mockResolvedValue([
      {
        id: 5,
        name: 'Weekly Report',
        periodicity: 'Weekly (Monday)',
        schedule_type: 'weekly',
        is_enabled: true,
        goal_ids: [4],
      },
      {
        id: 6,
        name: 'Unrelated Schedule',
        periodicity: 'Monthly',
        schedule_type: 'monthly',
        is_enabled: true,
        goal_ids: [99],
      },
    ])
    mockReportsApi.copyGoalToAccount.mockResolvedValue({
      ...SAMPLE_GOAL,
      id: 22,
      account_id: 3,
      copied_schedules: [{ id: 25, name: 'Weekly Report' }],
    })

    renderReports()

    const copyBtn = await screen.findByRole('button', { name: /Copy to Paper Trading/i })
    fireEvent.click(copyBtn)

    expect(await screen.findByText('Copy Goal')).toBeInTheDocument()
    const schedCheckbox = screen.getByRole('checkbox', { name: /Weekly Report/i })
    expect(schedCheckbox).not.toBeChecked()
    expect(screen.queryByText('Unrelated Schedule')).not.toBeInTheDocument()

    fireEvent.click(schedCheckbox)
    expect(schedCheckbox).toBeChecked()

    fireEvent.click(screen.getByRole('button', { name: /Copy Goal & 1 Schedule/i }))

    await waitFor(() => {
      expect(mockReportsApi.copyGoalToAccount).toHaveBeenCalledWith(4, 3, {
        scheduleIds: [5],
      })
    })
    await waitFor(() => {
      expect(mockAddToast).toHaveBeenCalledWith(
        expect.objectContaining({
          type: 'success',
          title: 'Goal copied',
          message: expect.stringContaining('1 schedule'),
        }),
      )
    })
  })

  test('goal unlink asks for confirmation, then unlinks on accept', async () => {
    mockUseAccount.mockReturnValue({
      accounts: [LIVE_ACCOUNT, PAPER_ACCOUNT],
      selectedAccount: LIVE_ACCOUNT,
    })
    mockReportsApi.getGoals.mockResolvedValue([
      { ...SAMPLE_GOAL, link_group_id: 'grp-1', linked_account_ids: [3] },
    ])
    mockConfirm.mockResolvedValue(true)
    mockReportsApi.unlinkGoal.mockResolvedValue({ ...SAMPLE_GOAL })

    renderReports()

    const badge = await screen.findByTestId('report-link-badge')
    expect(badge).toHaveAttribute('title', 'In sync with Paper Trading')
    fireEvent.click(
      screen.getByRole('button', { name: /Unlink .* from other accounts/i }),
    )

    await waitFor(() => {
      expect(mockConfirm).toHaveBeenCalledWith(
        expect.objectContaining({
          title: 'Unlink goal',
          variant: 'danger',
          confirmLabel: 'Unlink',
        }),
      )
    })
    expect(mockConfirm.mock.calls[0][0].message).toContain('Make Employment Optional')
    expect(mockConfirm.mock.calls[0][0].message).toContain('Paper Trading')
    await waitFor(() => {
      expect(mockReportsApi.unlinkGoal).toHaveBeenCalledWith(4)
    })
  })

  test('goal unlink does nothing when the confirm is cancelled', async () => {
    mockUseAccount.mockReturnValue({
      accounts: [LIVE_ACCOUNT, PAPER_ACCOUNT],
      selectedAccount: LIVE_ACCOUNT,
    })
    mockReportsApi.getGoals.mockResolvedValue([
      { ...SAMPLE_GOAL, link_group_id: 'grp-1', linked_account_ids: [3] },
    ])
    mockConfirm.mockResolvedValue(false)
    mockReportsApi.unlinkGoal.mockResolvedValue({ ...SAMPLE_GOAL })

    renderReports()

    fireEvent.click(
      await screen.findByRole('button', { name: /Unlink .* from other accounts/i }),
    )

    await waitFor(() => {
      expect(mockConfirm).toHaveBeenCalled()
    })
    expect(mockReportsApi.unlinkGoal).not.toHaveBeenCalled()
  })

  test('delete dialog offers delete-linked choice for linked goals', async () => {
    mockUseAccount.mockReturnValue({
      accounts: [LIVE_ACCOUNT, PAPER_ACCOUNT],
      selectedAccount: LIVE_ACCOUNT,
    })
    mockReportsApi.getGoals.mockResolvedValue([
      { ...SAMPLE_GOAL, link_group_id: 'grp-1', linked_account_ids: [3] },
    ])
    mockReportsApi.deleteGoal.mockResolvedValue({ detail: 'Goal deleted' })

    renderReports()
    await screen.findByText('Make Employment Optional')

    fireEvent.click(screen.getByTitle('Delete'))
    expect(
      await screen.findByText(/Also delete 1 linked goal on other account/i),
    ).toBeInTheDocument()

    fireEvent.click(screen.getByRole('checkbox', { name: /Also delete/i }))
    fireEvent.click(screen.getByRole('button', { name: /Delete All/i }))

    await waitFor(() => {
      expect(mockReportsApi.deleteGoal).toHaveBeenCalledWith(4, true)
    })
  })

  test('delete dialog detaches unlinked goals without the checkbox', async () => {
    mockUseAccount.mockReturnValue({
      accounts: [LIVE_ACCOUNT, PAPER_ACCOUNT],
      selectedAccount: LIVE_ACCOUNT,
    })
    mockReportsApi.deleteGoal.mockResolvedValue({ detail: 'Goal deleted' })

    renderReports()
    await screen.findByText('Make Employment Optional')
    expect(screen.queryByText(/Linked/i)).not.toBeInTheDocument()

    fireEvent.click(screen.getByTitle('Delete'))
    await screen.findByRole('button', { name: /Delete this only/i })
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Delete this only/i }))

    await waitFor(() => {
      expect(mockReportsApi.deleteGoal).toHaveBeenCalledWith(4, false)
    })
  })
})

describe('Reports schedule links', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockUsePermission.mockReturnValue(true)
    mockUseAccount.mockReturnValue({
      accounts: [LIVE_ACCOUNT, PAPER_ACCOUNT],
      selectedAccount: LIVE_ACCOUNT,
    })
    mockReportsApi.getGoals.mockResolvedValue([])
    mockReportsApi.getHistory.mockResolvedValue({ total: 0, reports: [] })
  })

  function renderSchedulesTab() {
    const qc = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: false } },
    })
    return render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={['/reports?tab=schedules']}>
          <Reports />
        </MemoryRouter>
      </QueryClientProvider>,
    )
  }

  const SAMPLE_SCHEDULE = {
    id: 5,
    name: 'Weekly Report',
    periodicity: 'Weekly (Monday)',
    schedule_type: 'weekly',
    is_enabled: true,
    recipients: [],
    goal_ids: [4],
    link_group_id: 'grp-s',
    linked_account_ids: [3],
  }

  test('schedule unlink asks for confirmation, then unlinks on accept', async () => {
    mockReportsApi.getSchedules.mockResolvedValue([SAMPLE_SCHEDULE])
    mockConfirm.mockResolvedValue(true)
    mockReportsApi.unlinkSchedule.mockResolvedValue(SAMPLE_SCHEDULE)

    renderSchedulesTab()

    const badge = await screen.findByTestId('report-link-badge')
    expect(badge).toHaveAttribute('title', 'In sync with Paper Trading')

    fireEvent.click(
      screen.getByRole('button', { name: /Unlink .* from other accounts/i }),
    )

    await waitFor(() => {
      expect(mockConfirm).toHaveBeenCalledWith(
        expect.objectContaining({
          title: 'Unlink schedule',
          variant: 'danger',
          confirmLabel: 'Unlink',
        }),
      )
    })
    expect(mockConfirm.mock.calls[0][0].message).toContain('Weekly Report')
    expect(mockConfirm.mock.calls[0][0].message).toContain('Paper Trading')
    await waitFor(() => {
      expect(mockReportsApi.unlinkSchedule).toHaveBeenCalledWith(5)
    })
  })

  test('schedule unlink does nothing when the confirm is cancelled', async () => {
    mockReportsApi.getSchedules.mockResolvedValue([SAMPLE_SCHEDULE])
    mockConfirm.mockResolvedValue(false)
    mockReportsApi.unlinkSchedule.mockResolvedValue(SAMPLE_SCHEDULE)

    renderSchedulesTab()

    fireEvent.click(
      await screen.findByRole('button', { name: /Unlink .* from other accounts/i }),
    )

    await waitFor(() => {
      expect(mockConfirm).toHaveBeenCalled()
    })
    expect(mockReportsApi.unlinkSchedule).not.toHaveBeenCalled()
  })

  test('linked schedule shows badge and delete-linked choice', async () => {
    mockReportsApi.getSchedules.mockResolvedValue([SAMPLE_SCHEDULE])
    mockReportsApi.deleteSchedule.mockResolvedValue({ detail: 'Schedule deleted' })

    renderSchedulesTab()

    const badge = await screen.findByTestId('report-link-badge')
    expect(badge).toHaveAttribute('title', 'In sync with Paper Trading')

    fireEvent.click(screen.getByTitle('Delete'))
    expect(
      await screen.findByText(/Also delete 1 linked schedule on other account/i),
    ).toBeInTheDocument()

    fireEvent.click(screen.getByRole('checkbox', { name: /Also delete/i }))
    fireEvent.click(screen.getByRole('button', { name: /Delete All/i }))

    await waitFor(() => {
      expect(mockReportsApi.deleteSchedule).toHaveBeenCalledWith(5, true)
    })
  })
})

describe('Reports manual sync to linked', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockUsePermission.mockReturnValue(true)
    mockUseAccount.mockReturnValue({
      accounts: [LIVE_ACCOUNT, PAPER_ACCOUNT],
      selectedAccount: LIVE_ACCOUNT,
    })
    mockReportsApi.getHistory.mockResolvedValue({ total: 0, reports: [] })
    mockReportsApi.getSchedules.mockResolvedValue([])
  })

  const LINKED_GOAL = {
    ...SAMPLE_GOAL,
    link_group_id: 'grp-1',
    linked_account_ids: [3],
    in_sync: false,
  }
  const SIBLING_GOAL = {
    ...SAMPLE_GOAL,
    id: 22,
    account_id: 3,
    link_group_id: 'grp-1',
    linked_account_ids: [1],
    in_sync: false,
  }

  test('linked badge hover names accounts plus drift state', async () => {
    mockReportsApi.getGoals.mockResolvedValue([LINKED_GOAL])

    renderReports()

    const badge = await screen.findByTestId('report-link-badge')
    expect(badge).toHaveAttribute('title', 'Out of sync with Paper Trading')
  })

  test('drifted goal card renders yellow chain badge, no purple pill', async () => {
    mockReportsApi.getGoals.mockResolvedValue([LINKED_GOAL])

    renderReports()

    const badge = await screen.findByTestId('report-link-badge')
    expect(badge).toHaveAttribute('title', 'Out of sync with Paper Trading')
    expect(badge.className).toMatch(/text-yellow-400/)
    expect(screen.queryByText(/Linked ·/)).not.toBeInTheDocument()
  })

  test('in-sync goal card renders neutral chain badge', async () => {
    mockReportsApi.getGoals.mockResolvedValue([
      { ...LINKED_GOAL, in_sync: true },
    ])

    renderReports()

    const badge = await screen.findByTestId('report-link-badge')
    expect(badge).toHaveAttribute('title', 'In sync with Paper Trading')
    expect(badge.className).toMatch(/text-slate-400/)
  })

  test('goal unlink hover names the linked account', async () => {
    mockReportsApi.getGoals.mockResolvedValue([LINKED_GOAL])
    mockReportsApi.unlinkGoal.mockResolvedValue({ ...SAMPLE_GOAL })

    renderReports()

    expect(
      await screen.findByTitle('Unlink from Paper Trading'),
    ).toBeInTheDocument()
  })

  test('sync hover states push direction with sibling and account names', async () => {
    mockReportsApi.getGoals.mockResolvedValue([
      LINKED_GOAL,
      { ...SIBLING_GOAL, name: 'Paper Copy' },
    ])

    renderReports()

    expect(
      await screen.findByTitle(
        'Push this goal\'s settings to Paper Trading: "Paper Copy"',
      ),
    ).toBeInTheDocument()
  })

  test('linked goal card names the other end under the title', async () => {
    mockReportsApi.getGoals.mockResolvedValue([
      LINKED_GOAL,
      { ...SIBLING_GOAL, name: 'Paper Copy' },
    ])

    renderReports()

    expect(
      await screen.findByText('Linked to Paper Trading: "Paper Copy"'),
    ).toBeInTheDocument()
  })

  test('linked goal card collapses extra siblings to "+N more"', async () => {
    mockReportsApi.getGoals.mockResolvedValue([
      LINKED_GOAL,
      { ...SIBLING_GOAL, name: 'Paper Copy' },
      { ...SIBLING_GOAL, id: 23, name: 'Paper Copy 2' },
    ])

    renderReports()

    expect(
      await screen.findByText('Linked to Paper Trading: "Paper Copy" +1 more'),
    ).toBeInTheDocument()
  })

  test('sync button pushes to all siblings by default (paper target)', async () => {
    mockReportsApi.getGoals.mockResolvedValue([LINKED_GOAL, SIBLING_GOAL])
    mockReportsApi.syncGoalToLinked.mockResolvedValue(LINKED_GOAL)

    renderReports()

    const syncBtns = await screen.findAllByRole('button', {
      name: /Sync .* to linked accounts/i,
    })
    fireEvent.click(syncBtns[0])

    expect(
      await screen.findByText(/this goal → chosen siblings/i),
    ).toBeInTheDocument()
    const boxes = screen.getAllByRole('checkbox') as HTMLInputElement[]
    expect(boxes.length).toBe(1)
    expect(boxes[0].checked).toBe(true)

    fireEvent.click(screen.getByRole('button', { name: /Push Config/i }))

    await waitFor(() => {
      expect(mockReportsApi.syncGoalToLinked).toHaveBeenCalledWith(4, {
        targetGoalIds: [22],
        acknowledgeLiveRisk: false,
        scope: 'all',
      })
    })
  })

  test('sync toward live sibling requires typing the goal name', async () => {
    mockUseAccount.mockReturnValue({
      accounts: [LIVE_ACCOUNT, PAPER_ACCOUNT],
      selectedAccount: PAPER_ACCOUNT,
    })
    const paperGoal = { ...LINKED_GOAL, id: 22, account_id: 3 }
    const liveSibling = { ...SAMPLE_GOAL, link_group_id: 'grp-1' }
    mockReportsApi.getGoals.mockResolvedValue([paperGoal, liveSibling])
    mockReportsApi.syncGoalToLinked.mockResolvedValue(paperGoal)

    renderReports()

    const syncBtns = await screen.findAllByRole('button', {
      name: /Sync .* to linked accounts/i,
    })
    fireEvent.click(syncBtns[0])

    const pushBtn = await screen.findByRole('button', { name: /Push Config/i })
    expect(pushBtn).toBeDisabled()
    fireEvent.change(
      screen.getByLabelText(/type "make employment optional" to confirm/i),
      { target: { value: 'Make Employment Optional' } },
    )
    fireEvent.click(pushBtn)

    await waitFor(() => {
      expect(mockReportsApi.syncGoalToLinked).toHaveBeenCalledWith(22, {
        targetGoalIds: [4],
        acknowledgeLiveRisk: true,
        scope: 'all',
      })
    })
  })

  test('live-bound link requires the ack checkbox', async () => {
    mockUseAccount.mockReturnValue({
      accounts: [LIVE_ACCOUNT, PAPER_ACCOUNT],
      selectedAccount: PAPER_ACCOUNT,
    })
    mockReportsApi.getGoals.mockResolvedValue([
      { ...SAMPLE_GOAL, id: 22, account_id: 3 },
    ])
    mockReportsApi.copyGoalToAccount.mockResolvedValue({
      ...SAMPLE_GOAL,
      id: 23,
      account_id: 1,
    })

    renderReports()

    fireEvent.click(
      await screen.findByRole('button', { name: /Copy to Coinbase/i }),
    )
    expect(await screen.findByText('Copy Goal')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Link \(manual sync\)/i }))
    const submit = screen.getByRole('button', { name: /Link Goal/i })
    expect(submit).toBeDisabled()
    fireEvent.click(screen.getByLabelText(/copies to a live account/i))
    fireEvent.click(submit)

    await waitFor(() => {
      expect(mockReportsApi.copyGoalToAccount).toHaveBeenCalledWith(22, 1, {
        link: true,
        acknowledgeLiveRisk: true,
      })
    })
  })
})

describe('Reports schedule manual sync', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockUsePermission.mockReturnValue(true)
    mockUseAccount.mockReturnValue({
      accounts: [LIVE_ACCOUNT, PAPER_ACCOUNT],
      selectedAccount: LIVE_ACCOUNT,
    })
    mockReportsApi.getGoals.mockResolvedValue([])
    mockReportsApi.getHistory.mockResolvedValue({ total: 0, reports: [] })
  })

  function renderSchedulesTab() {
    const qc = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: false } },
    })
    return render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={['/reports?tab=schedules']}>
          <Reports />
        </MemoryRouter>
      </QueryClientProvider>,
    )
  }

  const LINKED_SCHEDULE = {
    id: 5,
    name: 'Weekly Report',
    periodicity: 'Weekly (Monday)',
    schedule_type: 'weekly',
    is_enabled: true,
    recipients: [],
    goal_ids: [4],
    link_group_id: 'grp-s',
    linked_account_ids: [3],
    in_sync: true,
  }
  const SIBLING_SCHEDULE = {
    ...LINKED_SCHEDULE,
    id: 25,
    account_id: 3,
  }

  test('schedule badge hover names accounts and sync pushes default-all', async () => {
    mockReportsApi.getSchedules.mockResolvedValue([
      LINKED_SCHEDULE,
      SIBLING_SCHEDULE,
    ])
    mockReportsApi.syncScheduleToLinked.mockResolvedValue(LINKED_SCHEDULE)

    renderSchedulesTab()

    const badges = await screen.findAllByTestId('report-link-badge')
    expect(badges[0]).toHaveAttribute('title', 'In sync with Paper Trading')
    expect(badges[0].className).toMatch(/text-slate-400/)
    expect(screen.queryByText(/Linked ·/)).not.toBeInTheDocument()

    fireEvent.click(
      screen.getAllByRole('button', { name: /Sync .* to linked accounts/i })[0],
    )
    expect(
      await screen.findByText(/this schedule → chosen siblings/i),
    ).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Push Config/i }))

    await waitFor(() => {
      expect(mockReportsApi.syncScheduleToLinked).toHaveBeenCalledWith(5, {
        targetScheduleIds: [25],
        acknowledgeLiveRisk: false,
        scope: 'all',
      })
    })
  })

  test('drifted schedule card renders yellow chain badge, no purple pill', async () => {
    mockReportsApi.getSchedules.mockResolvedValue([
      { ...LINKED_SCHEDULE, in_sync: false },
    ])

    renderSchedulesTab()

    const badge = await screen.findByTestId('report-link-badge')
    expect(badge).toHaveAttribute('title', 'Out of sync with Paper Trading')
    expect(badge.className).toMatch(/text-yellow-400/)
    expect(screen.queryByText(/Linked ·/)).not.toBeInTheDocument()
  })

  test('schedule unlink hover names the linked account', async () => {
    mockReportsApi.getSchedules.mockResolvedValue([LINKED_SCHEDULE])
    mockReportsApi.unlinkSchedule.mockResolvedValue(LINKED_SCHEDULE)

    renderSchedulesTab()

    expect(
      await screen.findByTitle('Unlink from Paper Trading'),
    ).toBeInTheDocument()
  })

  test('schedule sync hover states push direction with sibling names', async () => {
    mockReportsApi.getSchedules.mockResolvedValue([
      LINKED_SCHEDULE,
      { ...SIBLING_SCHEDULE, name: 'Paper Weekly' },
    ])

    renderSchedulesTab()

    expect(
      await screen.findByTitle(
        'Push this schedule\'s settings to Paper Trading: "Paper Weekly"',
      ),
    ).toBeInTheDocument()
  })

  test('linked schedule card names the other end under the title', async () => {
    mockReportsApi.getSchedules.mockResolvedValue([
      LINKED_SCHEDULE,
      { ...SIBLING_SCHEDULE, name: 'Paper Weekly' },
    ])

    renderSchedulesTab()

    expect(
      await screen.findByText('Linked to Paper Trading: "Paper Weekly"'),
    ).toBeInTheDocument()
  })
})

describe('Reports delta cache invalidation', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    clearCachedDeltas()
    mockUsePermission.mockReturnValue(true)
    mockUseAccount.mockReturnValue({
      accounts: [LIVE_ACCOUNT, PAPER_ACCOUNT],
      selectedAccount: LIVE_ACCOUNT,
    })
    mockReportsApi.getGoals.mockResolvedValue([])
    mockReportsApi.getSchedules.mockResolvedValue([])
    mockReportsApi.getHistory.mockResolvedValue({ total: 0, reports: [] })
  })

  const LINKED_GOAL = {
    ...SAMPLE_GOAL,
    link_group_id: 'grp-1',
    linked_account_ids: [3],
    in_sync: false,
  }
  const SIBLING_GOAL = {
    ...SAMPLE_GOAL,
    id: 22,
    account_id: 3,
    link_group_id: 'grp-1',
    linked_account_ids: [1],
    in_sync: false,
  }

  test('goal sync success clears cached hover deltas so hover refetches', async () => {
    mockReportsApi.getGoals.mockResolvedValue([LINKED_GOAL, SIBLING_GOAL])
    mockReportsApi.syncGoalToLinked.mockResolvedValue(LINKED_GOAL)
    setCachedDelta('goal:4', 'stale drift')

    renderReports()

    const syncBtns = await screen.findAllByRole('button', {
      name: /Sync .* to linked accounts/i,
    })
    fireEvent.click(syncBtns[0])
    fireEvent.click(screen.getByRole('button', { name: /Push Config/i }))

    await waitFor(() => {
      expect(mockReportsApi.syncGoalToLinked).toHaveBeenCalledWith(4, {
        targetGoalIds: [22],
        acknowledgeLiveRisk: false,
        scope: 'all',
      })
    })
    expect(getCachedDelta('goal:4')).toBeUndefined()
  })

  test('goal unlink success clears cached hover deltas so hover refetches', async () => {
    mockReportsApi.getGoals.mockResolvedValue([LINKED_GOAL])
    mockConfirm.mockResolvedValue(true)
    mockReportsApi.unlinkGoal.mockResolvedValue({ ...SAMPLE_GOAL })
    setCachedDelta('goal:4', 'stale drift')

    renderReports()

    fireEvent.click(
      await screen.findByRole('button', { name: /Unlink .* from other accounts/i }),
    )

    await waitFor(() => {
      expect(mockReportsApi.unlinkGoal).toHaveBeenCalledWith(4)
    })
    expect(getCachedDelta('goal:4')).toBeUndefined()
  })

  test('schedule unlink success clears cached hover deltas so hover refetches', async () => {
    mockReportsApi.getSchedules.mockResolvedValue([
      {
        id: 5,
        name: 'Weekly Report',
        periodicity: 'Weekly (Monday)',
        schedule_type: 'weekly',
        is_enabled: true,
        recipients: [],
        goal_ids: [4],
        link_group_id: 'grp-s',
        linked_account_ids: [3],
      },
    ])
    mockConfirm.mockResolvedValue(true)
    mockReportsApi.unlinkSchedule.mockResolvedValue({})
    setCachedDelta('schedule:5', 'stale drift')

    const qc = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: false } },
    })
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={['/reports?tab=schedules']}>
          <Reports />
        </MemoryRouter>
      </QueryClientProvider>,
    )

    fireEvent.click(
      await screen.findByRole('button', { name: /Unlink .* from other accounts/i }),
    )

    await waitFor(() => {
      expect(mockReportsApi.unlinkSchedule).toHaveBeenCalledWith(5)
    })
    expect(getCachedDelta('schedule:5')).toBeUndefined()
  })
})
