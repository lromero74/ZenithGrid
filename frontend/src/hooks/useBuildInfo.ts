import { useEffect, useState } from 'react'

// Running frontend build stamp: written to public/build-info.json at build
// time (scripts/write-build-info.js) and fetched at runtime so the UI can
// show exactly which frontend JS is loaded. Same source and validation as
// AboutModal's reader. Always best-effort: callers render a fallback.
export interface BuildInfo {
  tag: string
  sha: string
  date: string
  dirty: boolean
}

export function useBuildInfo() {
  const [buildInfo, setBuildInfo] = useState<BuildInfo | null>(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    let cancelled = false
    setBuildInfo(null)
    setFailed(false)
    fetch('/build-info.json', { cache: 'no-store' })
      .then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`)
        return res.json() as Promise<BuildInfo>
      })
      .then((data) => {
        if (cancelled) return
        if (
          data &&
          typeof data.tag === 'string' &&
          typeof data.sha === 'string' &&
          typeof data.date === 'string'
        ) {
          setBuildInfo(data)
        } else {
          setFailed(true)
        }
      })
      .catch(() => {
        if (!cancelled) setFailed(true)
      })
    return () => {
      cancelled = true
    }
  }, [])

  return { buildInfo, failed }
}
