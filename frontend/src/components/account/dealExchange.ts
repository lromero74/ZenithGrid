/**
 * Deal-exchange display helpers (synthesis §9 / member-c §4).
 *
 * The server derives every exchange figure; the UI never re-derives a
 * percentage. The one client-side derivation allowed here is the
 * lender/borrower relationship lines, replayed from the ledger exactly
 * like the backend's derive_state: borrow legs add slots from lender to
 * borrower, giveback_reversal legs subtract what they record.
 */

import type {
  DealExchangeLedgerEvent,
  DealExchangeLedgerPage,
} from '../../services/botRebalancerApi'

/** Points figure without float noise: at most 4 decimals, zeros trimmed. */
export function fmtPts(value: number): string {
  return String(Number(value.toFixed(4)))
}

/**
 * Open lender/borrower relationships from a group's FULL ledger replay.
 * Returns one line per side of each open pair, keyed by bot id. Pairs
 * whose borrows were fully given back produce no lines. Callers must
 * pass the complete history (see loadAllLedgerEvents) — a partial
 * replay would state relationships that may already be closed.
 */
export function deriveRelationships(
  events: DealExchangeLedgerEvent[],
  nameOf: (botId: number) => string
): Map<number, string[]> {
  const net = new Map<string, { lender: number; borrower: number; slots: number }>()
  for (const event of events) {
    if (event.kind !== 'borrow' && event.kind !== 'giveback_reversal') continue
    const sign = event.kind === 'borrow' ? 1 : -1
    for (const leg of event.legs) {
      const key = `${leg.lender_bot_id}:${event.borrower_bot_id}`
      const row = net.get(key) ?? {
        lender: leg.lender_bot_id,
        borrower: event.borrower_bot_id,
        slots: 0,
      }
      row.slots += sign * leg.slots
      net.set(key, row)
    }
  }
  const lines = new Map<number, string[]>()
  const push = (botId: number, text: string) => {
    const existing = lines.get(botId)
    if (existing) existing.push(text)
    else lines.set(botId, [text])
  }
  for (const { lender, borrower, slots } of net.values()) {
    if (slots <= 0) continue
    const noun = slots === 1 ? 'slot' : 'slots'
    push(lender, `lent ${slots} ${noun} to ${nameOf(borrower)}`)
    push(borrower, `borrowed ${slots} ${noun} from ${nameOf(lender)}`)
  }
  return lines
}

/**
 * The group's open relationship lines, or null when the ledger history
 * cannot be replayed completely (too large, or a page came back short)
 * — callers omit the lines rather than show a partial truth.
 */
export async function fetchGroupRelationships(
  fetchPage: (limit: number, offset: number) => Promise<DealExchangeLedgerPage>,
  baseCurrency: string,
  nameOf: (botId: number) => string
): Promise<Map<number, string[]> | null> {
  const events = await loadAllLedgerEvents(fetchPage)
  if (events === null) return null
  return deriveRelationships(
    events.filter((e) => e.base_currency === baseCurrency),
    nameOf
  )
}

const RELATIONSHIP_PAGE_SIZE = 200
// Beyond this many events the replay is skipped (relationship lines are
// omitted) rather than shown from a partial history.
const RELATIONSHIP_MAX_EVENTS = 1000

/**
 * Page through the whole account ledger for the relationship replay.
 * Every request is a bounded page from the endpoint; returns null when
 * the history is too large to replay truthfully or a page comes back
 * empty before the total is covered.
 */
export async function loadAllLedgerEvents(
  fetchPage: (limit: number, offset: number) => Promise<DealExchangeLedgerPage>
): Promise<DealExchangeLedgerEvent[] | null> {
  const events: DealExchangeLedgerEvent[] = []
  let offset = 0
  for (;;) {
    const page = await fetchPage(RELATIONSHIP_PAGE_SIZE, offset)
    events.push(...page.events)
    offset += page.events.length
    if (offset >= page.total) return events
    if (page.events.length === 0 || events.length >= RELATIONSHIP_MAX_EVENTS) return null
  }
}
