import { useQuery } from '@tanstack/react-query'
import { positionsApi, type ExitProgress } from '../../../services/api'

interface UseExitProgressProps {
  selectedAccountId?: number | null
}

export const EXIT_PROGRESS_REFETCH_INTERVAL_MS = 30000

export const useExitProgress = ({ selectedAccountId }: UseExitProgressProps) => {
  const { data: exitProgressByPosition } = useQuery({
    queryKey: ['positions-exit-progress', selectedAccountId],
    queryFn: () => positionsApi.getExitProgress(selectedAccountId!),
    enabled: selectedAccountId != null,
    refetchInterval: EXIT_PROGRESS_REFETCH_INTERVAL_MS,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: false,
    staleTime: 15000,
  })

  return {
    exitProgressByPosition: (exitProgressByPosition ?? {}) as Record<number, ExitProgress>,
  }
}
