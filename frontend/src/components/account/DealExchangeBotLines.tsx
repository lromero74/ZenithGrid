/**
 * Deal-exchange row UI for BotBudgetRebalancer (synthesis §9): the
 * slot-first per-bot block and the flagged-group mode strip. Kept in
 * its own file so BotBudgetRebalancer stays under the file-size cap.
 */

import type { RebalancerBot } from '../../services/botRebalancerApi'
import { fmtPts } from './dealExchange'

type Num = number | null | undefined

function isNum(v: Num): v is number {
  return typeof v === 'number'
}

/**
 * The slot-first exchange block for one bot row (synthesis §9): the
 * configured values (the user's, read-only here), open / allowed deals
 * with the signed slot chip, and the effective % WITH its derivation —
 * configured % + points gained − points surrendered, dust shown beside
 * it. Any null derived figure renders as "not computable", never as 0
 * and never as the configured value.
 */
export function DealExchangeBotLines({
  bot,
  targetPct,
  relationshipLines,
}: {
  bot: RebalancerBot
  targetPct: number
  relationshipLines?: string[]
}) {
  const net = bot.deal_exchange_net_slots
  const gained = bot.deal_exchange_points_gained
  const surrendered = bot.deal_exchange_points_surrendered
  const dust = bot.deal_exchange_dust_balance
  const effectiveMax = bot.effective_max_deals
  const effectivePct = bot.deal_exchange_effective_pct
  const computable =
    isNum(net) && isNum(gained) && isNum(surrendered) && isNum(dust) && isNum(effectiveMax)
  return (
    <div className="text-xs text-slate-400 space-y-0.5">
      <p>
        Configured {targetPct.toFixed(1)}% · max{' '}
        {isNum(bot.configured_max_deals) ? bot.configured_max_deals : 'not computable'}{' '}
        deals
      </p>
      {computable ? (
        <>
          <p className="flex items-center gap-2">
            <span>
              {bot.open_positions_count} open / {effectiveMax} allowed
            </span>
            {net !== 0 && (
              <span
                className={`px-1.5 py-0.5 rounded border font-mono ${
                  net > 0
                    ? 'bg-emerald-900/40 text-emerald-300 border-emerald-700/40'
                    : 'bg-slate-700 text-slate-300 border-slate-600/60'
                }`}
                title={
                  net > 0
                    ? 'Deal exchange: this bot borrowed deal slots from the group'
                    : 'Deal exchange: this bot lent deal slots to the group'
                }
              >
                {net > 0
                  ? `+${net} ${net === 1 ? 'deal' : 'deals'} borrowed`
                  : `−${Math.abs(net)} ${Math.abs(net) === 1 ? 'deal' : 'deals'} lent`}
              </span>
            )}
          </p>
          {isNum(effectivePct) ? (
            <p>
              Effective {fmtPts(effectivePct)}% = {fmtPts(targetPct)} configured +{' '}
              {fmtPts(gained)} pts gained − {fmtPts(surrendered)} pts surrendered ·
              Dust: {fmtPts(dust)} pts
            </p>
          ) : (
            <>
              <p>
                {fmtPts(targetPct)} configured + {fmtPts(gained)} pts gained −{' '}
                {fmtPts(surrendered)} pts surrendered · Dust: {fmtPts(dust)} pts
              </p>
              <p>Effective % not computable</p>
            </>
          )}
          {relationshipLines?.map((line) => (
            <p key={line} className="text-slate-500">
              {line}
            </p>
          ))}
        </>
      ) : (
        <>
          <p>Deal exchange figures not computable</p>
          <p>Effective % not computable</p>
        </>
      )}
    </div>
  )
}

/**
 * The deal-exchange group switch (step 1f): replaces the 1e read-only
 * mode strip. Toggling only stages the value in panel state — it is
 * carried by the group's Save payload (deal_exchange_enabled), exactly
 * like the panel's other group fields. A flagged group runs the
 * exchange pass instead of adaptive (enforced downstream, steps
 * 1b/1c); this switch adds no behavior of its own.
 */
export function DealExchangeToggle({
  enabled,
  baseCurrency,
  onToggle,
}: {
  enabled: boolean
  baseCurrency: string
  onToggle: () => void
}) {
  return (
    <div
      className={`flex items-center gap-3 rounded border px-3 py-2.5 ${
        enabled
          ? 'border-emerald-700/40 bg-emerald-900/10'
          : 'border-slate-600/50 bg-slate-700/30'
      }`}
    >
      <button
        role="switch"
        aria-checked={enabled}
        aria-label={`Deal exchange for ${baseCurrency} group`}
        onClick={onToggle}
        className={`relative h-5 w-9 shrink-0 rounded-full transition-colors ${
          enabled ? 'bg-emerald-600' : 'bg-slate-600'
        }`}
      >
        <span
          className={`absolute top-0.5 h-4 w-4 rounded-full bg-white transition-all ${
            enabled ? 'left-[18px]' : 'left-0.5'
          }`}
        />
      </button>
      <div className="min-w-0">
        <p className="text-xs font-medium text-slate-200">Deal exchange</p>
        <p className="text-xs text-slate-500">
          {enabled
            ? 'Bots at their deal max borrow one deal slot at a time from the bot with the most deals available. Percentages follow the slots, and borrowed slots return as deals close. Configured % and max deals stay yours — the exchange never edits them.'
            : 'Let bots at their deal max borrow deal slots from bots with deals available. Percentages follow the slots; configured % and max deals stay yours.'}
        </p>
      </div>
    </div>
  )
}
