import { useState, useEffect, useMemo, ReactNode } from 'react'
import { SystemConfigContext } from './SystemConfigContext'

export function SystemConfigProvider({ children }: { children: ReactNode }) {
  const [singleUserMode, setSingleUserMode] = useState(false)
  const [systemConfigLoaded, setSystemConfigLoaded] = useState(false)

  useEffect(() => {
    let cancelled = false
    fetch('/api/health')
      .then(res => {
        if (!res.ok) throw new Error(`${res.status}`)
        return res.json()
      })
      .then(data => {
        if (!cancelled) {
          setSingleUserMode(Boolean(data.single_user_mode))
          setSystemConfigLoaded(true)
        }
      })
      .catch(() => {
        if (!cancelled) setSystemConfigLoaded(true)
      })
    return () => { cancelled = true }
  }, [])

  const value = useMemo(
    () => ({ singleUserMode, systemConfigLoaded }),
    [singleUserMode, systemConfigLoaded]
  )

  return (
    <SystemConfigContext.Provider value={value}>
      {children}
    </SystemConfigContext.Provider>
  )
}
