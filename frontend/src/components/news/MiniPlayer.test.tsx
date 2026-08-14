import { describe, test, expect, vi } from 'vitest'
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

describe('MiniPlayer playlist menu', () => {
  test('keeps the playlist inside a phone viewport', async () => {
    const user = userEvent.setup()
    render(<MiniPlayer />)
    await user.click(screen.getByTitle('Playlist'))
    const panel = screen.getByText(/playlist \(1 videos\)/i).parentElement?.parentElement
    expect(panel?.className).toContain('min(20rem')
  })
})
