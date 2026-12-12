/**
 * Shared viewport memory for lightweight-charts panels: fit once, then
 * follow live data only until the user moves the viewport themselves.
 *
 * Every panel that refits on each data refresh yanks a manual pan back the
 * moment an update arrives. The rule here: the first load (and any dataset
 * identity change) frames everything; afterwards the panel follows realtime
 * only while its visible range still matches the last range WE set. The
 * moment the user pans or zooms, the viewport is theirs until the next
 * identity change (pair/timeframe/type) or a fresh mount.
 */

import { useCallback, useMemo, useRef } from 'react'

export interface ViewportMemory {
  fitKey: string | null
  from: number
  to: number
  valid: boolean
}

export interface ViewportTimeScale {
  fitContent(): void
  scrollToRealTime(): void
  getVisibleLogicalRange(): { from: number; to: number } | null
  setVisibleRange(range: { from: unknown; to: unknown }): void
}

export function createViewportMemory(): ViewportMemory {
  return { fitKey: null, from: 0, to: 0, valid: false }
}

const RANGE_EPSILON = 1e-6

function capture(
  memory: ViewportMemory,
  range: { from: number; to: number } | null,
): void {
  if (range) {
    memory.from = range.from
    memory.to = range.to
    memory.valid = true
  }
}

/**
 * A synced chart group: subscribe charts by id and every pan/zoom on one
 * is fanned out to the rest, with an internal guard (released async, as on
 * the charts page) swallowing the echo instead of looping. A chart with
 * no data yet is skipped, not fatal.
 */
export interface SyncedTimeScales {
  subscribe(id: string, chart: { timeScale(): ViewportSyncTimeScale }): void
  unsubscribe(id: string): void
  syncFrom(sourceId: string, timeRange: { from: unknown; to: unknown } | null): void
  clear(): void
}

export interface ViewportSyncTimeScale {
  setVisibleRange(range: { from: unknown; to: unknown }): void
  subscribeVisibleTimeRangeChange(callback: (range: { from: unknown; to: unknown } | null) => void): void
  unsubscribeVisibleTimeRangeChange(callback: (range: { from: unknown; to: unknown } | null) => void): void
}

/**
 * Owns one panel group's sync wiring (registry + echo guard + per-chart
 * subscriptions). Replaces hand-rolled isSyncingRef/syncCallbacksRef pairs:
 * the group fits in one hook, and the guard lives next to the fan-out it
 * protects. Unsubscribing a chart stops its updates; clear() drops the
 * whole group without touching the charts themselves (callers still own
 * creation and removal).
 */
export function useSyncedTimeScales(): SyncedTimeScales {
  const stateRef = useRef<{
    syncing: boolean
    charts: Map<string, { timeScale(): ViewportSyncTimeScale }>
    callbacks: Map<string, (range: { from: unknown; to: unknown } | null) => void>
  } | null>(null)
  if (stateRef.current === null) {
    stateRef.current = { syncing: false, charts: new Map(), callbacks: new Map() }
  }

  const syncFrom = useCallback((sourceId: string, timeRange: { from: unknown; to: unknown } | null) => {
    const state = stateRef.current
    if (state === null || state.syncing || timeRange === null) return
    state.syncing = true
    try {
      const targets = new Map<string, { timeScale(): Pick<ViewportSyncTimeScale, 'setVisibleRange'> }>()
      state.charts.forEach((chart, id) => {
        if (id !== sourceId) targets.set(id, chart)
      })
      syncVisibleRangeToAll(sourceId, timeRange, targets)
    } finally {
      setTimeout(() => {
        if (stateRef.current !== null) stateRef.current.syncing = false
      }, 0)
    }
  }, [])

  const subscribe = useCallback((id: string, chart: { timeScale(): ViewportSyncTimeScale }) => {
    const state = stateRef.current
    if (state === null) return
    state.charts.set(id, chart)
    const callback = (timeRange: { from: unknown; to: unknown } | null) => syncFrom(id, timeRange)
    state.callbacks.set(id, callback)
    chart.timeScale().subscribeVisibleTimeRangeChange(callback)
  }, [syncFrom])

  const unsubscribe = useCallback((id: string) => {
    const state = stateRef.current
    if (state === null) return
    const chart = state.charts.get(id)
    const callback = state.callbacks.get(id)
    if (chart !== undefined && callback !== undefined) {
      try {
        chart.timeScale().unsubscribeVisibleTimeRangeChange(callback)
      } catch {
        // Already unsubscribed
      }
    }
    state.charts.delete(id)
    state.callbacks.delete(id)
  }, [])

  const clear = useCallback(() => {
    const state = stateRef.current
    if (state === null) return
    state.callbacks.forEach((callback, id) => {
      const chart = state.charts.get(id)
      if (chart !== undefined) {
        try {
          chart.timeScale().unsubscribeVisibleTimeRangeChange(callback)
        } catch {
          // Already unsubscribed
        }
      }
    })
    state.charts.clear()
    state.callbacks.clear()
  }, [])

  return useMemo(() => ({ subscribe, unsubscribe, syncFrom, clear }), [subscribe, unsubscribe, syncFrom, clear])
}

/**
 * Copy one chart's visible time range to every other chart in the group
 * (main + indicator sub-panels) so pans and zooms stay vertically aligned.
 * Call from each chart's visible-range subscription with that chart's id;
 * the caller's isSyncing guard (released async, as on the charts page)
 * prevents echo loops. A chart with no data yet is skipped, not fatal.
 */
export function syncVisibleRangeToAll(
  sourceId: string,
  timeRange: { from: unknown; to: unknown } | null,
  charts: ReadonlyMap<string, { timeScale(): Pick<ViewportTimeScale, 'setVisibleRange'> }>,
): void {
  if (!timeRange) return
  charts.forEach((chart, id) => {
    if (id !== sourceId) {
      try {
        chart.timeScale().setVisibleRange(timeRange)
      } catch {
        // Chart may not have data yet
      }
    }
  })
}

/**
 * Fit on first load / identity change; otherwise follow realtime only when
 * the user has not moved the viewport since we last set it. Never touches
 * a user-owned viewport.
 */
export function respectUserViewport(
  timeScale: Pick<ViewportTimeScale, 'fitContent' | 'scrollToRealTime' | 'getVisibleLogicalRange'>,
  fitKey: string,
  memory: ViewportMemory,
): void {
  if (memory.fitKey !== fitKey) {
    timeScale.fitContent()
    memory.fitKey = fitKey
    capture(memory, timeScale.getVisibleLogicalRange())
    return
  }
  const range = timeScale.getVisibleLogicalRange()
  if (
    range &&
    memory.valid &&
    Math.abs(range.from - memory.from) < RANGE_EPSILON &&
    Math.abs(range.to - memory.to) < RANGE_EPSILON
  ) {
    timeScale.scrollToRealTime()
    capture(memory, timeScale.getVisibleLogicalRange())
  }
  // Else: the user panned or zoomed -- leave their viewport alone and keep
  // the old baseline so later refreshes keep respecting it too.
}
