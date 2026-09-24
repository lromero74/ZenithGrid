import { beforeEach, describe, test, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MiniPlayer } from './MiniPlayer'

const video = {
  id: 10,
  title: 'Macro weekly',
  url: 'https://youtube.com/watch?v=abc',
  video_id: 'abc',
  source: 'yt1',
  source_name: 'Channel',
  channel_name: 'Channel',
  published: '2026-08-01T00:00:00Z',
  thumbnail: null,
  description: null,
  category: 'Finance',
}

vi.mock('../../contexts/VideoPlayerContext', () => ({
  useVideoPlayer: () => ({
    playlist: [video],
    currentIndex: 0,
    isPlaying: true,
    showMiniPlayer: true,
    isExpanded: false,
    setExpanded: vi.fn(),
    currentVideo: video,
    nextVideo: vi.fn(),
    previousVideo: vi.fn(),
    closeMiniPlayer: vi.fn(),
    playVideo: vi.fn(),
  }),
}))

const consent = {
  canUseFunctional: true,
  allowFunctionalOnce: vi.fn(),
  saveChoices: vi.fn(),
  setPreferencesOpen: vi.fn(),
}

vi.mock('../privacy/CookieConsentContext', () => ({
  useCookieConsent: () => consent,
}))

beforeEach(() => {
  consent.canUseFunctional = true
  vi.clearAllMocks()
})

describe('MiniPlayer cookie consent', () => {
  test('loads nothing from YouTube until functional cookies are allowed', () => {
    consent.canUseFunctional = false
    const { container } = render(<MiniPlayer />)
    expect(container.querySelector('iframe')).toBeNull()
    expect(container.innerHTML).not.toMatch(/youtube\.com/)
    expect(screen.getByText(/YouTube sets its own cookies/i)).toBeInTheDocument()
  })

  test('play once unblocks the player for this tab only', async () => {
    consent.canUseFunctional = false
    const user = userEvent.setup()
    render(<MiniPlayer />)
    await user.click(screen.getByRole('button', { name: /play once/i }))
    expect(consent.allowFunctionalOnce).toHaveBeenCalledTimes(1)
    await user.click(screen.getByRole('button', { name: /always allow/i }))
    expect(consent.saveChoices).toHaveBeenCalledWith({ functional: true })
  })

  test('embeds the YouTube player once consent is given', () => {
    const { container } = render(<MiniPlayer />)
    const src = container.querySelector('iframe')?.getAttribute('src')
    expect(src).toMatch(/^https:\/\/www\.youtube\.com\/embed\/abc/)
  })
})

describe('MiniPlayer playlist menu', () => {
  test('keeps the playlist inside a phone viewport', async () => {
    const user = userEvent.setup()
    render(<MiniPlayer />)
    await user.click(screen.getByTitle('Playlist'))
    const panel = screen.getByText(/playlist \(1 videos\)/i).parentElement?.parentElement
    expect(panel?.className).toContain('min(20rem')
  })
})
