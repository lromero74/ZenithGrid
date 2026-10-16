import { useState, useEffect, useRef, useCallback, useMemo } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  SOFT_BLOCK_PLOT_MARGIN_LEFT,
  SOFT_BLOCK_PLOT_MARGIN_RIGHT,
  clientXToFrac,
  fetchSoftBlockState,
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
export function useSoftBlock(accountId: number | undefined, pairCount: number) {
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
  const plotWrapRef = useRef<HTMLDivElement | null>(null)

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
  const handleFrac = nToHandleFrac(effectiveN, pairCount)

  const prefersReducedMotion =
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches

  useEffect(() => { draftNRef.current = draftN }, [draftN])
  // Keep the numeric input in sync with N unless the user is editing it
  useEffect(() => {
    if (!nFocused) setNText(String(effectiveN))
  }, [effectiveN, nFocused])

  const persistSoftBlock = useCallback(async (enabled: boolean, n: number) => {
    if (accountId == null) return
    try {
      const saved = await saveSoftBlockConfig(accountId, enabled, n)
      queryClient.setQueryData(['soft-block', accountId], (prev: unknown) => ({
        ...((prev ?? {}) as object),
        account_id: accountId,
        enabled: saved.enabled,
        n: saved.n,
        window_days: (softBlock?.window_days ?? 30),
        pairs: softPairs,
      }))
    } catch {
      // Revert to the server snapshot on failure
    } finally {
      setDraftEnabled(null)
      setDraftN(null)
    }
  }, [accountId, queryClient, softBlock?.window_days, softPairs])

  const commitEnabled = useCallback((enabled: boolean) => {
    setDraftEnabled(enabled)
    void persistSoftBlock(enabled, draftNRef.current ?? serverN)
  }, [persistSoftBlock, serverN])

  const commitN = useCallback((raw: string) => {
    const parsed = Number.parseInt(raw, 10)
    if (!Number.isFinite(parsed) || parsed < 0) {
      setDraftN(null)
      setNText(String(draftNRef.current ?? serverN))
      return
    }
    setDraftN(parsed)
    draftNRef.current = parsed
    void persistSoftBlock(draftEnabled ?? serverEnabled, parsed)
  }, [persistSoftBlock, draftEnabled, serverEnabled, serverN])

  const handleNChange = useCallback((value: string) => {
    setNText(value)
    const parsed = Number.parseInt(value, 10)
    if (Number.isFinite(parsed) && parsed >= 0) setDraftN(parsed)
  }, [])

  // Measured plot geometry: recharts adds YAxis widths on top of the
  // BarChart margins, so the rendered grid is measured (ResizeObserver +
  // a post-mount pass for ResponsiveContainer's async sizing). Null until
  // measurable — handle/drag fall back to the margin constants meanwhile.
  const [plotGeom, setPlotGeom] = useState<SoftBlockPlotGeom | null>(null)
  useEffect(() => {
    const wrap = plotWrapRef.current
    if (!wrap) return
    const measure = () => {
      const g = measurePlotGeom(wrap)
      setPlotGeom((prev) => {
        if (!g) return prev
        if (prev && prev.left === g.left && prev.width === g.width) return prev
        return g
      })
    }
    measure()
    const ro = typeof ResizeObserver === 'function' ? new ResizeObserver(measure) : undefined
    if (ro) ro.observe(wrap)
    const t = window.setTimeout(measure, 0)
    return () => { window.clearTimeout(t); ro?.disconnect() }
  }, [pairCount])

  // Blocked-region drag handle: pointer x -> bar-boundary fraction -> N.
  // Preview only while dragging; the single PUT fires on release.
  const fracFromClientX = useCallback((clientX: number) => {
    const rect = plotWrapRef.current?.getBoundingClientRect()
    if (!rect || rect.width <= 0) return 1
    if (plotGeom) return clientXToFrac(clientX, rect.left, plotGeom)
    const plotW = rect.width - SOFT_BLOCK_PLOT_MARGIN_LEFT - SOFT_BLOCK_PLOT_MARGIN_RIGHT
    if (plotW <= 0) return 1
    return (clientX - rect.left - SOFT_BLOCK_PLOT_MARGIN_LEFT) / plotW
  }, [plotGeom])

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
    if (n !== null) void persistSoftBlock(draftEnabled ?? serverEnabled, n)
  }, [persistSoftBlock, draftEnabled, serverEnabled])

  const onHandleKeyDown = useCallback((e: React.KeyboardEvent<HTMLDivElement>) => {
    const base = draftNRef.current ?? serverN
    if (e.key === 'ArrowLeft') {
      e.preventDefault()
      const n = Math.min(pairCount, base + 1)
      setDraftN(n)
      void persistSoftBlock(draftEnabled ?? serverEnabled, n)
    } else if (e.key === 'ArrowRight') {
      e.preventDefault()
      const n = Math.max(0, base - 1)
      setDraftN(n)
      void persistSoftBlock(draftEnabled ?? serverEnabled, n)
    }
  }, [pairCount, serverN, persistSoftBlock, draftEnabled, serverEnabled])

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
    onHandlePointerDown,
    onHandlePointerMove,
    endHandleDrag,
    onHandleKeyDown,
    handleRef,
    plotWrapRef,
  }
}

export type SoftBlockController = ReturnType<typeof useSoftBlock>
