import { useQuery } from '@tanstack/react-query'
import { systemApi } from '../services/api'

/**
 * Shared Coinbase maintenance-window state. One react-query entry serves
 * every consumer (header notice, position cards); a failed or pending read
 * reports inactive, so a status outage never disables trading UI.
 */
export const useMaintenanceWindow = () => {
  const { data } = useQuery({
    queryKey: ['maintenance-window'],
    queryFn: systemApi.getMaintenanceWindow,
    refetchInterval: 60000,
  })
  return {
    active: data?.active ?? false,
    startedAt: data?.started_at ?? null,
  }
}
