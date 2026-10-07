import { useEffect, useRef } from 'react'

interface IdentifiedPosition {
  id: number
}

/**
 * Calls `onClosed` when a position that was previously in the open list is no
 * longer there (bot take-profit, limit fill, manual/panic sell, ...). Used to
 * refresh stats that are derived from CLOSED positions (page summary), which
 * otherwise only update on a slow poll. Resets when the account changes so a
 * switch is never mistaken for a close.
 */
export const usePositionCloseRefresh = (
  openPositions: IdentifiedPosition[] | undefined,
  accountId: number | null | undefined,
  onClosed: () => void,
) => {
  const prev = useRef<{ accountId: number | null | undefined; ids: Set<number> } | null>(null)
  const onClosedRef = useRef(onClosed)
  onClosedRef.current = onClosed

  useEffect(() => {
    if (!openPositions) return
    const ids = new Set(openPositions.map((p) => p.id))
    const last = prev.current
    prev.current = { accountId, ids }
    if (!last || last.accountId !== accountId) return
    for (const id of last.ids) {
      if (!ids.has(id)) {
        onClosedRef.current()
        return
      }
    }
  }, [openPositions, accountId])
}
