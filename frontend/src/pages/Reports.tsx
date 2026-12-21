import { useState, useCallback, useEffect } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import {
  Target, Calendar, FileText, Plus, Pencil, Trash2, Play, Eye, Download,
  CheckCircle, Clock, AlertCircle, ChevronLeft, ChevronRight, Receipt, Square, CheckSquare, TrendingUp,
  Pause, PlayCircle, Loader2, ArrowRightLeft, Unlink, RefreshCw
} from 'lucide-react'
import { useSearchParams } from 'react-router-dom'
import { reportsApi, type ReportSyncScope } from '../services/api'
import { useConfirm } from '../contexts/ConfirmContext'
import { useNotifications } from '../contexts/NotificationContext'
import { useAccount, type Account } from '../contexts/AccountContext'
import { usePermission } from '../hooks/usePermission'
import { GoalForm, type GoalFormData } from '../components/reports/GoalForm'
import { ScheduleForm, type ScheduleFormData } from '../components/reports/ScheduleForm'
import { ReportViewModal } from '../components/reports/ReportViewModal'
import { GoalProgressBar } from '../components/reports/GoalProgressBar'
import { GoalTrendChart } from '../components/reports/GoalTrendChart'
import { ExpenseItemsEditor } from '../components/reports/ExpenseItemsEditor'
import { CopyGoalModal } from '../components/reports/CopyGoalModal'
import { getCopyTargetAccounts } from '../components/reports/goalCopyHelpers'
import {
  ReportLinkBadge,
  SyncGoalModal,
  SyncScheduleModal,
} from '../components/reports/ReportSyncModals'
import { clearCachedDeltas } from '../components/shared/syncPreviewDelta'
import {
  isReportLinked,
  linkedAccountNames,
} from '../components/reports/reportLinkUtils'
import type { ReportGoal, ReportSchedule, ReportSummary } from '../types'
import { formatShortDate } from '../utils/dateFormat'

type TabId = 'goals' | 'schedules' | 'history'

const TABS: { id: TabId; label: string; icon: typeof Target }[] = [
  { id: 'goals', label: 'Goals', icon: Target },
  { id: 'schedules', label: 'Schedules', icon: Calendar },
  { id: 'history', label: 'Report History', icon: FileText },
]

const VALID_TABS = new Set<string>(['goals', 'schedules', 'history'])

// Pure utility functions hoisted to module scope (F15)
const formatDate = (iso: string | null) => {
  if (!iso) return '-'
  return formatShortDate(iso)
}

const formatDateTime = (iso: string | null) => {
  if (!iso) return '-'
  const d = new Date(iso)
  return formatShortDate(d) + ' ' + d.toLocaleTimeString('en-US', {
    hour: 'numeric', minute: '2-digit'
  })
}

const getStatusBadge = (status: string) => {
  switch (status) {
    case 'sent':
      return <span className="inline-flex items-center gap-1 text-xs text-emerald-400"><CheckCircle className="w-3 h-3" /> Sent</span>
    case 'pending':
      return <span className="inline-flex items-center gap-1 text-xs text-amber-400"><Clock className="w-3 h-3" /> Pending</span>
    case 'failed':
      return <span className="inline-flex items-center gap-1 text-xs text-red-400"><AlertCircle className="w-3 h-3" /> Failed</span>
    case 'manual':
      return <span className="inline-flex items-center gap-1 text-xs text-blue-400"><FileText className="w-3 h-3" /> Manual</span>
    default:
      return <span className="text-xs text-slate-400">{status}</span>
  }
}

// A report whose background generation has finished (or a legacy row with no
// generation_status) — only these are viewable/downloadable.
const isReportReady = (report: ReportSummary) =>
  report.generation_status !== 'pending' && report.generation_status !== 'failed'

// Generation state takes precedence over delivery state in the history list:
// a row is first "Generating…", then either its delivery badge or "Failed".
const getReportStatus = (report: ReportSummary) => {
  if (report.generation_status === 'pending') {
    return <span className="inline-flex items-center gap-1 text-xs text-amber-400"><Loader2 className="w-3 h-3 animate-spin" /> Generating…</span>
  }
  if (report.generation_status === 'failed') {
    return <span className="inline-flex items-center gap-1 text-xs text-red-400" title={report.generation_error || 'Generation failed'}><AlertCircle className="w-3 h-3" /> Failed</span>
  }
  return getStatusBadge(report.delivery_status)
}

/** A link sibling (goal or schedule): only its home account and name are needed. */
interface LinkSibling {
  account_id?: number | null
  name: string
}

/** Display name for an account id; unknown ids fail open with a stable label. */
const accountDisplayName = (
  accounts: Pick<Account, 'id' | 'name'>[],
  accountId: number | null | undefined,
): string => {
  if (accountId == null) return 'Unknown account'
  return accounts.find((a) => a.id === accountId)?.name ?? `Account ${accountId}`
}

/**
 * Sync-button hover: explicit push direction (this item → named siblings).
 * Falls back to linked account names when siblings aren't loaded.
 */
const syncPushTitle = (
  kind: 'goal' | 'schedule',
  siblings: LinkSibling[],
  accounts: Pick<Account, 'id' | 'name'>[],
  fallbackNames: string[],
): string => {
  const targets =
    siblings.length > 0
      ? siblings.map((s) => `${accountDisplayName(accounts, s.account_id)}: "${s.name}"`)
      : fallbackNames
  return `Push this ${kind}'s settings to ${targets.join(', ')}`
}

/**
 * One-line "other end" summary for a linked card: first sibling + "+N more".
 * Falls back to linked account names when siblings aren't loaded.
 */
const linkedOtherEndText = (
  siblings: LinkSibling[],
  accounts: Pick<Account, 'id' | 'name'>[],
  fallbackNames: string[],
): string | null => {
  if (siblings.length > 0) {
    const first = siblings[0]
    const rest = siblings.length > 1 ? ` +${siblings.length - 1} more` : ''
    const acct = accountDisplayName(accounts, first.account_id)
    return `Linked to ${acct}: "${first.name}"${rest}`
  }
  if (fallbackNames.length > 0) return `Linked to ${fallbackNames.join(', ')}`
  return null
}

const getTimeRemaining = (targetDate: string | null) => {
  if (!targetDate) return ''
  const now = new Date()
  const target = new Date(targetDate)
  const diffMs = target.getTime() - now.getTime()
  if (diffMs <= 0) return 'Past due'
  const days = Math.floor(diffMs / (1000 * 60 * 60 * 24))
  if (days > 365) return `${Math.floor(days / 365)}y ${Math.floor((days % 365) / 30)}m`
  if (days > 30) return `${Math.floor(days / 30)}m ${days % 30}d`
  return `${days}d`
}

export default function Reports() {
  const [searchParams, setSearchParams] = useSearchParams()
  const tabParam = searchParams.get('tab')
  const activeTab: TabId = (tabParam && VALID_TABS.has(tabParam) ? tabParam : 'goals') as TabId
  const queryClient = useQueryClient()
  const { accounts = [], selectedAccount } = useAccount()
  const canWriteReportsRaw = usePermission('reports', 'write')
  const canDeleteReportsRaw = usePermission('reports', 'delete')
  // Shadow members on shared accounts have read-only access regardless of RBAC permissions
  const isObserverAccount = selectedAccount?.membership_role === 'shadow'
  const canWriteReports = canWriteReportsRaw && !isObserverAccount
  const canDeleteReports = canDeleteReportsRaw && !isObserverAccount

  const confirm = useConfirm()
  const { addToast } = useNotifications()

  const setActiveTab = (tab: TabId) => {
    setSearchParams({ tab }, { replace: true })
  }

  // Goal state
  const [showGoalForm, setShowGoalForm] = useState(false)
  const [editingGoal, setEditingGoal] = useState<ReportGoal | null>(null)
  const [expenseEditorGoal, setExpenseEditorGoal] = useState<ReportGoal | null>(null)
  const [trendGoalId, setTrendGoalId] = useState<number | null>(null)
  const [openCopyMenuGoalId, setOpenCopyMenuGoalId] = useState<number | null>(null)
  const [copyModalState, setCopyModalState] = useState<{
    goal: ReportGoal
    targetAccount: Account
    targets: Account[]
  } | null>(null)
  const [syncGoal, setSyncGoal] = useState<ReportGoal | null>(null)
  const [syncSchedule, setSyncSchedule] = useState<ReportSchedule | null>(null)
  const [deleteDialogState, setDeleteDialogState] = useState<{
    kind: 'goal' | 'schedule'
    id: number
    name: string
    linkedCount: number
  } | null>(null)
  const [deleteLinkedChecked, setDeleteLinkedChecked] = useState(false)

  useEffect(() => {
    if (openCopyMenuGoalId === null) return
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpenCopyMenuGoalId(null)
    }
    const handleClickOutside = () => setOpenCopyMenuGoalId(null)
    window.addEventListener('keydown', handleKeyDown)
    window.addEventListener('click', handleClickOutside)
    return () => {
      window.removeEventListener('keydown', handleKeyDown)
      window.removeEventListener('click', handleClickOutside)
    }
  }, [openCopyMenuGoalId])

  // Schedule state
  const [showScheduleForm, setShowScheduleForm] = useState(false)
  const [editingSchedule, setEditingSchedule] = useState<ReportSchedule | null>(null)

  // Report view state
  const [viewingReport, setViewingReport] = useState<ReportSummary | null>(null)

  // History pagination
  const [historyPage, setHistoryPage] = useState(0)
  const PAGE_SIZE = 20

  // Multi-select state
  const [selectedReportIds, setSelectedReportIds] = useState<Set<number>>(new Set())

  // ---------- Queries ----------

  const { data: goals = [], isLoading: goalsLoading } = useQuery({
    queryKey: ['report-goals', selectedAccount?.id],
    queryFn: () => reportsApi.getGoals(selectedAccount?.id),
  })

  const { data: schedules = [], isLoading: schedulesLoading } = useQuery({
    queryKey: ['report-schedules', selectedAccount?.id],
    queryFn: () => reportsApi.getSchedules(selectedAccount?.id),
  })

  // Unfiltered lists resolve cross-account link siblings for the sync dialogs.
  const { data: allGoals = [] } = useQuery({
    queryKey: ['report-goals-all'],
    queryFn: () => reportsApi.getGoals(),
    enabled: canWriteReports,
  })
  const { data: allSchedules = [] } = useQuery({
    queryKey: ['report-schedules-all'],
    queryFn: () => reportsApi.getSchedules(),
    enabled: canWriteReports,
  })

  const goalSiblings = (goal: ReportGoal): ReportGoal[] =>
    allGoals.filter(
      (g) => g.link_group_id != null && g.link_group_id === goal.link_group_id && g.id !== goal.id,
    )
  const scheduleSiblings = (schedule: ReportSchedule): ReportSchedule[] =>
    allSchedules.filter(
      (s) =>
        s.link_group_id != null &&
        s.link_group_id === schedule.link_group_id &&
        s.id !== schedule.id,
    )

  const { data: historyData, isLoading: historyLoading } = useQuery({
    queryKey: ['report-history', historyPage, selectedAccount?.id],
    queryFn: () => reportsApi.getHistory(PAGE_SIZE, historyPage * PAGE_SIZE, undefined, selectedAccount?.id),
    // While any report is still generating in the background, poll so the row
    // flips from "Generating…" to the finished report (or "Failed") on its own.
    refetchInterval: (query) =>
      (query.state.data?.reports ?? []).some(r => r.generation_status === 'pending') ? 4000 : false,
  })

  // ---------- Mutations ----------

  const createGoal = useMutation({
    mutationFn: (data: GoalFormData) => reportsApi.createGoal(data),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['report-goals'] }),
  })

  const updateGoal = useMutation({
    mutationFn: ({ id, data }: { id: number; data: Partial<ReportGoal> }) =>
      reportsApi.updateGoal(id, data),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['report-goals'] }),
  })

  const deleteGoal = useMutation({
    mutationFn: ({ id, deleteLinked }: { id: number; deleteLinked?: boolean }) =>
      reportsApi.deleteGoal(id, deleteLinked),
    onSuccess: () => {
      setDeleteDialogState(null)
      queryClient.invalidateQueries({ queryKey: ['report-goals'] })
    },
  })

  const unlinkGoal = useMutation({
    mutationFn: (id: number) => reportsApi.unlinkGoal(id),
    onSuccess: () => {
      clearCachedDeltas()
      queryClient.invalidateQueries({ queryKey: ['report-goals'] })
      addToast({ type: 'success', title: 'Goal unlinked', message: 'Goal is now independent.' })
    },
    onError: () => {
      addToast({
        type: 'error',
        title: 'Unlink failed',
        message: 'Could not unlink goal.',
      })
    },
  })

  const unlinkSchedule = useMutation({
    mutationFn: (id: number) => reportsApi.unlinkSchedule(id),
    onSuccess: () => {
      clearCachedDeltas()
      queryClient.invalidateQueries({ queryKey: ['report-schedules'] })
      addToast({
        type: 'success',
        title: 'Schedule unlinked',
        message: 'Schedule is now independent.',
      })
    },
    onError: () => {
      addToast({
        type: 'error',
        title: 'Unlink failed',
        message: 'Could not unlink schedule.',
      })
    },
  })

  const copyGoalToAccount = useMutation({
    mutationFn: ({
      goalId,
      targetAccount,
      scheduleIds,
      link,
      linkScheduleIds,
      acknowledgeLiveRisk,
    }: {
      goalId: number
      targetAccount: Account
      scheduleIds?: number[]
      link?: boolean
      linkScheduleIds?: number[]
      acknowledgeLiveRisk?: boolean
    }) => {
      const options: Parameters<typeof reportsApi.copyGoalToAccount>[2] = {}
      if (scheduleIds && scheduleIds.length > 0) options.scheduleIds = scheduleIds
      if (link) options.link = true
      if (linkScheduleIds && linkScheduleIds.length > 0) {
        options.linkScheduleIds = linkScheduleIds
      }
      if (acknowledgeLiveRisk !== undefined) {
        options.acknowledgeLiveRisk = acknowledgeLiveRisk
      }
      return Object.keys(options).length > 0
        ? reportsApi.copyGoalToAccount(goalId, targetAccount.id, options)
        : reportsApi.copyGoalToAccount(goalId, targetAccount.id)
    },
    onSuccess: (copied, { targetAccount, link }) => {
      queryClient.invalidateQueries({ queryKey: ['report-goals'] })
      const copiedSchedCount = copied.copied_schedules?.length ?? 0
      if (copiedSchedCount > 0) {
        queryClient.invalidateQueries({ queryKey: ['report-schedules'] })
      }
      setCopyModalState(null)
      const schedMsg = copiedSchedCount > 0
        ? ` with ${copiedSchedCount} schedule${copiedSchedCount === 1 ? '' : 's'}`
        : ''
      addToast({
        type: 'success',
        title: link ? 'Goal linked' : 'Goal copied',
        message: `"${copied.name}" ${link ? 'linked' : 'copied'} to ` +
          `${targetAccount.name}${schedMsg}`,
      })
    },
    onError: (_, { link }) => {
      addToast({
        type: 'error',
        title: link ? 'Link failed' : 'Copy failed',
        message: `Could not ${link ? 'link' : 'copy'} goal to target account.`,
      })
    },
  })

  const handleStartCopyGoal = (
    goal: ReportGoal,
    targetAccount: Account,
    targets: Account[],
  ) => {
    setCopyModalState({ goal, targetAccount, targets })
  }

  const syncGoalToLinked = useMutation({
    mutationFn: ({
      id,
      targetGoalIds,
      acknowledgeLiveRisk,
      scope,
    }: {
      id: number
      targetGoalIds: number[]
      acknowledgeLiveRisk: boolean
      scope?: ReportSyncScope
    }) => reportsApi.syncGoalToLinked(id, { targetGoalIds, acknowledgeLiveRisk, scope }),
    onSuccess: (synced) => {
      clearCachedDeltas()
      queryClient.invalidateQueries({ queryKey: ['report-goals'] })
      queryClient.invalidateQueries({ queryKey: ['report-goals-all'] })
      setSyncGoal(null)
      addToast({
        type: 'success',
        title: 'Goal synced',
        message: `"${synced.name}" pushed to linked goals.`,
      })
    },
    onError: () => {
      addToast({
        type: 'error',
        title: 'Sync failed',
        message: 'Could not sync goal to linked accounts.',
      })
    },
  })

  const syncScheduleToLinked = useMutation({
    mutationFn: ({
      id,
      targetScheduleIds,
      acknowledgeLiveRisk,
      scope,
    }: {
      id: number
      targetScheduleIds: number[]
      acknowledgeLiveRisk: boolean
      scope?: ReportSyncScope
    }) =>
      reportsApi.syncScheduleToLinked(id, {
        targetScheduleIds,
        acknowledgeLiveRisk,
        scope,
      }),
    onSuccess: (synced) => {
      clearCachedDeltas()
      queryClient.invalidateQueries({ queryKey: ['report-schedules'] })
      queryClient.invalidateQueries({ queryKey: ['report-schedules-all'] })
      setSyncSchedule(null)
      addToast({
        type: 'success',
        title: 'Schedule synced',
        message: `"${synced.name}" pushed to linked schedules.`,
      })
    },
    onError: () => {
      addToast({
        type: 'error',
        title: 'Sync failed',
        message: 'Could not sync schedule to linked accounts.',
      })
    },
  })

  const createSchedule = useMutation({
    mutationFn: (data: ScheduleFormData) => reportsApi.createSchedule(data),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['report-schedules'] }),
  })

  const updateSchedule = useMutation({
    mutationFn: ({ id, data }: { id: number; data: Partial<ReportSchedule & { goal_ids?: number[] }> }) =>
      reportsApi.updateSchedule(id, data),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['report-schedules'] }),
  })

  const deleteSchedule = useMutation({
    mutationFn: ({ id, deleteLinked }: { id: number; deleteLinked?: boolean }) =>
      reportsApi.deleteSchedule(id, deleteLinked),
    onSuccess: () => {
      setDeleteDialogState(null)
      queryClient.invalidateQueries({ queryKey: ['report-schedules'] })
    },
  })

  const generateReport = useMutation({
    mutationFn: (scheduleId: number) => reportsApi.generateReport(scheduleId),
    onSuccess: () => {
      // Returns a `pending` row immediately; it renders in the background and the
      // history query polls until it flips to complete/failed.
      queryClient.invalidateQueries({ queryKey: ['report-history'] })
      addToast({
        type: 'success',
        title: 'Generating report…',
        message: 'It will appear in Report History in a moment.',
      })
      setActiveTab('history')
    },
    onError: () => {
      addToast({
        type: 'error',
        title: 'Could not start report',
        message: 'Something went wrong kicking off generation. Please try again.',
      })
    },
  })

  const deleteReport = useMutation({
    mutationFn: (id: number) => reportsApi.deleteReport(id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['report-history'] }),
  })

  const bulkDeleteReports = useMutation({
    mutationFn: (ids: number[]) => reportsApi.bulkDeleteReports(ids),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['report-history'] })
      setSelectedReportIds(new Set())
    },
  })

  // ---------- Handlers ----------

  const handleViewReport = useCallback(async (reportId: number) => {
    const report = await reportsApi.getReport(reportId)
    setViewingReport(report)
  }, [])

  const handleDownloadPdf = useCallback(async (reportId: number) => {
    const blob = await reportsApi.downloadPdf(reportId)
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `report_${reportId}.pdf`
    a.click()
    URL.revokeObjectURL(url)
  }, [])

  const handleDeleteReport = useCallback(async (reportId: number) => {
    if (await confirm({ title: 'Delete Report', message: 'Delete this report? This cannot be undone.', variant: 'danger', confirmLabel: 'Delete' })) {
      deleteReport.mutate(reportId)
    }
  }, [deleteReport, confirm])

  const handleUnlinkGoal = useCallback(async (goal: ReportGoal) => {
    const names = linkedAccountNames(goal, accounts).join(', ')
    if (await confirm({
      title: 'Unlink goal',
      message: `Unlink "${goal.name}" from ${names}? It will stay here but stop syncing.`,
      variant: 'danger',
      confirmLabel: 'Unlink',
    })) {
      unlinkGoal.mutate(goal.id)
    }
  }, [accounts, confirm, unlinkGoal])

  const handleUnlinkSchedule = useCallback(async (schedule: ReportSchedule) => {
    const names = linkedAccountNames(schedule, accounts).join(', ')
    if (await confirm({
      title: 'Unlink schedule',
      message: `Unlink "${schedule.name}" from ${names}? It will stay here but stop syncing.`,
      variant: 'danger',
      confirmLabel: 'Unlink',
    })) {
      unlinkSchedule.mutate(schedule.id)
    }
  }, [accounts, confirm, unlinkSchedule])

  const toggleReportSelection = useCallback((id: number) => {
    setSelectedReportIds(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }, [])

  const toggleSelectAll = useCallback(() => {
    const pageIds = historyData?.reports.map(r => r.id) || []
    const allSelected = pageIds.length > 0 && pageIds.every(id => selectedReportIds.has(id))
    if (allSelected) {
      setSelectedReportIds(new Set())
    } else {
      setSelectedReportIds(new Set(pageIds))
    }
  }, [historyData, selectedReportIds])

  const handleBulkDelete = useCallback(async () => {
    const count = selectedReportIds.size
    if (count === 0) return
    if (await confirm({
      title: `Delete ${count} Report${count > 1 ? 's' : ''}`,
      message: `Delete ${count} selected report${count > 1 ? 's' : ''}? This cannot be undone.`,
      variant: 'danger',
      confirmLabel: 'Delete',
    })) {
      bulkDeleteReports.mutate([...selectedReportIds])
    }
  }, [selectedReportIds, confirm, bulkDeleteReports])

  // Clear selection on page or account change (a stale selection must never act on another account's reports)
  useEffect(() => { setSelectedReportIds(new Set()) }, [historyPage, selectedAccount?.id])

  // ---------- Tab Content ----------

  const renderGoalsTab = () => {
    const now = new Date()
    return (
    <div>
      <div className="flex items-center justify-between mb-4">
        <h3 className="text-lg font-medium text-white">Financial Goals</h3>
        {canWriteReports && (
          <button
            onClick={() => { setEditingGoal(null); setShowGoalForm(true) }}
            className="flex items-center gap-1.5 px-3 py-1.5 bg-blue-600 hover:bg-blue-700 text-white text-sm font-medium rounded-lg transition-colors"
          >
            <Plus className="w-4 h-4" /> Add Goal
          </button>
        )}
      </div>

      {goalsLoading ? (
        <div className="text-center py-8 text-slate-400">Loading goals...</div>
      ) : goals.length === 0 ? (
        <div className="text-center py-12">
          <Target className="w-12 h-12 text-slate-600 mx-auto mb-3" />
          <p className="text-slate-400">No goals yet. Create one to start tracking progress.</p>
        </div>
      ) : (
        <div className="grid gap-3 sm:grid-cols-2">
          {goals.map(goal => {
            // Simple client-side progress calculation (F14: now hoisted outside map)
            const siblings = goalSiblings(goal)
            const linkSummary = linkedOtherEndText(
              siblings,
              accounts,
              linkedAccountNames(goal, accounts),
            )
            const start = new Date(goal.start_date || now)
            const target = new Date(goal.target_date || now)
            const totalMs = target.getTime() - start.getTime()
            const elapsedMs = now.getTime() - start.getTime()
            const timePct = totalMs > 0 ? Math.min((elapsedMs / totalMs) * 100, 100) : 100

            return (
              <div key={goal.id} className="bg-slate-800 border border-slate-700 rounded-lg p-4">
                <div className="flex items-start justify-between mb-3">
                  <div>
                    <div className="flex items-center gap-2">
                      <h4 className="font-medium text-white">{goal.name}</h4>
                      <ReportLinkBadge
                        item={goal}
                        kind="goal"
                        fetchPreview={(id, scope) =>
                          reportsApi.getGoalSyncPreview(id, { scope })
                        }
                        accounts={accounts}
                      />
                    </div>
                    {linkSummary != null && (
                      <div className="mt-0.5 text-xs text-slate-500">{linkSummary}</div>
                    )}
                    <div className="flex items-center gap-2 mt-1">
                      <span className="text-xs text-slate-400">
                        {goal.target_type === 'balance' ? 'Balance' :
                         goal.target_type === 'profit' ? 'Profit' :
                         goal.target_type === 'income' ? 'Income' :
                         goal.target_type === 'expenses' ? 'Expenses' : 'Balance & Profit'} target
                      </span>
                      {goal.target_date && (
                        <span className="inline-flex items-center gap-1 text-xs bg-blue-900/40 text-blue-300 border border-blue-800/50 px-1.5 py-0.5 rounded">
                          <Calendar className="w-3 h-3" />
                          {formatDate(goal.target_date)}
                        </span>
                      )}
                      <span className="text-xs text-slate-500">
                        {getTimeRemaining(goal.target_date)} remaining
                      </span>
                    </div>
                  </div>
                  <div className="flex items-center gap-1">
                    {!goal.is_active && (
                      <span className="text-xs bg-slate-700 text-slate-400 px-2 py-0.5 rounded">Inactive</span>
                    )}
                    {goal.target_type !== 'income' && (
                      <button
                        onClick={() => setTrendGoalId(trendGoalId === goal.id ? null : goal.id)}
                        className={`p-1 transition-colors ${trendGoalId === goal.id ? 'text-blue-400' : 'text-slate-400 hover:text-blue-400'}`}
                        title="View Trend"
                      >
                        <TrendingUp className="w-4 h-4" />
                      </button>
                    )}
                    {canWriteReports && (() => {
                      const { targets } = getCopyTargetAccounts(
                        accounts,
                        goal.account_id,
                        selectedAccount,
                      )
                      if (targets.length === 0) return null
                      if (targets.length === 1) {
                        const target = targets[0]
                        return (
                          <button
                            onClick={() => handleStartCopyGoal(goal, target, targets)}
                            disabled={copyGoalToAccount.isPending}
                            className="p-1 text-slate-400 hover:text-purple-400 transition-colors disabled:opacity-50"
                            title={`Copy to ${target.name}`}
                            aria-label={`Copy to ${target.name}`}
                          >
                            <ArrowRightLeft className="w-4 h-4" />
                          </button>
                        )
                      }
                      const isMenuOpen = openCopyMenuGoalId === goal.id
                      return (
                        <div className="relative" onClick={(e) => e.stopPropagation()}>
                          <button
                            onClick={() =>
                              setOpenCopyMenuGoalId(isMenuOpen ? null : goal.id)
                            }
                            disabled={copyGoalToAccount.isPending}
                            className={`p-1 transition-colors disabled:opacity-50 ${
                              isMenuOpen
                                ? 'text-purple-400'
                                : 'text-slate-400 hover:text-purple-400'
                            }`}
                            title="Copy goal to another account"
                            aria-label="Copy goal to another account"
                            aria-expanded={isMenuOpen}
                          >
                            <ArrowRightLeft className="w-4 h-4" />
                          </button>
                          {isMenuOpen && (
                            <div className="absolute right-0 mt-1 w-60 bg-slate-800 border border-slate-600 rounded-lg shadow-xl py-1 z-30">
                              {targets.map((target) => (
                                <button
                                  key={target.id}
                                  onClick={() => {
                                    setOpenCopyMenuGoalId(null)
                                    handleStartCopyGoal(goal, target, targets)
                                  }}
                                  className="w-full flex items-center gap-2 px-3 py-2 text-xs text-left text-slate-200 hover:bg-slate-700 transition-colors"
                                >
                                  <ArrowRightLeft className="w-3.5 h-3.5 text-purple-400 shrink-0" />
                                  <span className="truncate">Copy to {target.name}</span>
                                  {target.is_paper_trading && (
                                    <span className="text-[11px] text-slate-400 shrink-0">(Paper)</span>
                                  )}
                                </button>
                              ))}
                            </div>
                          )}
                        </div>
                      )
                    })()}
                    <button
                      onClick={() => { setEditingGoal(goal); setShowGoalForm(true) }}
                      className="p-1 text-slate-400 hover:text-blue-400 transition-colors"
                      title={canWriteReports ? 'Edit' : 'View'}
                    >
                      {canWriteReports ? <Pencil className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                    </button>
                    {canWriteReports && isReportLinked(goal) && (
                      <button
                        onClick={() => setSyncGoal(goal)}
                        className="p-1 text-slate-400 hover:text-purple-400 transition-colors"
                        title={syncPushTitle(
                          'goal',
                          siblings,
                          accounts,
                          linkedAccountNames(goal, accounts),
                        )}
                        aria-label={`Sync ${goal.name} to linked accounts`}
                      >
                        <RefreshCw className="w-4 h-4" />
                      </button>
                    )}
                    {canWriteReports && (goal.linked_account_ids?.length ?? 0) > 0 && (
                      <button
                        onClick={() => handleUnlinkGoal(goal)}
                        disabled={unlinkGoal.isPending}
                        className="p-1 text-slate-400 hover:text-purple-400 transition-colors disabled:opacity-50"
                        title={`Unlink from ${linkedAccountNames(goal, accounts).join(', ')}`}
                        aria-label={`Unlink ${goal.name} from other accounts`}
                      >
                        <Unlink className="w-4 h-4" />
                      </button>
                    )}
                    {canWriteReports && (
                      <button
                        onClick={() => {
                          setDeleteLinkedChecked(false)
                          setDeleteDialogState({
                            kind: 'goal',
                            id: goal.id,
                            name: goal.name,
                            linkedCount: goal.linked_account_ids?.length ?? 0,
                          })
                        }}
                        className="p-1 text-slate-400 hover:text-red-400 transition-colors"
                        title="Delete"
                      >
                        <Trash2 className="w-4 h-4" />
                      </button>
                    )}
                  </div>
                </div>

                {/* Target display */}
                <div className="flex items-center gap-2 mb-2">
                  {goal.target_type === 'expenses' ? (
                    <div className="flex items-center gap-3 w-full">
                      <span className="text-lg font-semibold text-white">
                        {goal.target_currency === 'BTC'
                          ? `${goal.target_value} BTC`
                          : `$${goal.target_value.toLocaleString()}`}
                        <span className="text-sm text-slate-400 font-normal">
                          /{goal.expense_period || 'month'}
                        </span>
                      </span>
                      <span className="text-xs text-slate-500">
                        {(goal.expense_item_count || 0) - (goal.savings_target_count || 0)} expense{((goal.expense_item_count || 0) - (goal.savings_target_count || 0)) !== 1 ? 's' : ''}
                        {(goal.savings_target_count || 0) > 0 && (
                          <>, {goal.savings_target_count} saving{goal.savings_target_count !== 1 ? 's' : ''} target{goal.savings_target_count !== 1 ? 's' : ''}</>
                        )}
                      </span>
                      {(goal.tax_withholding_pct || 0) > 0 && (
                        <span className="text-xs bg-amber-900/30 text-amber-400 px-1.5 py-0.5 rounded">
                          {goal.tax_withholding_pct}% tax
                        </span>
                      )}
                        <button
                          onClick={() => setExpenseEditorGoal(goal)}
                          className="ml-auto flex items-center gap-1 text-xs bg-blue-600/20 text-blue-400 hover:bg-blue-600/30 px-2.5 py-1 rounded transition-colors"
                        >
                          <Receipt className="w-3 h-3" /> {canWriteReports ? 'Manage Items' : 'View Items'}
                        </button>
                    </div>
                  ) : (
                    <span className="text-lg font-semibold text-white">
                      {goal.target_currency === 'BTC'
                        ? `${goal.target_value} BTC`
                        : `$${goal.target_value.toLocaleString()}`}
                      {goal.target_type === 'income' && goal.income_period && (
                        <span className="text-sm text-slate-400 font-normal">
                          /{goal.income_period === 'daily' ? 'day' :
                            goal.income_period === 'weekly' ? 'week' :
                            goal.income_period === 'monthly' ? 'month' : 'year'}
                        </span>
                      )}
                    </span>
                  )}
                </div>

                {/* Time progress bar (since we can't know account value client-side) */}
                <div className="mb-1">
                  <div className="flex justify-between text-xs text-slate-400 mb-1">
                    <span>Time elapsed</span>
                    <span>{timePct.toFixed(0)}%</span>
                  </div>
                  <GoalProgressBar progress={timePct} onTrack={timePct < 80} size="sm" />
                </div>

                <p className="text-xs text-slate-500 mt-2">
                  {formatDate(goal.start_date)} &rarr; {formatDate(goal.target_date)}
                </p>

                {trendGoalId === goal.id && (
                  <div className="mt-3">
                    <GoalTrendChart
                      goalId={goal.id}
                      goalName={goal.name}
                      targetCurrency={goal.target_currency as 'USD' | 'BTC'}
                      onClose={() => setTrendGoalId(null)}
                    />
                  </div>
                )}

              </div>
            )
          })}
        </div>
      )}
    </div>
  )
  }

  const renderSchedulesTab = () => (
    <div>
      <div className="flex items-center justify-between mb-4">
        <h3 className="text-lg font-medium text-white">Report Schedules</h3>
        {canWriteReports && (
          <button
            onClick={() => { setEditingSchedule(null); setShowScheduleForm(true) }}
            className="flex items-center gap-1.5 px-3 py-1.5 bg-blue-600 hover:bg-blue-700 text-white text-sm font-medium rounded-lg transition-colors"
          >
            <Plus className="w-4 h-4" /> Add Schedule
          </button>
        )}
      </div>

      {schedulesLoading ? (
        <div className="text-center py-8 text-slate-400">Loading schedules...</div>
      ) : schedules.length === 0 ? (
        <div className="text-center py-12">
          <Calendar className="w-12 h-12 text-slate-600 mx-auto mb-3" />
          <p className="text-slate-400">No schedules yet. Create one to start receiving reports.</p>
        </div>
      ) : (
        <div className="space-y-3">
          {schedules.map(schedule => {
            const siblings = scheduleSiblings(schedule)
            const linkSummary = linkedOtherEndText(
              siblings,
              accounts,
              linkedAccountNames(schedule, accounts),
            )
            return (
            <div key={schedule.id} className="bg-slate-800 border border-slate-700 rounded-lg p-4">
              <div className="flex items-start justify-between">
                <div className="flex-1">
                  <div className="flex items-center gap-2">
                    <h4 className="font-medium text-white">{schedule.name}</h4>
                    <ReportLinkBadge
                      item={schedule}
                      kind="schedule"
                      fetchPreview={(id, scope) =>
                        reportsApi.getScheduleSyncPreview(id, { scope })
                      }
                      accounts={accounts}
                    />
                    <span className={`text-xs px-2 py-0.5 rounded ${
                      schedule.is_enabled
                        ? 'bg-emerald-900/50 text-emerald-400 border border-emerald-800'
                        : 'bg-slate-700 text-slate-400'
                    }`}>
                      {schedule.is_enabled ? 'Active' : 'Paused'}
                    </span>
                  </div>
                  {linkSummary != null && (
                    <div className="mt-0.5 text-xs text-slate-500">{linkSummary}</div>
                  )}
                  <div className="flex flex-wrap gap-3 mt-1.5 text-xs text-slate-400">
                    <span>{schedule.periodicity}</span>
                    {schedule.recipients.length > 0 && (
                      <span>{schedule.recipients.length} recipient{schedule.recipients.length > 1 ? 's' : ''}</span>
                    )}
                    {schedule.goal_ids.length > 0 && (
                      <span>{schedule.goal_ids.length} goal{schedule.goal_ids.length > 1 ? 's' : ''} linked</span>
                    )}
                    {schedule.next_run_at && (
                      <span>Next: {formatDate(schedule.next_run_at)}</span>
                    )}
                  </div>
                </div>

                <div className="flex items-center gap-1 ml-3">
                  {canWriteReports && (
                    <button
                      onClick={async () => {
                        if (await confirm({ title: 'Generate Report', message: 'Generate a report now?', confirmLabel: 'Generate' })) generateReport.mutate(schedule.id)
                      }}
                      disabled={generateReport.isPending}
                      className="p-1.5 text-slate-400 hover:text-emerald-400 transition-colors disabled:opacity-60"
                      title={generateReport.isPending && generateReport.variables === schedule.id ? 'Generating… (may take up to a minute)' : 'Generate Now'}
                    >
                      {generateReport.isPending && generateReport.variables === schedule.id
                        ? <Loader2 className="w-4 h-4 animate-spin" />
                        : <Play className="w-4 h-4" />}
                    </button>
                  )}
                  {canWriteReports && (
                    <button
                      onClick={() => updateSchedule.mutate({ id: schedule.id, data: { is_enabled: !schedule.is_enabled } })}
                      disabled={updateSchedule.isPending}
                      className="p-1.5 text-slate-400 hover:text-amber-400 transition-colors"
                      title={schedule.is_enabled ? 'Pause schedule' : 'Resume schedule'}
                    >
                      {schedule.is_enabled ? <Pause className="w-4 h-4" /> : <PlayCircle className="w-4 h-4" />}
                    </button>
                  )}
                  <button
                    onClick={() => { setEditingSchedule(schedule); setShowScheduleForm(true) }}
                    className="p-1.5 text-slate-400 hover:text-blue-400 transition-colors"
                    title={canWriteReports ? 'Edit' : 'View'}
                  >
                    {canWriteReports ? <Pencil className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                  </button>
                  {canWriteReports && isReportLinked(schedule) && (
                    <button
                      onClick={() => setSyncSchedule(schedule)}
                      className="p-1.5 text-slate-400 hover:text-purple-400 transition-colors"
                      title={syncPushTitle(
                        'schedule',
                        siblings,
                        accounts,
                        linkedAccountNames(schedule, accounts),
                      )}
                      aria-label={`Sync ${schedule.name} to linked accounts`}
                    >
                      <RefreshCw className="w-4 h-4" />
                    </button>
                  )}
                  {canWriteReports && (schedule.linked_account_ids?.length ?? 0) > 0 && (
                    <button
                      onClick={() => handleUnlinkSchedule(schedule)}
                      disabled={unlinkSchedule.isPending}
                      className="p-1.5 text-slate-400 hover:text-purple-400 transition-colors disabled:opacity-60"
                      title={`Unlink from ${linkedAccountNames(schedule, accounts).join(', ')}`}
                      aria-label={`Unlink ${schedule.name} from other accounts`}
                    >
                      <Unlink className="w-4 h-4" />
                    </button>
                  )}
                  {canWriteReports && (
                    <button
                      onClick={() => {
                        setDeleteLinkedChecked(false)
                        setDeleteDialogState({
                          kind: 'schedule',
                          id: schedule.id,
                          name: schedule.name,
                          linkedCount: schedule.linked_account_ids?.length ?? 0,
                        })
                      }}
                      className="p-1.5 text-slate-400 hover:text-red-400 transition-colors"
                      title="Delete"
                    >
                      <Trash2 className="w-4 h-4" />
                    </button>
                  )}
                </div>
              </div>
            </div>
            )
          })}
        </div>
      )}
    </div>
  )

  const renderHistoryTab = () => {
    const reports = historyData?.reports || []
    const total = historyData?.total || 0
    const totalPages = Math.ceil(total / PAGE_SIZE)

    return (
      <div>
        <div className="flex items-center justify-between mb-4">
          <h3 className="text-lg font-medium text-white">
            Report History
            {total > 0 && <span className="text-sm text-slate-400 ml-2">({total} total)</span>}
          </h3>
        </div>

        {historyLoading ? (
          <div className="text-center py-8 text-slate-400">Loading reports...</div>
        ) : reports.length === 0 ? (
          <div className="text-center py-12">
            <FileText className="w-12 h-12 text-slate-600 mx-auto mb-3" />
            <p className="text-slate-400">No reports generated yet.</p>
          </div>
        ) : (
          <>
            {/* Bulk action bar */}
            {canDeleteReports && selectedReportIds.size > 0 && (
              <div className="flex items-center gap-3 mb-3 p-2 bg-slate-800 rounded-lg border border-slate-700">
                <span className="text-sm text-slate-300">
                  {selectedReportIds.size} selected
                </span>
                <button
                  onClick={handleBulkDelete}
                  disabled={bulkDeleteReports.isPending}
                  className="text-red-400 hover:text-red-300 text-sm font-medium disabled:opacity-50"
                >
                  {bulkDeleteReports.isPending ? 'Deleting...' : 'Delete Selected'}
                </button>
                <button
                  onClick={() => setSelectedReportIds(new Set())}
                  className="text-slate-400 hover:text-slate-300 text-sm ml-auto"
                >
                  Clear
                </button>
              </div>
            )}

            {/* Desktop table */}
            <div className="hidden sm:block overflow-x-auto">
              <table className="w-full">
                <thead>
                  <tr className="border-b border-slate-700">
                    {canWriteReports && (
                      <th className="py-2 px-2 w-8">
                        <button onClick={toggleSelectAll} className="text-slate-400 hover:text-white transition-colors">
                          {reports.length > 0 && reports.every(r => selectedReportIds.has(r.id))
                            ? <CheckSquare className="w-4 h-4 text-blue-400" />
                            : <Square className="w-4 h-4" />}
                        </button>
                      </th>
                    )}
                    <th className="text-left py-2 px-3 text-xs font-medium text-slate-400">Report</th>
                    <th className="text-left py-2 px-3 text-xs font-medium text-slate-400">Period</th>
                    <th className="text-left py-2 px-3 text-xs font-medium text-slate-400">Status</th>
                    <th className="text-left py-2 px-3 text-xs font-medium text-slate-400">Created</th>
                    <th className="text-right py-2 px-3 text-xs font-medium text-slate-400">Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {reports.map(report => (
                    <tr key={report.id} className={`border-b border-slate-700/50 hover:bg-slate-800/50 ${selectedReportIds.has(report.id) ? 'bg-slate-800/70' : ''}`}>
                      {canWriteReports && (
                        <td className="py-2.5 px-2">
                          <button onClick={() => toggleReportSelection(report.id)} className="text-slate-400 hover:text-white transition-colors">
                            {selectedReportIds.has(report.id)
                              ? <CheckSquare className="w-4 h-4 text-blue-400" />
                              : <Square className="w-4 h-4" />}
                          </button>
                        </td>
                      )}
                      <td className="py-2.5 px-3">
                        <div className="text-sm text-slate-200">{report.schedule_name || report.periodicity}</div>
                        <div className="text-xs text-slate-500">{report.periodicity}</div>
                      </td>
                      <td className="py-2.5 px-3 text-sm text-slate-300">
                        {formatDate(report.period_start)} — {formatDate(report.period_end)}
                      </td>
                      <td className="py-2.5 px-3">{getReportStatus(report)}</td>
                      <td className="py-2.5 px-3 text-sm text-slate-400">{formatDateTime(report.created_at)}</td>
                      <td className="py-2.5 px-3 text-right">
                        <div className="flex items-center justify-end gap-1">
                          {isReportReady(report) && (
                            <button
                              onClick={() => handleViewReport(report.id)}
                              className="p-1.5 text-slate-400 hover:text-blue-400 transition-colors"
                              title="View Report"
                            >
                              <Eye className="w-4 h-4" />
                            </button>
                          )}
                          {report.has_pdf && (
                            <button
                              onClick={() => handleDownloadPdf(report.id)}
                              className="p-1.5 text-slate-400 hover:text-emerald-400 transition-colors"
                              title="Download PDF"
                            >
                              <Download className="w-4 h-4" />
                            </button>
                          )}
                          {canWriteReports && (
                            <button
                              onClick={() => handleDeleteReport(report.id)}
                              className="p-1.5 text-slate-400 hover:text-red-400 transition-colors"
                              title="Delete Report"
                            >
                              <Trash2 className="w-4 h-4" />
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {/* Mobile cards */}
            <div className="sm:hidden space-y-2">
              {reports.map(report => (
                <div key={report.id} className={`bg-slate-800 border rounded-lg p-3 ${canDeleteReports && selectedReportIds.has(report.id) ? 'border-blue-500/50' : 'border-slate-700'}`}>
                  <div className="flex items-start justify-between">
                    <div className="flex items-start gap-2">
                      {canWriteReports && (
                        <button onClick={() => toggleReportSelection(report.id)} className="mt-0.5 text-slate-400 hover:text-white transition-colors">
                          {selectedReportIds.has(report.id)
                            ? <CheckSquare className="w-4 h-4 text-blue-400" />
                            : <Square className="w-4 h-4" />}
                        </button>
                      )}
                      <div>
                        <p className="text-sm text-white">
                          {formatDate(report.period_start)} — {formatDate(report.period_end)}
                        </p>
                        <div className="flex items-center gap-2 mt-1">
                          <span className="text-xs text-slate-400 capitalize">{report.periodicity}</span>
                          {getReportStatus(report)}
                        </div>
                      </div>
                    </div>
                    <div className="flex items-center gap-1">
                      {isReportReady(report) && (
                        <button
                          onClick={() => handleViewReport(report.id)}
                          className="p-1.5 min-w-[40px] min-h-[40px] inline-flex items-center justify-center text-slate-400 hover:text-blue-400" aria-label="View report"
                        >
                          <Eye className="w-4 h-4" />
                        </button>
                      )}
                      {report.has_pdf && (
                        <button
                          onClick={() => handleDownloadPdf(report.id)}
                          className="p-1.5 min-w-[40px] min-h-[40px] inline-flex items-center justify-center text-slate-400 hover:text-emerald-400" aria-label="Download PDF"
                        >
                          <Download className="w-4 h-4" />
                        </button>
                      )}
                      {canWriteReports && (
                        <button
                          onClick={() => handleDeleteReport(report.id)}
                          className="p-1.5 min-w-[40px] min-h-[40px] inline-flex items-center justify-center text-slate-400 hover:text-red-400" title="Delete" aria-label="Delete report"
                        >
                          <Trash2 className="w-4 h-4" />
                        </button>
                      )}
                    </div>
                  </div>
                </div>
              ))}
            </div>

            {/* Pagination */}
            {totalPages > 1 && (
              <div className="flex items-center justify-center gap-3 mt-4">
                <button
                  onClick={() => setHistoryPage(p => Math.max(0, p - 1))}
                  disabled={historyPage === 0}
                  className="p-1.5 min-w-[40px] min-h-[40px] inline-flex items-center justify-center text-slate-400 hover:text-white disabled:opacity-30 transition-colors" aria-label="Previous page"
                >
                  <ChevronLeft className="w-5 h-5" />
                </button>
                <span className="text-sm text-slate-400">
                  Page {historyPage + 1} of {totalPages}
                </span>
                <button
                  onClick={() => setHistoryPage(p => Math.min(totalPages - 1, p + 1))}
                  disabled={historyPage >= totalPages - 1}
                  className="p-1.5 min-w-[40px] min-h-[40px] inline-flex items-center justify-center text-slate-400 hover:text-white disabled:opacity-30 transition-colors" aria-label="Next page"
                >
                  <ChevronRight className="w-5 h-5" />
                </button>
              </div>
            )}
          </>
        )}
      </div>
    )
  }

  return (
    <div>
      {/* Tab navigation */}
      <div className="flex space-x-1 border-b border-slate-700 mb-6">
        {TABS.map(tab => {
          const Icon = tab.icon
          return (
            <button
              key={tab.id}
              onClick={() => setActiveTab(tab.id)}
              className={`flex items-center gap-1.5 px-4 py-2.5 text-sm font-medium transition-colors ${
                activeTab === tab.id
                  ? 'text-blue-400 border-b-2 border-blue-400'
                  : 'text-slate-400 hover:text-white'
              }`}
            >
              <Icon className="w-4 h-4" />
              {tab.label}
            </button>
          )
        })}
      </div>

      {/* Tab content */}
      {activeTab === 'goals' && renderGoalsTab()}
      {activeTab === 'schedules' && renderSchedulesTab()}
      {activeTab === 'history' && renderHistoryTab()}

      {/* Modals */}
      <GoalForm
        isOpen={showGoalForm}
        onClose={() => { setShowGoalForm(false); setEditingGoal(null) }}
        onSubmit={async (data) => {
          if (editingGoal) {
            await updateGoal.mutateAsync({ id: editingGoal.id, data })
          } else {
            const created = await createGoal.mutateAsync({
              ...data,
              account_id: selectedAccount?.id ?? null,
            })
            if (created.target_type === 'expenses') {
              setExpenseEditorGoal(created)
            }
          }
        }}
        initialData={editingGoal}
        readOnly={!canWriteReports}
      />

      <ScheduleForm
        isOpen={showScheduleForm}
        onClose={() => { setShowScheduleForm(false); setEditingSchedule(null) }}
        onSubmit={async (data) => {
          if (editingSchedule) {
            await updateSchedule.mutateAsync({ id: editingSchedule.id, data })
          } else {
            await createSchedule.mutateAsync(data)
          }
        }}
        goals={goals}
        initialData={editingSchedule}
        readOnly={!canWriteReports}
      />

      <ReportViewModal
        isOpen={!!viewingReport}
        onClose={() => setViewingReport(null)}
        htmlContent={viewingReport?.html_content || null}
        title={viewingReport
          ? `Report: ${formatDate(viewingReport.period_start)} — ${formatDate(viewingReport.period_end)}`
          : ''}
        hasPdf={viewingReport?.has_pdf}
        onDownloadPdf={viewingReport ? () => handleDownloadPdf(viewingReport.id) : undefined}
      />

      {expenseEditorGoal && (
        <ExpenseItemsEditor
          goalId={expenseEditorGoal.id}
          expensePeriod={expenseEditorGoal.expense_period || 'monthly'}
          currency={expenseEditorGoal.target_currency}
          onClose={() => setExpenseEditorGoal(null)}
          readOnly={!canWriteReports}
        />
      )}

      {syncGoal && (
        <SyncGoalModal
          isOpen
          goal={syncGoal}
          siblings={goalSiblings(syncGoal)}
          accounts={accounts}
          onClose={() => setSyncGoal(null)}
          onSubmit={(targetGoalIds, acknowledgeLiveRisk, scope) =>
            syncGoalToLinked.mutate({
              id: syncGoal.id,
              targetGoalIds,
              acknowledgeLiveRisk,
              scope,
            })
          }
          isPending={syncGoalToLinked.isPending}
          fetchPreview={(id, scope) => reportsApi.getGoalSyncPreview(id, { scope })}
        />
      )}
      {syncSchedule && (
        <SyncScheduleModal
          isOpen
          schedule={syncSchedule}
          siblings={scheduleSiblings(syncSchedule)}
          accounts={accounts}
          onClose={() => setSyncSchedule(null)}
          onSubmit={(targetScheduleIds, acknowledgeLiveRisk, scope) =>
            syncScheduleToLinked.mutate({
              id: syncSchedule.id,
              targetScheduleIds,
              acknowledgeLiveRisk,
              scope,
            })
          }
          isPending={syncScheduleToLinked.isPending}
          fetchPreview={(id, scope) =>
            reportsApi.getScheduleSyncPreview(id, { scope })
          }
        />
      )}
      <CopyGoalModal
        goal={copyModalState?.goal ?? null}
        targetAccount={copyModalState?.targetAccount ?? null}
        targetAccounts={copyModalState?.targets ?? []}
        relatedSchedules={
          copyModalState
            ? schedules.filter((s) => (s.goal_ids ?? []).includes(copyModalState.goal.id))
            : []
        }
        isSubmitting={copyGoalToAccount.isPending}
        onClose={() => setCopyModalState(null)}
        onSelectTarget={(account) =>
          setCopyModalState((prev) => (prev ? { ...prev, targetAccount: account } : null))
        }
        onConfirm={(targetAccount, scheduleIds, linkMode, linkScheduleIds, ackLiveRisk) => {
          if (!copyModalState) return
          copyGoalToAccount.mutate({
            goalId: copyModalState.goal.id,
            targetAccount,
            scheduleIds,
            link: linkMode,
            linkScheduleIds,
            ...(ackLiveRisk ? { acknowledgeLiveRisk: true as const } : {}),
          })
        }}
      />

      {deleteDialogState && (
        <div className="fixed inset-0 modal-viewport bg-black/70 flex items-center justify-center z-50 p-4">
          <div className="w-full max-w-md bg-slate-800 border border-slate-700 rounded-lg shadow-2xl">
            <div className="p-4 border-b border-slate-700">
              <h3 className="text-base font-semibold text-white">
                Delete {deleteDialogState.kind === 'goal' ? 'Goal' : 'Schedule'}
              </h3>
            </div>
            <div className="p-4 space-y-3">
              <p className="text-sm text-slate-300">
                Delete &ldquo;{deleteDialogState.name}&rdquo;? This cannot be undone.
              </p>
              {deleteDialogState.linkedCount > 0 && (
                <label className="flex items-start gap-2.5 p-2.5 rounded-lg bg-slate-900/60 border border-slate-700 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={deleteLinkedChecked}
                    onChange={(e) => setDeleteLinkedChecked(e.target.checked)}
                    className="mt-0.5 rounded border-slate-600 bg-slate-800 text-red-500"
                  />
                  <span className="text-xs text-slate-300">
                    Also delete {deleteDialogState.linkedCount} linked{' '}
                    {deleteDialogState.kind === 'goal' ? 'goal' : 'schedule'}
                    {deleteDialogState.linkedCount === 1 ? '' : 's'} on other
                    account{deleteDialogState.linkedCount === 1 ? '' : 's'}
                  </span>
                </label>
              )}
            </div>
            <div className="flex items-center justify-end gap-2 p-4 border-t border-slate-700">
              <button
                type="button"
                onClick={() => setDeleteDialogState(null)}
                className="px-3 py-1.5 text-sm text-slate-300 hover:text-white rounded-lg"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={deleteGoal.isPending || deleteSchedule.isPending}
                onClick={() => {
                  if (deleteDialogState.kind === 'goal') {
                    deleteGoal.mutate({
                      id: deleteDialogState.id,
                      deleteLinked: deleteLinkedChecked,
                    })
                  } else {
                    deleteSchedule.mutate({
                      id: deleteDialogState.id,
                      deleteLinked: deleteLinkedChecked,
                    })
                  }
                }}
                className="px-4 py-1.5 bg-red-600 hover:bg-red-700 text-white text-sm font-medium rounded-lg transition-colors disabled:opacity-50"
              >
                {deleteLinkedChecked ? 'Delete All' : 'Delete this only (detach)'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
