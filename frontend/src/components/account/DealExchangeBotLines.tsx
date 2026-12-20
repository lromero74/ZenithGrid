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

export function DealExchangeModeStrip() {
  return (
    <div className="rounded border border-emerald-700/40 bg-emerald-900/10 px-3 py-2.5">
      <p className="text-xs font-medium text-slate-200">
        Deal exchange is on for this group
      </p>
      <p className="text-xs text-slate-500">
        Bots at their deal max borrow one deal slot at a time from the bot
        with the most deals available. Percentages follow the slots, and
        borrowed slots return as deals close. Configured % and max deals
        stay yours — the exchange never edits them. Turning deal exchange
        on or off is not part of this panel yet.
      </p>
    </div>
  )
}
