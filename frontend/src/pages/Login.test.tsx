import { render, screen } from '@testing-library/react'
import { describe, expect, test, vi } from 'vitest'

vi.mock('../contexts/AuthContext', () => ({
  useAuth: () => ({
    login: vi.fn(),
    signup: vi.fn(),
    mfaPending: false,
    mfaMethods: [],
    verifyMFA: vi.fn(),
    verifyMFAEmailCode: vi.fn(),
    resendMFAEmail: vi.fn(),
    cancelMFA: vi.fn(),
  }),
}))

vi.mock('../contexts/BrandContext', () => ({
  useBrand: () => ({
    brand: {
      images: { loginBackground: 'hero.jpg' },
      loginTitle: 'Zenith Grid',
      loginTagline: 'Trading platform',
      companyLine: '',
      company: 'Zenith Grid',
      shortName: 'Zenith Grid',
    },
    brandImageUrl: (filename: string) => `/api/brand/images/${encodeURIComponent(filename)}`,
  }),
}))

vi.mock('../components/auth/PasswordStrengthMeter', () => ({
  PasswordStrengthMeter: () => null,
  CapsLockWarning: () => null,
}))

vi.mock('../components/auth/ForgotPassword', () => ({ ForgotPassword: () => null }))
vi.mock('../hooks/useCapsLock', () => ({ useCapsLock: () => false }))

import Login from './Login'

describe('Login brand background', () => {
  test('renders the configured photo at a clearly visible opacity', () => {
    render(<Login />)

    const background = screen.getByTestId('login-brand-background')
    expect(background).toHaveStyle({ backgroundImage: 'url("/api/brand/images/hero.jpg")' })
    expect(background).toHaveClass('opacity-40')
  })
})
