import { useState, useEffect } from 'react'
import { X, Plus, Trash2 } from 'lucide-react'
import { useAccount } from '../../contexts/AccountContext'
import { reportsApi, type ReportAIProviderOption } from '../../services/api'
import type {
  RecipientEntry, ReportGoal, ReportSchedule,
  ScheduleType, PeriodWindow, LookbackUnit,
} from '../../types'

interface ScheduleFormProps {
  isOpen: boolean
  onClose: () => void
  onSubmit: (data: ScheduleFormData) => Promise<void>
  goals: ReportGoal[]
  initialData?: ReportSchedule | null
  readOnly?: boolean
}

export interface ScheduleFormData {
  name: string
  schedule_type: ScheduleType
  schedule_days: number[] | null
  quarter_start_month: number | null
  period_window: PeriodWindow
  lookback_value: number | null
  lookback_unit: LookbackUnit | null
  force_standard_days: number[] | null
  account_id?: number | null
  recipients: RecipientEntry[]
  ai_provider?: string | null
  ai_provider_fallback?: boolean | null
  generate_ai_summary: boolean
  goal_ids: number[]
  is_enabled: boolean
  show_expense_lookahead: boolean
  chart_horizon?: string
  chart_lookahead_multiplier?: number
  show_minimap?: boolean
  retention_count?: number | null
  retention_days?: number | null
}

const SCHEDULE_TYPE_OPTIONS: { value: ScheduleType; label: string }[] = [
  { value: 'daily', label: 'Daily' },
  { value: 'weekly', label: 'Weekly' },
  { value: 'monthly', label: 'Monthly' },
  { value: 'quarterly', label: 'Quarterly' },
  { value: 'yearly', label: 'Yearly' },
]

const PERIOD_WINDOW_OPTIONS: { value: PeriodWindow; label: string; description: string }[] = [
  { value: 'full_prior', label: 'Full prior period', description: 'Complete previous week/month/quarter/year' },
  { value: 'wtd', label: 'WTD', description: 'Week to date' },
  { value: 'mtd', label: 'MTD', description: 'Month to date' },
  { value: 'qtd', label: 'QTD', description: 'Quarter to date' },
  { value: 'ytd', label: 'YTD', description: 'Year to date' },
  { value: 'trailing', label: 'Trailing', description: 'Rolling lookback window' },
]

const LOOKBACK_UNIT_OPTIONS: { value: LookbackUnit; label: string }[] = [
  { value: 'days', label: 'days' },
  { value: 'weeks', label: 'weeks' },
  { value: 'months', label: 'months' },
  { value: 'years', label: 'years' },
]

const WEEKDAY_LABELS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']

const MONTH_LABELS = [
  'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
  'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec',
]

const FALLBACK_AI_PROVIDERS: ReportAIProviderOption[] = [
  { value: 'claude', label: 'Claude (Anthropic)', configured: true },
  { value: 'openai', label: 'OpenAI (GPT)', configured: true },
  { value: 'gemini', label: 'Google Gemini', configured: true },
]

function normalizeRecipients(raw: unknown[]): RecipientEntry[] {
  if (!raw || !Array.isArray(raw)) return []
  return raw.map(item => {
    if (typeof item === 'object' && item !== null && 'email' in item) {
      const obj = item as Record<string, unknown>
      return {
        email: String(obj.email),
        color_scheme: (obj.color_scheme === 'clean' ? 'clean' : 'dark') as 'dark' | 'clean',
      }
    }
    return { email: String(item), color_scheme: 'dark' as const }
  })
}

/** Check if a day is a period-start day for the given schedule+window combination. */
function isPeriodStartDay(scheduleType: ScheduleType, periodWindow: PeriodWindow, day: number): boolean {
  if (scheduleType === 'monthly' && periodWindow === 'mtd' && day === 1) return true
  if (scheduleType === 'weekly' && periodWindow === 'wtd' && day === 0) return true
  return false
}

export function ScheduleForm({ isOpen, onClose, onSubmit, goals, initialData, readOnly }: ScheduleFormProps) {
  const { selectedAccount } = useAccount()
  const [name, setName] = useState('')
  const [scheduleType, setScheduleType] = useState<ScheduleType>('weekly')
  const [scheduleDays, setScheduleDays] = useState<number[]>([0]) // Default Monday
  const [quarterStartMonth, setQuarterStartMonth] = useState(1)
  const [yearlyMonth, setYearlyMonth] = useState(1)
  const [yearlyDay, setYearlyDay] = useState(1)
  const [quarterDay, setQuarterDay] = useState(1)
  const [periodWindow, setPeriodWindow] = useState<PeriodWindow>('full_prior')
  const [lookbackValue, setLookbackValue] = useState<number>(7)
  const [lookbackUnit, setLookbackUnit] = useState<LookbackUnit>('days')
  const [forceStandardDays, setForceStandardDays] = useState<number[]>([])
  const [recipients, setRecipients] = useState<RecipientEntry[]>([])
  const [newRecipient, setNewRecipient] = useState('')
  const [aiProvider, setAiProvider] = useState('')
  const [aiProviderFallback, setAiProviderFallback] = useState(false)
  const [aiProviderOptions, setAiProviderOptions] = useState<ReportAIProviderOption[]>(FALLBACK_AI_PROVIDERS)
  const [generateAiSummary, setGenerateAiSummary] = useState(true)
  const [selectedGoalIds, setSelectedGoalIds] = useState<number[]>([])
  const [isEnabled, setIsEnabled] = useState(true)
  const [showExpenseLookahead, setShowExpenseLookahead] = useState(true)
  const [chartHorizon, setChartHorizon] = useState<string>('auto')
  const [customHorizonDays, setCustomHorizonDays] = useState('90')
  const [lookaheadMultiplier, setLookaheadMultiplier] = useState('1')
  const [showMinimap, setShowMinimap] = useState(true)
  const [retentionCount, setRetentionCount] = useState<number | null>(null)
  const [retentionDays, setRetentionDays] = useState<number | null>(null)
  const [submitting, setSubmitting] = useState(false)

  useEffect(() => {
    if (!isOpen) return
    let cancelled = false

    reportsApi.getReportAIProviders()
      .then(options => {
        if (!cancelled) setAiProviderOptions(options)
      })
      .catch(() => {
        if (!cancelled) setAiProviderOptions(FALLBACK_AI_PROVIDERS)
      })

    return () => { cancelled = true }
  }, [isOpen])

  useEffect(() => {
    if (initialData) {
      setName(initialData.name)
      setScheduleType(initialData.schedule_type || 'weekly')
      setPeriodWindow(initialData.period_window || 'full_prior')
      setLookbackValue(initialData.lookback_value || 7)
      setLookbackUnit(initialData.lookback_unit || 'days')
      setQuarterStartMonth(initialData.quarter_start_month || 1)
      setForceStandardDays(initialData.force_standard_days || [])
      setRecipients(normalizeRecipients(initialData.recipients as unknown[]))
      setAiProvider(initialData.ai_provider || '')
      setAiProviderFallback(initialData.ai_provider_fallback ?? false)
      setGenerateAiSummary(initialData.generate_ai_summary ?? true)
      setSelectedGoalIds(initialData.goal_ids || [])
      setIsEnabled(initialData.is_enabled)
      setShowExpenseLookahead(initialData.show_expense_lookahead ?? true)

      // Chart display settings
      const ch = initialData.chart_horizon || 'auto'
      if (ch === 'auto' || ch === 'full') {
        setChartHorizon(ch)
      } else {
        setChartHorizon('custom')
        setCustomHorizonDays(ch)
      }
      setLookaheadMultiplier(String(initialData.chart_lookahead_multiplier ?? 1))
      setShowMinimap(initialData.show_minimap !== false)
      setRetentionCount(initialData.retention_count ?? null)
      setRetentionDays(initialData.retention_days ?? null)

      // Parse schedule_days based on type
      const days = initialData.schedule_days || []
      const stype = initialData.schedule_type || 'weekly'
      if (stype === 'weekly') {
        setScheduleDays(days.length > 0 ? days : [0])
      } else if (stype === 'monthly') {
        setScheduleDays(days.length > 0 ? days : [1])
      } else if (stype === 'quarterly') {
        setQuarterDay(days.length > 0 ? days[0] : 1)
      } else if (stype === 'yearly') {
        setYearlyMonth(days.length >= 1 ? days[0] : 1)
        setYearlyDay(days.length >= 2 ? days[1] : 1)
      } else {
        setScheduleDays(days)
      }
    } else {
      setName('')
      setScheduleType('weekly')
      setScheduleDays([0])
      setQuarterStartMonth(1)
      setQuarterDay(1)
      setYearlyMonth(1)
      setYearlyDay(1)
      setPeriodWindow('full_prior')
      setLookbackValue(7)
      setLookbackUnit('days')
      setForceStandardDays([])
      setRecipients([])
      setNewRecipient('')
      setAiProvider('')
      setGenerateAiSummary(true)
      setSelectedGoalIds([])
      setIsEnabled(true)
      setShowExpenseLookahead(true)
      setChartHorizon('auto')
      setCustomHorizonDays('90')
      setLookaheadMultiplier('1')
      setShowMinimap(true)
      setRetentionCount(null)
      setRetentionDays(null)
    }
  }, [initialData, isOpen])

  const configuredAIProviderOptions = aiProviderOptions.filter(option => option.configured)
  const selectedAIProviderOption = aiProvider
    ? aiProviderOptions.find(option => option.value === aiProvider)
    : null
  const showSelectedUnconfiguredProvider = Boolean(
    aiProvider && selectedAIProviderOption && !selectedAIProviderOption.configured,
  )

  if (!isOpen) return null

  const addRecipient = () => {
    const email = newRecipient.trim()
    if (email && !recipients.some(r => r.email === email) && email.includes('@')) {
      setRecipients([...recipients, { email, color_scheme: 'dark' }])
      setNewRecipient('')
    }
  }

  const removeRecipient = (email: string) => {
    setRecipients(recipients.filter(r => r.email !== email))
  }

  const toggleGoal = (goalId: number) => {
    setSelectedGoalIds(prev =>
      prev.includes(goalId) ? prev.filter(id => id !== goalId) : [...prev, goalId]
    )
  }

  /**
   * Three-state toggle for period-start days (day 1 for monthly+MTD, Monday for weekly+WTD):
   *   Click 1: selected + auto-prior (amber) — day in scheduleDays, NOT in forceStandardDays
   *   Click 2: selected + standard (blue) — day in BOTH scheduleDays AND forceStandardDays
   *   Click 3: deselected — removed from both
   *
   * Non-period-start days use normal two-state toggle (selected blue / deselected gray).
   */
  const toggleWeekday = (day: number) => {
    const isStart = isPeriodStartDay(scheduleType, periodWindow, day)
    const isSelected = scheduleDays.includes(day)
    const isForced = forceStandardDays.includes(day)

    if (isStart) {
      if (!isSelected) {
        // Not selected → selected + auto-prior (amber)
        setScheduleDays(prev => [...prev, day].sort())
        setForceStandardDays(prev => prev.filter(d => d !== day))
      } else if (!isForced) {
        // Selected + auto-prior → selected + standard (blue)
        setForceStandardDays(prev => [...prev, day])
      } else {
        // Selected + standard → deselected (unless it's the last day)
        if (scheduleDays.length === 1) return
        setScheduleDays(prev => prev.filter(d => d !== day))
        setForceStandardDays(prev => prev.filter(d => d !== day))
      }
    } else {
      // Normal two-state toggle
      setScheduleDays(prev => {
        if (prev.includes(day)) {
          if (prev.length === 1) return prev
          return prev.filter(d => d !== day)
        }
        return [...prev, day].sort()
      })
    }
  }

  const toggleMonthDay = (day: number) => {
    const isStart = isPeriodStartDay(scheduleType, periodWindow, day)
    const isSelected = scheduleDays.includes(day)
    const isForced = forceStandardDays.includes(day)

    if (isStart) {
      if (!isSelected) {
        // Not selected → selected + auto-prior (amber)
        setScheduleDays(prev => [...prev, day].sort((a, b) => {
          if (a === -1) return 1; if (b === -1) return -1; return a - b
        }))
        setForceStandardDays(prev => prev.filter(d => d !== day))
      } else if (!isForced) {
        // Selected + auto-prior → selected + standard (blue)
        setForceStandardDays(prev => [...prev, day])
      } else {
        // Selected + standard → deselected (unless it's the last day)
        if (scheduleDays.length === 1) return
        setScheduleDays(prev => prev.filter(d => d !== day))
        setForceStandardDays(prev => prev.filter(d => d !== day))
      }
    } else {
      // Normal two-state toggle
      setScheduleDays(prev => {
        if (prev.includes(day)) {
          if (prev.length === 1) return prev
          return prev.filter(d => d !== day)
        }
        return [...prev, day].sort((a, b) => {
          if (a === -1) return 1; if (b === -1) return -1; return a - b
        })
      })
    }
  }

  /** Get the visual state for a day pill. */
  const getDayState = (day: number): 'auto-prior' | 'selected' | 'unselected' => {
    if (!scheduleDays.includes(day)) return 'unselected'
    if (isPeriodStartDay(scheduleType, periodWindow, day) && !forceStandardDays.includes(day)) {
      return 'auto-prior'
    }
    return 'selected'
  }

  const dayPillClass = (day: number) => {
    const state = getDayState(day)
    switch (state) {
      case 'auto-prior':
        return 'bg-amber-600 border-amber-500 text-white'
      case 'selected':
        return 'bg-blue-600 border-blue-500 text-white'
      default:
        return 'bg-slate-700 border-slate-600 text-slate-400 hover:border-slate-500'
    }
  }

  /** Whether any period-start days are currently selected (to show the legend). */
  const hasAutoPriorDays = scheduleDays.some(d =>
    isPeriodStartDay(scheduleType, periodWindow, d) && !forceStandardDays.includes(d)
  )
  const hasAnyPeriodStartSelected = scheduleDays.some(d =>
    isPeriodStartDay(scheduleType, periodWindow, d)
  )

  // Build the schedule_days array for the API based on schedule type
  const getScheduleDaysForApi = (): number[] | null => {
    switch (scheduleType) {
      case 'daily': return null
      case 'weekly': return scheduleDays
      case 'monthly': return scheduleDays
      case 'quarterly': return [quarterDay]
      case 'yearly': return [yearlyMonth, yearlyDay]
      default: return null
    }
  }

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setSubmitting(true)
    try {
      await onSubmit({
        name,
        schedule_type: scheduleType,
        schedule_days: getScheduleDaysForApi(),
        quarter_start_month: scheduleType === 'quarterly' ? quarterStartMonth : null,
        period_window: periodWindow,
        lookback_value: periodWindow === 'trailing' ? lookbackValue : null,
        lookback_unit: periodWindow === 'trailing' ? lookbackUnit : null,
        force_standard_days: forceStandardDays.length > 0 ? forceStandardDays : null,
        account_id: selectedAccount?.id ?? null,
        recipients,
        ai_provider: aiProvider || null,
        ai_provider_fallback: aiProviderFallback,
        generate_ai_summary: generateAiSummary,
        goal_ids: selectedGoalIds,
        is_enabled: isEnabled,
        show_expense_lookahead: showExpenseLookahead,
        chart_horizon: chartHorizon === 'custom' ? customHorizonDays : chartHorizon,
        chart_lookahead_multiplier: parseFloat(lookaheadMultiplier) || 1,
        show_minimap: showMinimap,
        retention_count: retentionCount,
        retention_days: retentionDays,
      })
      onClose()
    } finally {
      setSubmitting(false)
    }
  }

  const periodStartLabel = scheduleType === 'monthly'
    ? 'Wraps up prior month'
    : scheduleType === 'weekly'
      ? 'Wraps up prior week'
      : 'Wraps up prior period'

  return (
    <div className="fixed inset-0 modal-viewport bg-black/70 flex items-center justify-center z-50 p-4">
      <div className="w-full max-w-lg bg-slate-800 rounded-lg shadow-2xl border border-slate-700 max-h-[90vh] overflow-y-auto">
        <div className="flex items-center justify-between p-4 border-b border-slate-700 sticky top-0 bg-slate-800 z-10">
          <h3 className="text-lg font-semibold text-white">
            {readOnly ? 'View Schedule' : initialData ? 'Edit Schedule' : 'Add Schedule'}
          </h3>
          <button onClick={onClose} className="text-slate-400 hover:text-white transition-colors">
            <X className="w-5 h-5" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="p-4 space-y-4">
          <fieldset disabled={readOnly} className="space-y-4 disabled:opacity-75">
          <div>
            <label className="block text-sm font-medium text-slate-300 mb-1">Schedule Name</label>
            <input
              type="text"
              value={name}
              onChange={e => setName(e.target.value)}
              placeholder="e.g. Weekly Performance Report"
              required
              className="w-full px-3 py-2 bg-slate-700 border border-slate-600 rounded-lg text-white placeholder-slate-400 focus:outline-none focus:border-blue-500"
            />
          </div>

          {/* Section 1: When does the report run? */}
          <div className="border border-slate-600/50 rounded-lg p-3 space-y-3">
            <h4 className="text-sm font-medium text-slate-300">When does the report run?</h4>

            <div>
              <label className="block text-xs text-slate-400 mb-1">Schedule type</label>
              <select
                value={scheduleType}
                onChange={e => {
                  const val = e.target.value as ScheduleType
                  setScheduleType(val)
                  setForceStandardDays([])
                  // Reset days to sensible defaults
                  if (val === 'weekly') setScheduleDays([0])
                  else if (val === 'monthly') setScheduleDays([1])
                  else if (val === 'quarterly') setQuarterDay(1)
                  else if (val === 'yearly') { setYearlyMonth(1); setYearlyDay(1) }
                }}
                className="w-full px-3 py-2 bg-slate-700 border border-slate-600 rounded-lg text-white focus:outline-none focus:border-blue-500"
              >
                {SCHEDULE_TYPE_OPTIONS.map(o => (
                  <option key={o.value} value={o.value}>{o.label}</option>
                ))}
              </select>
            </div>

            {/* Contextual day selector */}
            {scheduleType === 'daily' && (
              <p className="text-xs text-slate-500">Runs every day at 06:00 UTC</p>
            )}

            {scheduleType === 'weekly' && (
              <div>
                <label className="block text-xs text-slate-400 mb-1.5">Run on</label>
                <div className="flex flex-wrap gap-1.5">
                  {WEEKDAY_LABELS.map((label, i) => (
                    <button
                      key={i}
                      type="button"
                      onClick={() => toggleWeekday(i)}
                      className={`px-3 py-1.5 text-xs font-medium rounded-full border transition-colors ${dayPillClass(i)}`}
                    >
                      {label}
                    </button>
                  ))}
                </div>
                {/* Legend for weekly */}
                {hasAnyPeriodStartSelected && (
                  <div className="flex items-center gap-3 mt-2 text-[10px]">
                    {hasAutoPriorDays && (
                      <span className="flex items-center gap-1">
                        <span className="w-2.5 h-2.5 rounded-full bg-amber-500" />
                        <span className="text-slate-400">{periodStartLabel}</span>
                      </span>
                    )}
                    <span className="flex items-center gap-1">
                      <span className="w-2.5 h-2.5 rounded-full bg-blue-500" />
                      <span className="text-slate-400">Standard period</span>
                    </span>
                    <span className="text-slate-600">Click again to cycle</span>
                  </div>
                )}
              </div>
            )}

            {scheduleType === 'monthly' && (
              <div>
                <label className="block text-xs text-slate-400 mb-1.5">Run on day(s) of month</label>
                <div className="flex flex-wrap gap-1">
                  {Array.from({ length: 28 }, (_, i) => i + 1).map(d => (
                    <button
                      key={d}
                      type="button"
                      onClick={() => toggleMonthDay(d)}
                      className={`w-8 h-8 text-xs font-medium rounded border transition-colors ${dayPillClass(d)}`}
                    >
                      {d}
                    </button>
                  ))}
                  <button
                    type="button"
                    onClick={() => toggleMonthDay(-1)}
                    className={`px-2 h-8 text-xs font-medium rounded border transition-colors ${dayPillClass(-1)}`}
                  >
                    Last
                  </button>
                </div>
                {/* Legend for monthly */}
                {hasAnyPeriodStartSelected && (
                  <div className="flex items-center gap-3 mt-2 text-[10px]">
                    {hasAutoPriorDays && (
                      <span className="flex items-center gap-1">
                        <span className="w-2.5 h-2.5 rounded-full bg-amber-500" />
                        <span className="text-slate-400">{periodStartLabel}</span>
                      </span>
                    )}
                    <span className="flex items-center gap-1">
                      <span className="w-2.5 h-2.5 rounded-full bg-blue-500" />
                      <span className="text-slate-400">Standard period</span>
                    </span>
                    <span className="text-slate-600">Click again to cycle</span>
                  </div>
                )}
              </div>
            )}

            {scheduleType === 'quarterly' && (
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="block text-xs text-slate-400 mb-1">Quarter starts in</label>
                  <select
                    value={quarterStartMonth}
                    onChange={e => setQuarterStartMonth(parseInt(e.target.value))}
                    className="w-full px-3 py-2 bg-slate-700 border border-slate-600 rounded-lg text-white text-sm focus:outline-none focus:border-blue-500"
                  >
                    {MONTH_LABELS.map((label, i) => (
                      <option key={i + 1} value={i + 1}>{label}</option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className="block text-xs text-slate-400 mb-1">Run on day</label>
                  <input
                    type="number"
                    min={1}
                    max={28}
                    value={quarterDay}
                    onChange={e => setQuarterDay(Math.max(1, Math.min(28, parseInt(e.target.value) || 1)))}
                    className="w-full px-3 py-2 bg-slate-700 border border-slate-600 rounded-lg text-white text-sm focus:outline-none focus:border-blue-500"
                  />
                </div>
                <p className="col-span-2 text-xs text-slate-500">
                  Runs on day {quarterDay} of {MONTH_LABELS[quarterStartMonth - 1]}, {MONTH_LABELS[((quarterStartMonth - 1 + 3) % 12)]}, {MONTH_LABELS[((quarterStartMonth - 1 + 6) % 12)]}, {MONTH_LABELS[((quarterStartMonth - 1 + 9) % 12)]}
                </p>
              </div>
            )}

            {scheduleType === 'yearly' && (
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="block text-xs text-slate-400 mb-1">Month</label>
                  <select
                    value={yearlyMonth}
                    onChange={e => setYearlyMonth(parseInt(e.target.value))}
                    className="w-full px-3 py-2 bg-slate-700 border border-slate-600 rounded-lg text-white text-sm focus:outline-none focus:border-blue-500"
                  >
                    {MONTH_LABELS.map((label, i) => (
                      <option key={i + 1} value={i + 1}>{label}</option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className="block text-xs text-slate-400 mb-1">Day</label>
                  <input
                    type="number"
                    min={1}
                    max={31}
                    value={yearlyDay}
                    onChange={e => setYearlyDay(Math.max(1, Math.min(31, parseInt(e.target.value) || 1)))}
                    className="w-full px-3 py-2 bg-slate-700 border border-slate-600 rounded-lg text-white text-sm focus:outline-none focus:border-blue-500"
                  />
                </div>
              </div>
            )}
          </div>

          {/* Section 2: Report covers */}
          <div className="border border-slate-600/50 rounded-lg p-3 space-y-3">
            <h4 className="text-sm font-medium text-slate-300">Report covers</h4>

            <div className="flex flex-wrap gap-1.5">
              {PERIOD_WINDOW_OPTIONS.map(o => (
                <button
                  key={o.value}
                  type="button"
                  onClick={() => {
                    setPeriodWindow(o.value)
                    // Reset force_standard_days when window changes
                    setForceStandardDays([])
                  }}
                  title={o.description}
                  className={`px-3 py-1.5 text-xs font-medium rounded-full border transition-colors ${
                    periodWindow === o.value
                      ? 'bg-blue-600 border-blue-500 text-white'
                      : 'bg-slate-700 border-slate-600 text-slate-400 hover:border-slate-500'
                  }`}
                >
                  {o.label}
                </button>
              ))}
            </div>

            {/* Description of selected window */}
            <p className="text-xs text-slate-500">
              {PERIOD_WINDOW_OPTIONS.find(o => o.value === periodWindow)?.description}
            </p>

            {/* Trailing lookback inputs */}
            {periodWindow === 'trailing' && (
              <div className="flex items-center gap-2">
                <span className="text-xs text-slate-400">Last</span>
                <input
                  type="number"
                  min={1}
                  max={365}
                  value={lookbackValue}
                  onChange={e => setLookbackValue(Math.max(1, parseInt(e.target.value) || 1))}
                  className="w-20 px-2 py-1.5 bg-slate-700 border border-slate-600 rounded-lg text-white text-sm focus:outline-none focus:border-blue-500"
                />
                <select
                  value={lookbackUnit}
                  onChange={e => setLookbackUnit(e.target.value as LookbackUnit)}
                  className="px-2 py-1.5 bg-slate-700 border border-slate-600 rounded-lg text-white text-sm focus:outline-none focus:border-blue-500"
                >
                  {LOOKBACK_UNIT_OPTIONS.map(o => (
                    <option key={o.value} value={o.value}>{o.label}</option>
                  ))}
                </select>
              </div>
            )}
          </div>

          {/* Toggle switches */}
          <div className="space-y-3">
            {/* Enabled */}
            <div className="flex items-center justify-between">
              <span className="text-sm text-slate-300">Enabled (auto-generate on schedule)</span>
              <button
                type="button"
                role="switch"
                aria-checked={isEnabled}
                onClick={() => setIsEnabled(!isEnabled)}
                className={`relative inline-flex h-6 w-11 items-center rounded-full transition-colors ${
                  isEnabled ? 'bg-blue-600' : 'bg-slate-600'
                }`}
              >
                <span className={`inline-block h-4 w-4 rounded-full bg-white transition-transform ${
                  isEnabled ? 'translate-x-6' : 'translate-x-1'
                }`} />
              </button>
            </div>

            {/* AI-Powered Insights */}
            <div className="flex items-center justify-between">
              <span className="text-sm text-slate-300">AI-Powered Insights</span>
              <button
                type="button"
                role="switch"
                aria-checked={generateAiSummary}
                onClick={() => setGenerateAiSummary(!generateAiSummary)}
                className={`relative inline-flex h-6 w-11 items-center rounded-full transition-colors ${
                  generateAiSummary ? 'bg-blue-600' : 'bg-slate-600'
                }`}
              >
                <span className={`inline-block h-4 w-4 rounded-full bg-white transition-transform ${
                  generateAiSummary ? 'translate-x-6' : 'translate-x-1'
                }`} />
              </button>
            </div>

            {/* Expense Lookahead — only when expense goals are selected */}
            {goals.some(g => selectedGoalIds.includes(g.id) && g.target_type === 'expenses') && (
              <div className="flex items-center justify-between">
                <div>
                  <span className="text-sm text-slate-300">Next-period expense preview</span>
                  <span className="text-xs text-slate-500 ml-1">(upcoming bills)</span>
                </div>
                <button
                  type="button"
                  role="switch"
                  aria-checked={showExpenseLookahead}
                  onClick={() => setShowExpenseLookahead(!showExpenseLookahead)}
                  className={`relative inline-flex h-6 w-11 flex-shrink-0 items-center rounded-full transition-colors ${
                    showExpenseLookahead ? 'bg-blue-600' : 'bg-slate-600'
                  }`}
                >
                  <span className={`inline-block h-4 w-4 rounded-full bg-white transition-transform ${
                    showExpenseLookahead ? 'translate-x-6' : 'translate-x-1'
                  }`} />
                </button>
              </div>
            )}
          </div>

          {/* AI Provider — only visible when AI insights enabled */}
          {generateAiSummary && (
            <div>
              <label className="block text-sm font-medium text-slate-300 mb-1">AI Provider</label>
              <select
                value={aiProvider}
                onChange={e => setAiProvider(e.target.value)}
                className="w-full px-3 py-2 bg-slate-700 border border-slate-600 rounded-lg text-white focus:outline-none focus:border-blue-500"
              >
                <option value="">Default (first configured)</option>
                {configuredAIProviderOptions.map(o => (
                  <option key={o.value} value={o.value}>{o.label}</option>
                ))}
                {showSelectedUnconfiguredProvider && selectedAIProviderOption && (
                  <option value={selectedAIProviderOption.value} disabled>
                    {selectedAIProviderOption.label} (not configured)
                  </option>
                )}
              </select>
              <p className="mt-1 text-xs text-slate-500">
                Only providers with an active key in Settings are shown.
              </p>
              {aiProvider && (
                <button
                  type="button"
                  role="switch"
                  aria-checked={aiProviderFallback}
                  aria-label="Fall back to other providers"
                  title="When the selected provider fails, try the other configured providers"
                  onClick={() => setAiProviderFallback(!aiProviderFallback)}
                  className="mt-2 flex items-center justify-between w-full"
                >
                  <span className="text-sm text-slate-300">Fall back to other providers</span>
                  <span className={`relative inline-flex h-6 w-11 items-center rounded-full transition-colors ${
                    aiProviderFallback ? 'bg-blue-600' : 'bg-slate-600'
                  }`}>
                    <span className={`inline-block h-4 w-4 rounded-full bg-white transition-transform ${
                      aiProviderFallback ? 'translate-x-6' : 'translate-x-1'
                    }`} />
                  </span>
                </button>
              )}
            </div>
          )}

          {/* Email Recipients */}
          <div>
            <label className="block text-sm font-medium text-slate-300 mb-1">Email Recipients</label>
            <div className="flex gap-2">
              <input
                type="email"
                value={newRecipient}
                onChange={e => setNewRecipient(e.target.value)}
                onKeyDown={e => e.key === 'Enter' && (e.preventDefault(), addRecipient())}
                placeholder="Add email address"
                className="flex-1 px-3 py-2 bg-slate-700 border border-slate-600 rounded-lg text-white placeholder-slate-400 focus:outline-none focus:border-blue-500"
              />
              <button
                type="button"
                onClick={addRecipient}
                className="px-3 py-2 bg-slate-600 hover:bg-slate-500 text-white rounded-lg transition-colors"
              >
                <Plus className="w-4 h-4" />
              </button>
            </div>
            {recipients.length > 0 && (
              <div className="flex flex-col gap-2 mt-2">
                {recipients.map(r => (
                  <div key={r.email} className="flex items-center gap-2 px-2 py-1.5 bg-slate-700 border border-slate-600 rounded-lg text-sm text-slate-300">
                    <span className="flex-1 truncate">{r.email}</span>
                    <select
                      value={r.color_scheme}
                      onChange={e => setRecipients(recipients.map(
                        rc => rc.email === r.email
                          ? { ...rc, color_scheme: e.target.value as 'dark' | 'clean' }
                          : rc
                      ))}
                      className="px-1.5 py-0.5 bg-slate-600 border border-slate-500 rounded text-xs text-slate-200 focus:outline-none focus:border-blue-500"
                    >
                      <option value="dark">Dark</option>
                      <option value="clean">Clean</option>
                    </select>
                    <button
                      type="button"
                      onClick={() => removeRecipient(r.email)}
                      className="text-slate-500 hover:text-red-400 transition-colors"
                    >
                      <Trash2 className="w-3 h-3" />
                    </button>
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Link Goals */}
          {goals.length > 0 && (
            <div>
              <label className="block text-sm font-medium text-slate-300 mb-1">Include Goals</label>
              <div className="space-y-1.5">
                {goals.filter(g => g.is_active).map(goal => (
                  <label
                    key={goal.id}
                    className="flex items-center gap-2 p-2 bg-slate-700/50 rounded-lg cursor-pointer hover:bg-slate-700 transition-colors"
                  >
                    <input
                      type="checkbox"
                      checked={selectedGoalIds.includes(goal.id)}
                      onChange={() => toggleGoal(goal.id)}
                      className="rounded border-slate-600 bg-slate-700 text-blue-500 focus:ring-blue-500"
                    />
                    <span className="text-sm text-slate-300">{goal.name}</span>
                    <span className="text-xs text-slate-500 ml-auto">
                      {goal.target_currency === 'BTC' ? `${goal.target_value} BTC` : `$${goal.target_value.toLocaleString()}`}
                    </span>
                  </label>
                ))}
              </div>
            </div>
          )}

          {/* Chart Display Settings */}
          <div className="border border-slate-600/50 rounded-lg p-3 space-y-3">
            <h4 className="text-sm font-medium text-slate-300">Chart Display</h4>

            <div>
              <label className="block text-xs text-slate-400 mb-1">Chart Horizon</label>
              <select
                value={chartHorizon}
                onChange={e => setChartHorizon(e.target.value)}
                className="w-full px-3 py-2 bg-slate-700 border border-slate-600 rounded-lg text-white text-sm focus:outline-none focus:border-blue-500"
              >
                <option value="auto">Auto (Period x Multiplier)</option>
                <option value="elapsed">Elapsed (Fraction of days so far)</option>
                <option value="full">Full Timeline</option>
                <option value="custom">Custom Days</option>
              </select>
            </div>

            {(chartHorizon === 'auto' || chartHorizon === 'elapsed') && (
              <div>
                <label className="block text-xs text-slate-400 mb-1">
                  {chartHorizon === 'auto' ? 'Look-ahead Multiplier' : 'Elapsed Fraction'}
                </label>
                <input
                  type="number"
                  step="0.01"
                  min="0.01"
                  max="10"
                  value={lookaheadMultiplier}
                  onChange={e => setLookaheadMultiplier(e.target.value)}
                  className="w-full px-3 py-2 bg-slate-700 border border-slate-600 rounded-lg text-white text-sm focus:outline-none focus:border-blue-500"
                />
                <p className="text-xs text-slate-500 mt-1">
                  {chartHorizon === 'auto'
                    ? (() => {
                        const periodDays: Record<string, number> = {
                          daily: 1, weekly: 7, monthly: 30, quarterly: 90, yearly: 365,
                        }
                        const days = periodDays[scheduleType] || 30
                        const mult = parseFloat(lookaheadMultiplier) || 1
                        const ahead = Math.max(Math.round(days * mult), 1)
                        return `${scheduleType} (${days}d) x ${mult} = ${ahead} day${ahead !== 1 ? 's' : ''} look-ahead`
                      })()
                    : (() => {
                        const mult = parseFloat(lookaheadMultiplier) || 1
                        return `e.g. 12 days elapsed x ${mult} = ${Math.max(Math.round(12 * mult), 1)} days look-ahead`
                      })()
                  }
                </p>
              </div>
            )}

            {chartHorizon === 'custom' && (
              <div>
                <label className="block text-xs text-slate-400 mb-1">Days Ahead</label>
                <input
                  type="number"
                  min="7"
                  max="3650"
                  value={customHorizonDays}
                  onChange={e => setCustomHorizonDays(e.target.value)}
                  className="w-full px-3 py-2 bg-slate-700 border border-slate-600 rounded-lg text-white text-sm focus:outline-none focus:border-blue-500"
                  placeholder="Days ahead to show"
                />
              </div>
            )}

            {chartHorizon === 'full' && (
              <p className="text-xs text-slate-500">Shows entire timeline from start to target date</p>
            )}

            <div className="flex items-center gap-2">
              <input
                type="checkbox"
                id="showMinimap"
                checked={showMinimap}
                onChange={e => setShowMinimap(e.target.checked)}
                className="w-4 h-4 rounded border-slate-600 bg-slate-700 text-blue-500 focus:ring-blue-500"
              />
              <label htmlFor="showMinimap" className="text-xs text-slate-400">
                Show overview minimap when chart doesn't reach target
              </label>
            </div>
          </div>

          {/* Report Retention */}
          <div className="border border-slate-600/50 rounded-lg p-3 space-y-3">
            <h4 className="text-sm font-medium text-slate-300">Report Retention</h4>
            <p className="text-xs text-slate-500">
              Automatically delete old reports after each run. Leave blank to keep all reports.
              When both limits are set, a report is only deleted if it exceeds both.
            </p>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="block text-xs text-slate-400 mb-1">Keep last N reports</label>
                <input
                  type="number"
                  min="1"
                  value={retentionCount ?? ''}
                  onChange={e => setRetentionCount(e.target.value === '' ? null : parseInt(e.target.value, 10))}
                  placeholder="e.g. 4"
                  className="w-full px-3 py-2 bg-slate-700 border border-slate-600 rounded-lg text-white text-sm placeholder-slate-500 focus:outline-none focus:border-blue-500"
                />
              </div>
              <div>
                <label className="block text-xs text-slate-400 mb-1">Delete after N days</label>
                <input
                  type="number"
                  min="1"
                  value={retentionDays ?? ''}
                  onChange={e => setRetentionDays(e.target.value === '' ? null : parseInt(e.target.value, 10))}
                  placeholder="e.g. 90"
                  className="w-full px-3 py-2 bg-slate-700 border border-slate-600 rounded-lg text-white text-sm placeholder-slate-500 focus:outline-none focus:border-blue-500"
                />
              </div>
            </div>
          </div>

          </fieldset>

          <div className="flex justify-end space-x-3 pt-2">
            <button
              type="button"
              onClick={onClose}
              className="px-4 py-2 text-slate-300 hover:text-white hover:bg-slate-700 rounded-lg transition-colors"
            >
              {readOnly ? 'Close' : 'Cancel'}
            </button>
            {!readOnly && (
              <button
                type="submit"
                disabled={submitting || !name}
                className="px-4 py-2 bg-blue-600 hover:bg-blue-700 disabled:opacity-50 text-white font-medium rounded-lg transition-colors"
              >
                {submitting ? 'Saving...' : initialData ? 'Update' : 'Create'}
              </button>
            )}
          </div>
        </form>
      </div>
    </div>
  )
}
