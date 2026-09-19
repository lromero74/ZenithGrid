import type { BotFormData } from '../../../components/bots'
import { countConditions } from '../helpers'

interface BotConfigSummaryProps {
  formData: BotFormData
  pairsLabel: string
  strategyLabel?: string
}

interface Stat {
  label: string
  value: string
}

function formatPct(value: number | undefined, fallback = '—'): string {
  if (value === undefined || value === null || Number.isNaN(value)) return fallback
  return `${value}%`
}

// Compact, read-only summary of a bot config — used by the Quick-Start repo's
// "View" action in place of opening the full (heavy) create/edit form.
// Deliberately shows only the handful of numbers that describe a strategy at
// a glance; the full form remains the place to inspect every field.
export function BotConfigSummary({ formData, pairsLabel, strategyLabel }: BotConfigSummaryProps) {
  const cfg = formData.strategy_config

  const sizingStats: Stat[] = [
    { label: 'Base Order', value: cfg.base_order_type === 'percentage'
      ? formatPct(cfg.base_order_percentage)
      : String(cfg.base_order_fixed ?? cfg.base_order_size ?? cfg.base_order_value ?? '—') },
    { label: 'Max Safety Orders', value: String(cfg.max_safety_orders ?? 0)
      + (cfg.grace_safety_orders ? ` (+${cfg.grace_safety_orders} grace)` : '') },
    { label: 'SO Deviation', value: formatPct(cfg.price_deviation) },
    { label: 'SO Step / Volume Scale', value: `${cfg.safety_order_step_scale ?? '—'} / ${cfg.safety_order_volume_scale ?? '—'}` },
  ]

  const exitStats: Stat[] = [
    { label: 'Take Profit', value: formatPct(cfg.take_profit_percentage) + (cfg.take_profit_mode ? ` (${cfg.take_profit_mode})` : '') },
    { label: 'Trailing Deviation', value: cfg.take_profit_mode === 'trailing' || cfg.trailing_take_profit
      ? formatPct(cfg.trailing_deviation ?? cfg.trailing_tp_deviation) : 'Off' },
    { label: 'Stop Loss', value: cfg.stop_loss_enabled ? formatPct(cfg.stop_loss_percentage) : 'Disabled' },
    { label: 'Max Concurrent Deals', value: String(cfg.max_concurrent_deals ?? '—') },
  ]

  const conditionStats: Stat[] = [
    { label: 'Entry Conditions', value: String(countConditions(cfg.base_order_conditions)) },
    { label: 'DCA Conditions', value: String(countConditions(cfg.safety_order_conditions)) },
    { label: 'Exit Conditions', value: String(countConditions(cfg.take_profit_conditions)) },
    { label: 'Check Interval', value: formData.check_interval_seconds ? `${formData.check_interval_seconds}s` : '—' },
  ]

  const aiPreset = cfg.ai_risk_preset || cfg.ai_provider
  const pairs = formData.product_ids ?? []

  return (
    <div className="space-y-4">
      {/* Header */}
      <div>
        <div className="flex flex-wrap items-center gap-2 mb-1">
          <h3 className="text-base font-semibold text-white break-words">{formData.name}</h3>
          <span className="text-[10px] font-bold px-1.5 py-0.5 rounded bg-slate-700 text-slate-300 uppercase">
            {formData.market_type || 'spot'}
          </span>
          {formData.exchange_type && (
            <span className="text-[10px] font-bold px-1.5 py-0.5 rounded bg-slate-700 text-slate-300 uppercase">
              {formData.exchange_type}
            </span>
          )}
          {aiPreset && (
            <span className="text-[10px] font-bold px-1.5 py-0.5 rounded bg-purple-500/20 text-purple-300 uppercase">
              AI: {String(aiPreset)}
            </span>
          )}
        </div>
        {formData.description && (
          <p className="text-sm text-slate-400 leading-relaxed">{formData.description}</p>
        )}
        <p className="text-xs text-slate-500 mt-1">
          {strategyLabel || formData.strategy_type} · Budget {formatPct(formData.budget_percentage)} · {pairsLabel}
        </p>
      </div>

      {/* Stat groups — single column on phones, 2-up from sm, keeps every
          orientation readable without horizontal scroll. */}
      <StatGroup title="Sizing" stats={sizingStats} />
      <StatGroup title="Exit" stats={exitStats} />
      <StatGroup title="Conditions" stats={conditionStats} />

      {/* Pairs */}
      {pairs.length > 0 && (
        <div>
          <div className="text-xs font-medium text-slate-400 mb-1.5">Pairs ({pairs.length})</div>
          <div className="flex flex-wrap gap-1 max-h-24 overflow-y-auto pr-1">
            {pairs.map((p) => (
              <span key={p} className="text-[10px] px-1.5 py-0.5 rounded bg-slate-700/70 text-slate-300 font-mono">
                {p}
              </span>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}

function StatGroup({ title, stats }: { title: string; stats: Stat[] }) {
  return (
    <div>
      <div className="text-xs font-medium text-slate-400 mb-1.5">{title}</div>
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
        {stats.map((s) => (
          <div key={s.label} className="bg-slate-900/60 border border-slate-700 rounded-lg px-2.5 py-2">
            <div className="text-[10px] text-slate-500 truncate">{s.label}</div>
            <div className="text-sm font-medium text-white truncate">{s.value}</div>
          </div>
        ))}
      </div>
    </div>
  )
}
