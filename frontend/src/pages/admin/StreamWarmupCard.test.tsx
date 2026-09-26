import { describe, test, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import React from 'react'

import { StreamWarmupCard } from './StreamWarmupCard'
import type { StreamWarmup } from '../../services/api'

vi.mock('../../services/api', () => ({
  adminApi: { getStreamWarmup: vi.fn() },
}))

import { adminApi } from '../../services/api'

const mockedGet = vi.mocked(adminApi.getStreamWarmup)

function renderCard() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(React.createElement(QueryClientProvider, { client }, React.createElement(StreamWarmupCard)))
}

const warming: StreamWarmup = {
  series_total: 3224,
  series_ready: 1200,
  series_warming: 1990,
  series_gap: 34,
  candles_needed: 400000,
  candles_have: 170000,
  progress_pct: 42.5,
  complete: false,
  started_at: '2026-09-26T16:10:41+00:00',
  completed_at: null,
  rate_candles_per_minute: 12500,
  eta_seconds: 1104,
  estimated_complete_at: '2026-09-26T17:00:00+00:00',
}

describe('StreamWarmupCard', () => {

  test('shows progress, ready series and the completion estimate while warming', async () => {
    mockedGet.mockResolvedValue(warming)
    renderCard()

    expect(await screen.findByText('42.5%')).toBeInTheDocument()
    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '42.5')
    expect(screen.getByText(/1,200 of 3,224 series ready/)).toBeInTheDocument()
    expect(screen.getByText(/34 awaiting repair/)).toBeInTheDocument()
    expect(screen.getByText(/about 18 min/)).toBeInTheDocument()
  })

  test('says it is still estimating before a rate is known', async () => {
    mockedGet.mockResolvedValue({ ...warming, rate_candles_per_minute: null, eta_seconds: null,
      estimated_complete_at: null })
    renderCard()

    expect(await screen.findByText(/Estimating completion time/)).toBeInTheDocument()
  })

  test('flags a warmup that has stopped progressing', async () => {
    mockedGet.mockResolvedValue({ ...warming, rate_candles_per_minute: 0, eta_seconds: null,
      estimated_complete_at: null })
    renderCard()

    expect(await screen.findByText(/No progress in the last few minutes/)).toBeInTheDocument()
  })

  test('treats a falling trend as no progress', async () => {
    mockedGet.mockResolvedValue({ ...warming, rate_candles_per_minute: -40, eta_seconds: null,
      estimated_complete_at: null })
    renderCard()

    expect(await screen.findByText(/No progress in the last few minutes/)).toBeInTheDocument()
  })

  test('shows a warm state once every series is ready', async () => {
    mockedGet.mockResolvedValue({ ...warming, complete: true, progress_pct: 100, series_ready: 3224,
      series_warming: 0, series_gap: 0, eta_seconds: null, completed_at: '2026-09-26T17:02:00+00:00' })
    renderCard()

    expect(await screen.findByText('Warm')).toBeInTheDocument()
    expect(screen.getByText(/All 3,224 series ready/)).toBeInTheDocument()
    expect(screen.queryByRole('progressbar')).not.toBeInTheDocument()
  })

  test('explains when progress is unavailable', async () => {
    mockedGet.mockRejectedValue(new Error('503'))
    renderCard()

    expect(await screen.findByText(/Warmup progress unavailable/)).toBeInTheDocument()
  })
})
