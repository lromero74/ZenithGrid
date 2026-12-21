/**
 * Regression test: report multi-selection must not survive an account switch.
 *
 * selectedReportIds used to be cleared only on history page change, so after
 * selecting reports on account A and switching to account B the bulk bar
 * stayed live over B's history and "Delete Selected" would delete A's
 * reports. The selection must clear whenever the account changes.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, test, vi } from 'vitest'
import type { Account } from '../contexts/AccountContext'
import type { ReportSummary } from '../types'
import Reports from './Reports'

const { mockUseAccount, mockUsePermission, mockReportsApi } = vi.hoisted(() => ({
  mockUseAccount: vi.fn(),
  mockUsePermission: vi.fn(),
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
  useNotifications: () => ({ addToast: vi.fn() }),
}))

vi.mock('../contexts/ConfirmContext', () => ({
  useConfirm: () => vi.fn().mockResolvedValue(false),
}))

vi.mock('../services/api', () => ({
  reportsApi: mockReportsApi,
}))

vi.mock('../components/reports/GoalForm', () => ({ GoalForm: () => null }))
vi.mock('../components/reports/ScheduleForm', () => ({ ScheduleForm: () => null }))
vi.mock('../components/reports/ReportViewModal', () => ({ ReportViewModal: () => null }))
vi.mock('../components/reports/GoalTrendChart', () => ({ GoalTrendChart: () => null }))
vi.mock('../components/reports/ExpenseItemsEditor', () => ({ ExpenseItemsEditor: () => null }))

const ACCOUNT_A: Account = {
  id: 1,
  name: 'Coinbase (Primary)',
  type: 'cex',
  is_default: true,
  is_active: true,
  is_paper_trading: false,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
}

const ACCOUNT_B: Account = {
  id: 3,
  name: 'Paper Trading',
  type: 'cex',
  is_default: false,
  is_active: true,
  is_paper_trading: true,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
}

function makeReport(id: number, accountId: number, name: string): ReportSummary {
  return {
    id,
    account_id: accountId,
    schedule_name: name,
    period_start: '2026-01-01',
    period_end: '2026-01-31',
    periodicity: 'monthly',
    delivery_status: 'delivered',
    delivered_at: '2026-02-01T00:00:00Z',
    generation_status: 'complete',
    has_pdf: false,
    created_at: '2026-02-01T00:00:00Z',
  }
}

describe('Reports selection across account switch', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockUsePermission.mockReturnValue(true)
    mockReportsApi.getGoals.mockResolvedValue([])
    mockReportsApi.getSchedules.mockResolvedValue([])
    mockReportsApi.getHistory.mockImplementation(
      async (_limit: number, _offset: number, _unused: unknown, accountId?: number) =>
        accountId === ACCOUNT_B.id
          ? { total: 1, reports: [makeReport(77, ACCOUNT_B.id, 'Paper Monthly')] }
          : { total: 1, reports: [makeReport(42, ACCOUNT_A.id, 'Live Monthly')] },
    )
  })

  test('clears the bulk selection when the selected account changes', async () => {
    mockUseAccount.mockReturnValue({
      accounts: [ACCOUNT_A, ACCOUNT_B],
      selectedAccount: ACCOUNT_A,
    })

    const qc = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: false } },
    })
    const tree = () => (
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={['/reports?tab=history']}>
          <Reports />
        </MemoryRouter>
      </QueryClientProvider>
    )
    const { rerender } = render(tree())

    // Select account A's report via its row toggle.
    const row = (await screen.findByText('Live Monthly')).closest('tr') as HTMLElement
    fireEvent.click(within(row).getAllByRole('button')[0])
    expect(await screen.findByText('1 selected')).toBeInTheDocument()

    // Switch accounts: B's history renders, A's selection must be gone.
    mockUseAccount.mockReturnValue({
      accounts: [ACCOUNT_A, ACCOUNT_B],
      selectedAccount: ACCOUNT_B,
    })
    rerender(tree())

    expect(await screen.findByText('Paper Monthly')).toBeInTheDocument()
    await waitFor(() => {
      expect(screen.queryByText(/selected/)).not.toBeInTheDocument()
    })
    expect(screen.queryByRole('button', { name: /Delete Selected/i })).not.toBeInTheDocument()
    expect(mockReportsApi.bulkDeleteReports).not.toHaveBeenCalled()
  })
})
