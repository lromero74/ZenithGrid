import AdvancedConditionBuilder, { strengthLabelFor } from './AdvancedConditionBuilder'
import type { Condition, ConditionExpression, Timeframe } from './AdvancedConditionBuilder'
import type { SoConditionPreviewResponse, SoServerWarning } from '../../services/api/bots'
import {
  TIMEFRAME_LABELS,
  TIMEFRAME_ORDER,
  TIMEFRAME_RANK,
  isExpressionEmpty,
  stepTimeframe,
  type SoOverrideMode,
} from './DCABudgetConfigForm.helpers'

// Draft row for one safety order. `customized` and `isGrace` are UI state
// only — the wire carries just { order_number, mode, conditions }.
export interface SoDraftRow {
  order_number: number
  mode: SoOverrideMode
  conditions: ConditionExpression
  customized: boolean
  isGrace: boolean
}

export interface SafetyOrderRowsProps {
  rows: SoDraftRow[]
  soMode: SoOverrideMode
  globalConditionById: Map<string, Condition>
  soPreview: SoConditionPreviewResponse | null
  soServerWarnings: SoServerWarning[]
  onUpdateRow: (orderNumber: number, patch: Partial<SoDraftRow>) => void
  onUpdateTimeframe: (
    orderNumber: number,
    groupId: string,
    conditionId: string,
    timeframe: Timeframe,
  ) => void
}

const OPERATOR_SYMBOLS: Record<string, string> = {
  greater_than: '>',
  less_than: '<',
  greater_equal: '≥',
  less_equal: '≤',
  crossing_above: 'X↑',
  crossing_below: 'X↓',
  equal: '=',
  increasing: '↗',
  decreasing: '↘',
}

export function describeCondition(c: Condition): string {
  const op = OPERATOR_SYMBOLS[c.operator] || c.operator
  const value =
    c.operator === 'increasing' || c.operator === 'decreasing'
      ? strengthLabelFor(c.value)
      : String(c.value)
  return `${c.type} ${op} ${value}`
}

// Per-order rows for the toggle-gated customization block. Pure presentational
// move from DCABudgetConfigForm — all state lives in the parent.
export default function SafetyOrderRows({
  rows,
  soMode,
  globalConditionById,
  soPreview,
  soServerWarnings,
  onUpdateRow,
  onUpdateTimeframe,
}: SafetyOrderRowsProps) {
  return (
    <>
      {rows.map((row) => {
        const n = row.order_number
        const isEmptyCustom = soMode === 'custom' && (!row.isGrace || row.customized) && isExpressionEmpty(row.conditions)
        const belowGlobal = soMode === 'escalate' && (!row.isGrace || row.customized) && row.conditions.groups.some(g =>
          g.conditions.some(c => {
            const global = globalConditionById.get(c.id)
            if (!global) return false
            return (TIMEFRAME_RANK[c.timeframe] ?? 0) < (TIMEFRAME_RANK[global.timeframe] ?? 0)
          }),
        )
        const preview = soPreview?.orders.find(o => o.order_number === n)
        const serverNotes = soServerWarnings.filter(w => w.order_number === n)
        const statusBadge = row.isGrace && !row.customized
          ? 'grace -> global fallback'
          : soMode === 'custom' ? 'custom' : 'escalated'

        return (
          <details
            key={n}
            open={n === 1}
            className="border border-slate-700 rounded-lg bg-slate-800/50"
          >
            <summary className="cursor-pointer px-3 py-2 flex items-center gap-2 hover:text-white text-slate-200">
              <span>SO{n}</span>
              <span className="text-xs text-slate-400">{statusBadge}</span>
              {row.isGrace && (
                <span className="text-xs text-amber-400">grace</span>
              )}
              {isEmptyCustom && (
                <span className="text-xs text-red-400">empty</span>
              )}
            </summary>
            <div className="px-3 pb-3 pt-1 space-y-3">
              {row.isGrace && !row.customized ? (
                <div className="flex items-center justify-between gap-2">
                  <p className="text-xs text-slate-400">
                    grace -&gt; global fallback: fills on the global Safety Order
                    Entry Conditions above.
                  </p>
                  <button
                    type="button"
                    onClick={() => onUpdateRow(n, { customized: true })}
                    className="text-xs text-blue-400 hover:text-blue-300 shrink-0"
                  >
                    Customize
                  </button>
                </div>
              ) : soMode === 'escalate' ? (
                <div className="space-y-2">
                  {row.conditions.groups.map(g => (
                    <div key={g.id} className="space-y-1">
                      {g.conditions.map(c => {
                        const global = globalConditionById.get(c.id)
                        return (
                          <div key={c.id} className="flex items-center gap-2 text-sm">
                            <span className="text-slate-300 flex-1">
                              {describeCondition(c)}
                              {global && (
                                <span className="text-xs text-slate-500 ml-2">
                                  global {TIMEFRAME_LABELS[global.timeframe] || global.timeframe}
                                </span>
                              )}
                            </span>
                            <button
                              type="button"
                              title="Step timeframe down"
                              onClick={() => onUpdateTimeframe(n, g.id, c.id, stepTimeframe(c.timeframe, -1))}
                              className="px-2 py-0.5 rounded bg-slate-700 text-slate-200 border border-slate-600 hover:bg-slate-600"
                            >
                              −
                            </button>
                            <select
                              aria-label={`SO${n} ${describeCondition(c)} timeframe`}
                              value={c.timeframe}
                              onChange={(e) => onUpdateTimeframe(n, g.id, c.id, e.target.value as Timeframe)}
                              className="bg-slate-700 text-white px-2 py-1 rounded border border-slate-600 text-sm"
                            >
                              {TIMEFRAME_ORDER.map(tf => (
                                <option key={tf} value={tf}>
                                  {TIMEFRAME_LABELS[tf]}
                                </option>
                              ))}
                            </select>
                            <button
                              type="button"
                              title="Step timeframe up"
                              onClick={() => onUpdateTimeframe(n, g.id, c.id, stepTimeframe(c.timeframe, 1))}
                              className="px-2 py-0.5 rounded bg-slate-700 text-slate-200 border border-slate-600 hover:bg-slate-600"
                            >
                              +
                            </button>
                          </div>
                        )
                      })}
                    </div>
                  ))}
                  {belowGlobal && (
                    <p className="text-xs text-amber-400">
                      SO{n} timeframe below global — fills earlier than the global set.
                    </p>
                  )}
                </div>
              ) : (
                <div>
                  <AdvancedConditionBuilder
                    title={`SO${n} conditions`}
                    description={`Custom fill conditions for safety order ${n}. Price target must still be met first.`}
                    expression={row.conditions}
                    onChange={(expression) => onUpdateRow(n, { conditions: expression, customized: true })}
                  />
                  {isEmptyCustom && (
                    <p className="text-xs text-red-400 mt-2">
                      SO{n} has no conditions — it will never fill
                    </p>
                  )}
                </div>
              )}
              {serverNotes.map((w, i) => (
                <p key={i} className="text-xs text-amber-400">
                  Server {w.code}: {w.message}
                </p>
              ))}
              {preview && (
                <div className="text-xs text-slate-400 border-t border-slate-700 pt-2">
                  <p>
                    Preview ({preview.inherited ? 'inherited' : preview.source}): {preview.summary}
                  </p>
                  {preview.fills.map((f, i) => (
                    <p key={i} className="text-slate-300">{f.label}</p>
                  ))}
                </div>
              )}
            </div>
          </details>
        )
      })}
    </>
  )
}
