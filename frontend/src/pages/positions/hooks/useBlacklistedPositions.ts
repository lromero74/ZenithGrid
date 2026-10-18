import { useMemo } from 'react'
import { useQuery } from '@tanstack/react-query'
import { positionsApi } from '../../../services/api'

interface UseBlacklistedPositionsProps {
  selectedAccountId?: number | null
}

export const BLACKLISTED_POSITIONS_REFETCH_INTERVAL_MS = 60000

export const useBlacklistedPositions = ({ selectedAccountId }: UseBlacklistedPositionsProps) => {
  const { data } = useQuery({
    queryKey: ['positions-blacklisted', selectedAccountId],
    queryFn: () => positionsApi.getBlacklistedByAccount(selectedAccountId!),
    enabled: selectedAccountId != null,
    refetchInterval: BLACKLISTED_POSITIONS_REFETCH_INTERVAL_MS,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: false,
    staleTime: 30000,
  })

  const blacklistedPositionIds = useMemo(
    () => new Set(data?.position_ids ?? []),
    [data],
  )

  return {
    blacklistedPositionIds,
  }
}
