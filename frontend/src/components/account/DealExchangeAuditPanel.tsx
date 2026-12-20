/**
 * DealExchangeAuditPanel
 *
 * Group audit panel backed by GET /api/bots/rebalancer/ledger
 * (paginated, newest first, account-scoped). The endpoint has no
 * currency filter, so rows are matched to this group by base_currency
 * client-side; pagination advances by the raw page counts the endpoint
 * returns — never an unbounded fetch. Rendered only for groups with
 * deal_exchange_enabled, so unflagged groups make no ledger requests.
 */

import { useCallback, useEffect, useRef, useState } from 'react'
import { RefreshCw } from 'lucide-react'
import {
  getRebalancerLedger,
  type DealExchangeLedgerEvent,
  type RebalancerBot,
} from '../../services/botRebalancerApi'
import { fmtPts } from './dealExchange'

const PAGE_SIZE = 25

const KIND_LABELS: Record<string, string> = {
  borrow: 'Borrow',
  giveback_reversal: 'Give-back reversal',
}

interface DealExchangeAuditPanelProps {
  accountId: number
  baseCurrency: string
  bots: RebalancerBot[]
}

export function DealExchangeAuditPanel({ accountId, baseCurrency, bots }: DealExchangeAuditPanelProps) {
  const [events, setEvents] = useState<DealExchangeLedgerEvent[]>([])
  const [total, setTotal] = useState(0)
  const [fetched, setFetched] = useState(0)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const generation = useRef(0)
  const botsRef = useRef(bots)
  botsRef.current = bots

  const botName = useCallback(
    (botId: number) => botsRef.current.find((b) => b.id === botId)?.name ?? `Bot #${botId}`,
    []
  )

  const loadPage = useCallback(
    async (offset: number) => {
      const gen = ++generation.current
      setLoading(true)
      setError(null)
      try {
        const page = await getRebalancerLedger(accountId, PAGE_SIZE, offset)
        if (gen !== generation.current) return
        setEvents((prev) =>
          offset === 0 ? page.events : [...prev, ...page.events]
        )
        setTotal(page.total)
        setFetched(offset + page.events.length)
      } catch (err) {
        if (gen !== generation.current) return
        setError('Failed to load the deal-exchange ledger.')
        console.error(err)
      } finally {
        if (gen === generation.current) setLoading(false)
      }
    },
    [accountId]
  )

  useEffect(() => {
    void loadPage(0)
  }, [loadPage, baseCurrency])

  const groupEvents = events.filter((e) => e.base_currency === baseCurrency)
  const hasMore = fetched < total

  return (
    <div className="rounded border border-slate-600/50 bg-slate-700/30 px-3 py-2.5">
      <p className="text-xs font-medium text-slate-200">
        Deal exchange audit — {baseCurrency}
      </p>
      {error && (
        <p className="text-xs text-red-400 mt-1">
          {error}{' '}
          <button
            type="button"
            onClick={() => void loadPage(0)}
            className="underline hover:text-red-300"
          >
            Retry
          </button>
        </p>
      )}
      {!error && groupEvents.length === 0 && !loading && (
        <p className="text-xs text-slate-500 mt-1">No exchange events yet.</p>
      )}
      <ul className="mt-1.5 space-y-2">
        {groupEvents.map((event) => (
          <li key={event.id} className="text-xs text-slate-400">
            <p className="text-slate-300">
              #{event.id} · {KIND_LABELS[event.kind] ?? event.kind} · Borrower:{' '}
              {botName(event.borrower_bot_id)} · Cycle {event.cycle_key}
              {event.created_at
                ? ` · ${new Date(event.created_at).toLocaleString()}`
                : ''}
            </p>
            <p>
              Borrower points: {fmtPts(event.borrower_points)} pts · Dust after:{' '}
              {event.dust_after !== null ? `${fmtPts(event.dust_after)} pts` : '—'}
            </p>
            {event.reverses_event_id !== null && (
              <p>Reverses event #{event.reverses_event_id}</p>
            )}
            {event.legs.map((leg, legIdx) => (
              <p key={legIdx}>
                {botName(leg.lender_bot_id)} — {leg.slots}{' '}
                {leg.slots === 1 ? 'slot' : 'slots'}, {fmtPts(leg.points)} pts ·
                dust spent {fmtPts(leg.dust_spent)} · dust created{' '}
                {fmtPts(leg.dust_created)}
              </p>
            ))}
          </li>
        ))}
      </ul>
      <div className="mt-2 flex items-center gap-3">
        {loading && (
          <span className="flex items-center gap-1.5 text-xs text-slate-500">
            <RefreshCw className="w-3.5 h-3.5 animate-spin" /> Loading…
          </span>
        )}
        {hasMore && !loading && (
          <button
            type="button"
            onClick={() => void loadPage(fetched)}
            className="text-xs px-2.5 py-1 rounded-full border bg-slate-700/60 text-slate-300 border-slate-600/60 hover:text-white transition-colors"
          >
            Load more
          </button>
        )}
        {total > 0 && (
          <span className="text-xs text-slate-500">
            {fetched} of {total} events loaded
          </span>
        )}
      </div>
    </div>
  )
}

export default DealExchangeAuditPanel
