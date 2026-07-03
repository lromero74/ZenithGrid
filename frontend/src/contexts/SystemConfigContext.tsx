import { createContext, useContext } from 'react'

export interface SystemConfigContextValue {
  singleUserMode: boolean
  systemConfigLoaded: boolean
}

export const SystemConfigContext = createContext<SystemConfigContextValue | undefined>(undefined)

export function useSystemConfig() {
  const context = useContext(SystemConfigContext)
  if (!context) {
    throw new Error('useSystemConfig must be used within a SystemConfigProvider')
  }
  return context
}
