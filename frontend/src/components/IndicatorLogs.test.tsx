import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import { describe, expect, test, vi } from 'vitest'
import IndicatorLogs from './IndicatorLogs'
import { botsApi, type BotScanTelemetry } from '../services/api'

vi.mock('../services/api', () => ({
  botsApi: {
    getIndicatorLogs: vi.fn(),
    getScanTelemetry: vi.fn(),
  },
}))

function renderWithQueryClient() {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
    },
  })

  return render(
    <QueryClientProvider client={queryClient}>
      <IndicatorLogs botId={47} isOpen onClose={() => {}} />
    </QueryClientProvider>,
  )
}

function streamScanTelemetry(): BotScanTelemetry {
  return {
    bot_id: 47,
    configured_pairs: 10,
    eligible_pairs: 10,
    selected_pairs: 10,
    completed_pairs: 10,
    timed_out_pairs: 0,
    error_pairs: 0,
    not_completed_pairs: 0,
    deferred_pairs: 0,
    started_at: '2026-07-13T02:00:00',
    finished_at: '2026-07-13T02:02:00',
    entry_engine: 'rest',
    position_engine: 'rest',
    observation_engine: 'stream_shadow',
    stream: {
      latest: {
        candle_close: '2026-07-13T02:01:00Z',
        eligible_pairs: 10,
        captured_pairs: 10,
        evaluated_pairs: 8,
        suppressed_pairs: 1,
        failed_pairs: 0,
        pending_pairs: 1,
        coverage_pct: 90,
        evaluation_latency_ms_p95: 420,
        evaluation_latency_ms_max: 800,
        degraded_reasons: { category_excluded: 1, warming: 1 },
      },
      rolling: {
        passes: 12,
        eligible_pair_events: 120,
        completed_pair_events: 116,
        evaluated_pair_events: 100,
        suppressed_pair_events: 16,
        failed_pair_events: 0,
        coverage_pct: 96.67,
        evaluation_latency_ms_p95: 510,
        evaluation_latency_ms_max: 900,
        degraded_reasons: { category_excluded: 12, warming: 4 },
      },
    },
  }
}

describe('IndicatorLogs', () => {
  test('shows latest pass coverage separately from retained logs', async () => {
    vi.mocked(botsApi.getIndicatorLogs).mockResolvedValue([{
      id: 9,
      bot_id: 47,
      timestamp: '2026-07-13T02:01:00',
      product_id: 'BTC-USD',
      phase: 'base_order',
      evaluation_engine: null,
      candle_start: null,
      candle_close: null,
      evaluation_latency_ms: null,
      conditions_met: true,
      current_price: 100000,
      indicators_snapshot: null,
      conditions_detail: [],
    }])
    vi.mocked(botsApi.getScanTelemetry).mockResolvedValue({
      bot_id: 47,
      configured_pairs: 393,
      eligible_pairs: 280,
      selected_pairs: 36,
      completed_pairs: 31,
      timed_out_pairs: 5,
      error_pairs: 0,
      not_completed_pairs: 0,
      deferred_pairs: 244,
      started_at: '2026-07-13T02:00:00',
      finished_at: '2026-07-13T02:02:00',
      entry_engine: 'rest',
      position_engine: 'rest',
      observation_engine: null,
    })

    renderWithQueryClient()

    await waitFor(() => expect(screen.getByText('Latest monitor pass')).toBeInTheDocument())
    expect(screen.getByText('280')).toBeInTheDocument()
    expect(screen.getByText('36')).toBeInTheDocument()
    expect(screen.getByText('31')).toBeInTheDocument()
    expect(screen.getByText('244')).toBeInTheDocument()
    expect(screen.getByText('Saved details').parentElement).toHaveTextContent('1Saved details')
    expect(screen.getByText(/Routine no-signal evaluations are not stored/)).toBeInTheDocument()
  })

  test('labels REST counters separately when stream owns base entries', async () => {
    vi.mocked(botsApi.getIndicatorLogs).mockResolvedValue([])
    vi.mocked(botsApi.getScanTelemetry).mockResolvedValue({
      bot_id: 47,
      configured_pairs: 393,
      eligible_pairs: 280,
      selected_pairs: 36,
      completed_pairs: 31,
      timed_out_pairs: 5,
      error_pairs: 0,
      not_completed_pairs: 0,
      deferred_pairs: 244,
      started_at: '2026-07-13T02:00:00',
      finished_at: '2026-07-13T02:02:00',
      entry_engine: 'stream',
      position_engine: 'rest',
      observation_engine: null,
    })

    renderWithQueryClient()

    await waitFor(() => expect(screen.getByText('Latest REST monitor pass')).toBeInTheDocument())
    expect(screen.getByText('Configured base-entry owner: Streaming')).toBeInTheDocument()
    expect(screen.getByText('DCA and exits: REST')).toBeInTheDocument()
  })

  test('shows shadow comparison separately while REST keeps entry ownership', async () => {
    vi.mocked(botsApi.getIndicatorLogs).mockResolvedValue([])
    vi.mocked(botsApi.getScanTelemetry).mockResolvedValue(streamScanTelemetry())

    renderWithQueryClient()

    await waitFor(() => expect(screen.getByText('Configured base-entry owner: REST')).toBeInTheDocument())
    expect(screen.getByText('Observation: Shadow comparison')).toBeInTheDocument()
    expect(screen.getByText('Streaming candle coverage')).toBeInTheDocument()
    expect(screen.getByText('9 / 10 completed')).toBeInTheDocument()
    expect(screen.getByText('96.67% rolling')).toBeInTheDocument()
    expect(screen.getByText('Category excluded: 1')).toBeInTheDocument()
    expect(screen.getByText('Warming: 1')).toBeInTheDocument()
    expect(screen.getByText('p95 420 ms')).toBeInTheDocument()
    expect(screen.getByText('rolling p95 510 ms')).toBeInTheDocument()
  })

  test('reserves the remaining viewport height for condition history', async () => {
    vi.mocked(botsApi.getIndicatorLogs).mockResolvedValue([])
    vi.mocked(botsApi.getScanTelemetry).mockResolvedValue(streamScanTelemetry())

    renderWithQueryClient()

    await waitFor(() => expect(screen.getByText('Indicator Evaluation Log')).toBeInTheDocument())

    expect(screen.getByRole('dialog', { name: 'Indicator Evaluation Log' })).toHaveClass(
      'h-[calc(100dvh-1rem)]',
      'sm:h-[94dvh]',
    )
    await waitFor(() => expect(screen.getByText('Streaming candle coverage')).toBeInTheDocument())
    expect(screen.getByText('Latest monitor pass')).toBeInTheDocument()
    expect(screen.getByTestId('indicator-summary-scroll')).toHaveClass(
      'min-h-0',
      'shrink',
      'max-h-[32dvh]',
      'overflow-y-auto',
      '[@media(min-height:700px)]:shrink-0',
      '[@media(min-height:700px)]:max-h-none',
    )
    expect(screen.getByTestId('indicator-log-scroll')).toHaveClass(
      'min-h-24',
      'sm:min-h-0',
      'flex-1',
      'overflow-y-auto',
    )
  })

  test('does not show a candle timeframe for live spread conditions', async () => {
    vi.mocked(botsApi.getScanTelemetry).mockResolvedValue(null)
    vi.mocked(botsApi.getIndicatorLogs).mockResolvedValue([
      {
        id: 1,
        bot_id: 47,
        timestamp: '2026-07-09T20:00:00Z',
        product_id: 'BTC-USD',
        phase: 'base_order',
        evaluation_engine: 'stream',
        candle_start: '2026-07-09T19:59:00Z',
        candle_close: '2026-07-09T20:00:00Z',
        evaluation_latency_ms: 41000,
        conditions_met: false,
        current_price: 100000,
        indicators_snapshot: null,
        conditions_detail: [
          {
            type: 'spread_pct',
            timeframe: 'FIFTEEN_MINUTE',
            operator: 'less_than',
            threshold: 0.5,
            actual_value: 0.12,
            result: true,
          },
          {
            type: 'rsi',
            timeframe: 'FIFTEEN_MINUTE',
            operator: 'greater_than',
            threshold: 50,
            actual_value: 57,
            result: true,
          },
        ],
      },
    ])

    renderWithQueryClient()

    await waitFor(() => expect(screen.getByText('Spread %')).toBeInTheDocument())

    expect(screen.getByText('Stream')).toBeInTheDocument()
    expect(screen.getByText(/Candle close/)).toBeInTheDocument()
    expect(screen.getByText('Latency 41.0 s')).toBeInTheDocument()
    expect(screen.queryByText('(FIFTEEN MINUTE)')).toBeInTheDocument()
    const spreadLabel = screen.getByText('Spread %')
    expect(spreadLabel.parentElement).not.toHaveTextContent('FIFTEEN MINUTE')
  })
})

test('explains missing streaming history without claiming conditions were evaluated', async () => {
  const telemetry = streamScanTelemetry()
  telemetry.entry_engine = 'stream'
  telemetry.observation_engine = null
  telemetry.stream!.latest = {
    ...telemetry.stream!.latest,
    captured_pairs: 0, evaluated_pairs: 0, suppressed_pairs: 0, failed_pairs: 0,
    pending_pairs: 10, coverage_pct: 0,
    evaluation_latency_ms_p95: null, evaluation_latency_ms_max: null,
    degraded_reasons: { gap_repair: 10 },
  }
  telemetry.stream!.rolling.coverage_pct = 0
  vi.mocked(botsApi.getIndicatorLogs).mockResolvedValue([])
  vi.mocked(botsApi.getScanTelemetry).mockResolvedValue(telemetry)
  renderWithQueryClient()
  await waitFor(() => expect(screen.getByText(
    'Waiting for complete, current candle history before evaluating entry conditions.',
  )).toBeInTheDocument())
  expect(screen.getByText('0 / 10 completed')).toBeInTheDocument()
  expect(screen.getByText('Gap repair: 10')).toBeInTheDocument()
})
