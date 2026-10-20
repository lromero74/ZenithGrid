import { useEffect, useState } from 'react'

// Deferred chart mount gate for Recharts ResponsiveContainer sizing.
//
// The by_day/by_pair charts mount two animation frames after first render
// so ResponsiveContainer measures a valid container size. The timeout
// fallback guarantees the mount even when frames stall around mount (seen
// on mobile landscape: tab active, chart region permanently empty, no
// recovery). Without it the one-shot rAF gate strands the region empty
// forever. The normal path still mounts in two frames (~33ms); the
// fallback only fires when no frame arrives, so it never delays the
// portrait/desktop mount.
const CHART_MOUNT_FALLBACK_MS = 500

export function useChartMountGate(): boolean {
  const [chartMounted, setChartMounted] = useState(false)
  useEffect(() => {
    let cancelled = false
    requestAnimationFrame(() => {
      requestAnimationFrame(() => { if (!cancelled) setChartMounted(true) })
    })
    const fallback = window.setTimeout(() => { if (!cancelled) setChartMounted(true) }, CHART_MOUNT_FALLBACK_MS)
    return () => { cancelled = true; window.clearTimeout(fallback) }
  }, [])
  return chartMounted
}
