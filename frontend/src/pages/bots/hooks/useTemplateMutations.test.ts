/**
 * Tests for useTemplateMutations hook.
 *
 * Verifies the "Save as template" mutation: success invalidates the shared
 * ['templates'] query and toasts, failure surfaces the backend's error detail.
 */

import { describe, test, expect, beforeEach, vi } from 'vitest'
import { renderHook, act, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import React from 'react'
import { useTemplateMutations } from './useTemplateMutations'
import type { BotTemplate } from '../../../services/api'

const mockAddToast = vi.fn()
vi.mock('../../../contexts/NotificationContext', () => ({
  useNotifications: () => ({ addToast: mockAddToast }),
}))

vi.mock('../../../services/api', () => ({
  templatesApi: {
    create: vi.fn(),
  },
}))

import { templatesApi } from '../../../services/api'

function createWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: false } },
  })
  const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries')
  const Wrapper = ({ children }: { children: React.ReactNode }) =>
    React.createElement(QueryClientProvider, { client: queryClient }, children)
  return { Wrapper, invalidateSpy }
}

const template: BotTemplate = {
  name: 'My Live Bot',
  strategy_type: 'indicator_based',
  strategy_config: {},
  product_ids: ['BTC-USD'],
  split_budget_across_pairs: false,
}

describe('useTemplateMutations', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    mockAddToast.mockClear()
  })

  test('saveAsTemplate success invalidates templates and toasts', async () => {
    vi.mocked(templatesApi.create).mockResolvedValue({ ...template, id: 1 })
    const { Wrapper, invalidateSpy } = createWrapper()
    const { result } = renderHook(() => useTemplateMutations(), { wrapper: Wrapper })

    act(() => {
      result.current.saveAsTemplate.mutate(template)
    })

    await waitFor(() => expect(result.current.saveAsTemplate.isSuccess).toBe(true))

    expect(templatesApi.create).toHaveBeenCalledWith(template)
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['templates'] })
    expect(mockAddToast).toHaveBeenCalledWith(expect.objectContaining({
      type: 'info',
      title: 'Template Saved',
    }))
  })

  test('saveAsTemplate failure toasts the backend error detail', async () => {
    vi.mocked(templatesApi.create).mockRejectedValue({
      response: { data: { detail: "Template with name 'My Live Bot' already exists" } },
    })
    const { Wrapper } = createWrapper()
    const { result } = renderHook(() => useTemplateMutations(), { wrapper: Wrapper })

    act(() => {
      result.current.saveAsTemplate.mutate(template)
    })

    await waitFor(() => expect(result.current.saveAsTemplate.isError).toBe(true))

    expect(mockAddToast).toHaveBeenCalledWith(expect.objectContaining({
      type: 'error',
      title: 'Save Template Failed',
      message: "Template with name 'My Live Bot' already exists",
    }))
  })
})
