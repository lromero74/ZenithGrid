import { describe, test, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { AIProvidersManager } from './AIProvidersManager'
import { aiCredentialsApi } from '../../services/api'

vi.mock('../../services/api', () => ({
  aiCredentialsApi: { getStatus: vi.fn(), save: vi.fn(), delete: vi.fn() },
}))
vi.mock('../../contexts/AuthContext', () => ({
  useAuth: () => ({ user: { is_superuser: false } }),
}))
vi.mock('../../hooks/usePermission', () => ({
  usePermission: () => false,
}))
vi.mock('../../contexts/ConfirmContext', () => ({
  useConfirm: () => vi.fn(),
}))

const providers = (overrides = {}) => [
  {
    provider: 'groq',
    name: 'Groq (gpt-oss 120B)',
    billing_url: null,
    has_user_key: false,
    has_system_key: true,
    is_active: false,
    free_tier: '14,400 RPD',
    drift_status: 'degraded',
    drift_reason: 'model not in provider list: openai/gpt-oss-120b',
    drift_model_live: false,
    drift_error_class: 'not_found',
    drift_since: '2026-12-09T00:00:00+00:00',
    drift_checked_at: '2026-12-10T00:00:00+00:00',
    ...overrides,
  },
]

describe('AIProvidersManager drift dots', () => {
  beforeEach(() => {
    vi.mocked(aiCredentialsApi.getStatus).mockReset()
  })

  test('degraded provider shows a red dot with the reason as tooltip', async () => {
    vi.mocked(aiCredentialsApi.getStatus).mockResolvedValue(providers())
    const { container } = render(<AIProvidersManager />)
    await screen.findByText('Groq (gpt-oss 120B)')
    const dot = container.querySelector('span[title*="openai/gpt-oss-120b"]')
    expect(dot).not.toBeNull()
    expect(dot?.className).toContain('bg-red-400')
  })

  test('no dot renders before the first drift check runs', async () => {
    vi.mocked(aiCredentialsApi.getStatus).mockResolvedValue(
      providers({ drift_status: null, drift_reason: null }),
    )
    const { container } = render(<AIProvidersManager />)
    await screen.findByText('Groq (gpt-oss 120B)')
    expect(container.querySelector('span.bg-red-400')).toBeNull()
    expect(container.querySelector('span.bg-green-400')).toBeNull()
  })

  test('healthy provider shows a green dot', async () => {
    vi.mocked(aiCredentialsApi.getStatus).mockResolvedValue(
      providers({
        drift_status: 'ok',
        drift_reason: 'Models live (openai/gpt-oss-120b), no recent errors',
      }),
    )
    const { container } = render(<AIProvidersManager />)
    await screen.findByText('Groq (gpt-oss 120B)')
    const dot = container.querySelector('span.bg-green-400')
    expect(dot).not.toBeNull()
    expect(dot?.getAttribute('title')).toContain('no recent errors')
  })
})
