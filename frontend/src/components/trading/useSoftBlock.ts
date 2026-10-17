import { useState, useEffect, useRef, useCallback, useMemo } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  SOFT_BLOCK_PLOT_MARGIN_LEFT,
  SOFT_BLOCK_PLOT_MARGIN_RIGHT,
  clientXToFrac,
  fetchSoftBlockState,
  flaggedBoundaryFrac,
  flaggedProductIds,
  handleFracToN,
  measurePlotGeom,
  nToHandleFrac,
  saveSoftBlockConfig,
  type SoftBlockPair,
  type SoftBlockPlotGeom,
} from './softBlock'

// Soft-block losers state (account-scoped, single stored N). Server
// snapshot via GET realized-pnl?by_pair=1; drafts preview locally and
// persist on commit (toggle/input commit, drag release, arrow keys).
// Pure index math lives in softBlock.ts and is unit-tested there.

// Failed saves retry automatically after this delay, up to the attempt cap.
const SAVE_RETRY_DELAY_MS = 3000
const SAVE_MAX_ATTEMPTS = 5

// Plot-geometry retries after mount (animation frames, ~2s budget).
const MAX_MEASURE_ATTEMPTS = 120
export function useSoftBlock(
  accountId: number | undefined,
  pairCount: number,
  chartOrderedPairIds: string[] = [],
) {
  const queryClient = useQueryClient()
  const { data: softBlock } = useQuery({
    queryKey: ['soft-block', accountId],
    queryFn: () => fetchSoftBlockState(accountId as number),
    enabled: accountId != null,
  })
  const [draftEnabled, setDraftEnabled] = useState<boolean | null>(null)
  const [draftN, setDraftN] = useState<number | null>(null)
  const [nText, setNText] = useState<string | null>(null)
  const [nFocused, setNFocused] = useState(false)
  const [dragging, setDragging] = useState(false)
  const draggingRef = useRef(false)
  const draftNRef = useRef<number | null>(null)
  const handleRef = useRef<HTMLDivElement | null>(null)
  // Wrapper node as state, not a bare ref: the by-pair wrapper mounts late
  // (chartMounted deferral) and remounts on tab switches with no pairCount
  // change, and a ref object gives the measure effect no re-run trigger —
  // which stranded plotGeom null/stale behind the axis-blind margin
  // fallback. A callback ref re-runs measurement on every (re)mount.
  const [plotWrapNode, setPlotWrapNode] = useState<HTMLDivElement | null>(null)
  const plotWrapRef = useCallback((node: HTMLDivElement | null) => {
    setPlotWrapNode(node)
  }, [])

  const serverEnabled = softBlock?.enabled ?? false
  const serverN = softBlock?.n ?? 0
  const softPairs: SoftBlockPair[] = useMemo(() => softBlock?.pairs ?? [], [softBlock])
  const softWindowDays = softBlock?.window_days ?? 30
  const effectiveEnabled = draftEnabled ?? serverEnabled
  const effectiveN = draftN ?? serverN
  // Displayed shade follows the backend `blocked` flags, not rank<=N.
  const blockedIds = useMemo(
    () => flaggedProductIds(softPairs, effectiveEnabled),
    [softPairs, effectiveEnabled],
  )
  // Displayed line follows the flagged bars' actual chart positions so shade
  // and handle cohere even when dust ties sort a flagged bar left of the
  // N/k boundary. While dragging (or with an unsaved N draft) the line
  // previews the pointer math instead of snapping to server flags.
  const handleFrac = useMemo(() => {
    if (dragging || draftN !== null || chartOrderedPairIds.length === 0) {
      return nToHandleFrac(effectiveN, pairCount)
    }
    return flaggedBoundaryFrac(
      chartOrderedPairIds.map((id) => blockedIds.has(id)),
      effectiveN,
    )
  }, [dragging, draftN, chartOrderedPairIds, blockedIds, effectiveN, pairCount])

  const prefersReducedMotion =
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches

  useEffect(() => { draftNRef.current = draftN }, [draftN])
  // Keep the numeric input in sync with N unless the user is editing it
  useEffect(() => {
    if (!nFocused) setNText(String(effectiveN))
  }, [effectiveN, nFocused])

  // Last persist failure stays visible until the save lands: drafts are
  // kept (never silently reverted) and the save is retried automatically
  // (bounded) plus on demand via retrySave.
  const [saveError, setSaveError] = useState(false)
  const saveAttemptsRef = useRef(0)
  const retryTimerRef = useRef<number | null>(null)
  const pendingSaveRef = useRef<{ enabled: boolean; n: number } | null>(null)
  const persistSoftBlockRef = useRef<(enabled: boolean, n: number) => Promise<void>>(async () => {})

  const persistSoftBlock = useCallback(async (enabled: boolean, n: number) => {
    if (accountId == null) return
    pendingSaveRef.current = { enabled, n }
    setSaveError(false)
    try {
      const saved = await saveSoftBlockConfig(accountId, enabled, n)
      pendingSaveRef.current = null
      saveAttemptsRef.current = 0
      setSaveError(false)
      queryClient.setQueryData(['soft-block', accountId], (prev: unknown) => ({
        ...((prev ?? {}) as object),
        account_id: accountId,
        enabled: saved.enabled,
        n: saved.n,
        window_days: (softBlock?.window_days ?? 30),
        pairs: softPairs,
      }))
      setDraftEnabled(null)
      setDraftN(null)
    } catch {
      // Keep drafts applied so the controls still show the intended values.
      saveAttemptsRef.current += 1
      setSaveError(true)
      if (saveAttemptsRef.current < SAVE_MAX_ATTEMPTS) {
        if (retryTimerRef.current !== null) window.clearTimeout(retryTimerRef.current)
        retryTimerRef.current = window.setTimeout(() => {
          const pending = pendingSaveRef.current
          if (pending) void persistSoftBlockRef.current(pending.enabled, pending.n)
        }, SAVE_RETRY_DELAY_MS)
      }
    }
  }, [accountId, queryClient, softBlock?.window_days, softPairs])

  useEffect(() => { persistSoftBlockRef.current = persistSoftBlock }, [persistSoftBlock])
  // A fresh user commit re-arms the retry budget; drop pending retries on unmount.
  const noteCommit = useCallback(() => {
    saveAttemptsRef.current = 0
    if (retryTimerRef.current !== null) window.clearTimeout(retryTimerRef.current)
  }, [])
  useEffect(() => () => {
    if (retryTimerRef.current !== null) window.clearTimeout(retryTimerRef.current)
  }, [])

  const retrySave = useCallback(() => {
    noteCommit()
    void persistSoftBlock(draftEnabled ?? serverEnabled, draftNRef.current ?? serverN)
  }, [noteCommit, persistSoftBlock, draftEnabled, serverEnabled, serverN])

  const commitEnabled = useCallback((enabled: boolean) => {
    noteCommit()
    setDraftEnabled(enabled)
    void persistSoftBlock(enabled, draftNRef.current ?? serverN)
  }, [noteCommit, persistSoftBlock, serverN])

  const commitN = useCallback((raw: string) => {
    const parsed = Number.parseInt(raw, 10)
    if (!Number.isFinite(parsed) || parsed < 0) {
      setDraftN(null)
      setNText(String(draftNRef.current ?? serverN))
      return
    }
    setDraftN(parsed)
    draftNRef.current = parsed
    noteCommit()
    void persistSoftBlock(draftEnabled ?? serverEnabled, parsed)
  }, [noteCommit, persistSoftBlock, draftEnabled, serverEnabled, serverN])

  const handleNChange = useCallback((value: string) => {
    setNText(value)
    const parsed = Number.parseInt(value, 10)
    if (Number.isFinite(parsed) && parsed >= 0) setDraftN(parsed)
  }, [])

  // Measured plot geometry: recharts adds YAxis widths on top of the
  // BarChart margins, so the rendered grid is measured. ResponsiveContainer
  // lays the grid out asynchronously after mount, and the wrapper itself
  // never resizes for it — so a single post-mount pass plus ResizeObserver
  // on the wrapper is not enough: re-measure on subtree mutations and retry
  // on animation frames until the grid is measurable (bounded). Runs on
  // every wrapper (re)mount (plotWrapNode), not just pairCount changes, so
  // a late mount or a tab-switch remount re-engages measurement with a fresh
  // attempt budget instead of stranding the observers on a detached node.
  // Null until measurable — handle/drag fall back to the margin constants
  // meanwhile; the last good geom is kept across detach gaps (never hidden).
  const [plotGeom, setPlotGeom] = useState<SoftBlockPlotGeom | null>(null)
  useEffect(() => {
    const wrap = plotWrapNode
    if (!wrap) return
    let cancelled = false
    let scheduled: number | null = null
    let attempts = 0
    const schedule = () => {
      if (typeof window.requestAnimationFrame === 'function') {
        scheduled = window.requestAnimationFrame(measure)
      } else {
        scheduled = window.setTimeout(measure, 50)
      }
    }
    const measure = () => {
      scheduled = null
      if (cancelled) return
      const g = measurePlotGeom(wrap)
      if (g) {
        setPlotGeom((prev) => {
          if (prev && prev.left === g.left && prev.width === g.width) return prev
          return g
        })
        return
      }
      if (attempts++ < MAX_MEASURE_ATTEMPTS) schedule()
    }
    const onDomChange = () => {
      if (scheduled === null && !cancelled) measure()
    }
    measure()
    const ro = typeof ResizeObserver === 'function' ? new ResizeObserver(onDomChange) : undefined
    if (ro) ro.observe(wrap)
    const mo = typeof MutationObserver === 'function'
      ? new MutationObserver(onDomChange)
      : undefined
    if (mo) mo.observe(wrap, { childList: true, subtree: true, attributes: true })
    const t = window.setTimeout(measure, 0)
    return () => {
      cancelled = true
      window.clearTimeout(t)
      if (scheduled !== null) {
        if (typeof window.cancelAnimationFrame === 'function') window.cancelAnimationFrame(scheduled)
        window.clearTimeout(scheduled)
      }
      ro?.disconnect()
      mo?.disconnect()
    }
  }, [pairCount, plotWrapNode])

  // Blocked-region drag handle: pointer x -> bar-boundary fraction -> N.
  // Preview only while dragging; the single PUT fires on release.
  const fracFromClientX = useCallback((clientX: number) => {
    const rect = plotWrapNode?.getBoundingClientRect()
    if (!rect || rect.width <= 0) return 1
    if (plotGeom) return clientXToFrac(clientX, rect.left, plotGeom)
    const plotW = rect.width - SOFT_BLOCK_PLOT_MARGIN_LEFT - SOFT_BLOCK_PLOT_MARGIN_RIGHT
    if (plotW <= 0) return 1
    return (clientX - rect.left - SOFT_BLOCK_PLOT_MARGIN_LEFT) / plotW
  }, [plotGeom, plotWrapNode])

  const onHandlePointerDown = useCallback((e: React.PointerEvent<HTMLDivElement>) => {
    draggingRef.current = true
    setDragging(true)
    e.currentTarget.setPointerCapture?.(e.pointerId)
    e.preventDefault()
  }, [])

  const onHandlePointerMove = useCallback((e: React.PointerEvent<HTMLDivElement>) => {
    if (!draggingRef.current) return
    setDraftN(handleFracToN(fracFromClientX(e.clientX), pairCount))
  }, [fracFromClientX, pairCount])

  const endHandleDrag = useCallback(() => {
    if (!draggingRef.current) return
    draggingRef.current = false
    setDragging(false)
    const n = draftNRef.current
    if (n === null) return
    noteCommit()
    void persistSoftBlock(draftEnabled ?? serverEnabled, n)
  }, [noteCommit, persistSoftBlock, draftEnabled, serverEnabled])

  const onHandleKeyDown = useCallback((e: React.KeyboardEvent<HTMLDivElement>) => {
    const base = draftNRef.current ?? serverN
    if (e.key === 'ArrowLeft') {
      e.preventDefault()
      const n = Math.min(pairCount, base + 1)
      setDraftN(n)
      noteCommit()
      void persistSoftBlock(draftEnabled ?? serverEnabled, n)
    } else if (e.key === 'ArrowRight') {
      e.preventDefault()
      const n = Math.max(0, base - 1)
      setDraftN(n)
      noteCommit()
      void persistSoftBlock(draftEnabled ?? serverEnabled, n)
    }
  }, [pairCount, serverN, noteCommit, persistSoftBlock, draftEnabled, serverEnabled])

  return {
    softLoaded: softBlock !== undefined,
    serverN,
    softPairs,
    softWindowDays,
    effectiveEnabled,
    effectiveN,
    blockedIds,
    handleFrac,
    plotGeom,
    dragging,
    prefersReducedMotion,
    nText,
    setNFocused,
    handleNChange,
    commitN,
    commitEnabled,
    saveError,
    retrySave,
    onHandlePointerDown,
    onHandlePointerMove,
    endHandleDrag,
    onHandleKeyDown,
    handleRef,
    plotWrapRef,
  }
}

export type SoftBlockController = ReturnType<typeof useSoftBlock>
