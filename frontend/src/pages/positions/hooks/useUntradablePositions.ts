import { useMemo } from 'react'
import { useQuery } from '@tanstack/react-query'
import { positionsApi, type UntradablePosition } from '../../../services/api'
import { ACTIVE_POSITIONS_REFETCH_INTERVAL_MS, IDLE_POSITIONS_REFETCH_INTERVAL_MS } from './usePositionsData'

interface UseUntradablePositionsProps {
  hasOpenPositions: boolean
}

export const useUntradablePositions = ({ hasOpenPositions }: UseUntradablePositionsProps) => {
  const { data } = useQuery({
    queryKey: ['positions-untradable'],
    queryFn: positionsApi.getUntradablePositions,
    refetchInterval: hasOpenPositions
      ? ACTIVE_POSITIONS_REFETCH_INTERVAL_MS
      : IDLE_POSITIONS_REFETCH_INTERVAL_MS,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: false,
    staleTime: 0,
  })

  const untradablePositionsById = useMemo(
    () => new Map<number, UntradablePosition>((data ?? []).map((item) => [item.position_id, item])),
    [data],
  )

  return { untradablePositionsById }
}
