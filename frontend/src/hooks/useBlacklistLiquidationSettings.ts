/**
 * React Query hooks for the per-account blacklist-liquidation setting.
 *
 * Backend routes (this branch):
 *   GET /api/accounts/{account_id}/blacklist-liquidation-settings
 *     -> { auto_liquidate_blacklisted: bool }
 *   PUT /api/accounts/{account_id}/blacklist-liquidation-settings
 *     with the same body (owner-only write).
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  blacklistLiquidationApi,
  type BlacklistLiquidationSettings,
} from '../services/api'

export const blacklistLiquidationKeys = {
  all: ['blacklist-liquidation-settings'] as const,
  byAccount: (accountId: number) =>
    ['blacklist-liquidation-settings', accountId] as const,
}

export function useBlacklistLiquidationSettings(
  accountId: number | null | undefined,
) {
  return useQuery<BlacklistLiquidationSettings>({
    queryKey:
      accountId != null
        ? blacklistLiquidationKeys.byAccount(accountId)
        : blacklistLiquidationKeys.all,
    queryFn: () => blacklistLiquidationApi.getSettings(accountId!),
    enabled: accountId != null,
    staleTime: 60_000,
  })
}

export function useUpdateBlacklistLiquidationSettings(accountId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (settings: { auto_liquidate_blacklisted: boolean }) =>
      blacklistLiquidationApi.updateSettings(accountId, settings),
    onSuccess: (data) => {
      queryClient.setQueryData(
        blacklistLiquidationKeys.byAccount(accountId),
        data,
      )
    },
    onSettled: () => {
      queryClient.invalidateQueries({
        queryKey: blacklistLiquidationKeys.byAccount(accountId),
      })
    },
  })
}
