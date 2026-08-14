import { beforeEach, describe, test, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { VideoSection } from './VideoSection'
import type { VideoItem, VideoResponse } from '../../../types/newsTypes'

const playerState = vi.hoisted(() => ({
  isPlaying: false,
  currentVideo: null as { video_id: string } | null,
}))

vi.mock('../../../contexts/VideoPlayerContext', () => ({
  useVideoPlayer: () => ({
    startPlaylist: vi.fn(),
    isPlaying: playerState.isPlaying,
    currentIndex: 0,
    playlist: [],
    currentVideo: playerState.currentVideo,
  }),
}))

const video: VideoItem = {
  id: 10,
  title: 'Macro weekly',
  url: 'https://youtube.com/watch?v=abc',
  video_id: 'abc',
  source: 'yt1',
  source_name: 'Channel',
  channel_name: 'Channel',
  published: '2026-08-01T00:00:00Z',
  thumbnail: 'https://example.com/v.jpg',
  description: 'Weekly recap',
  category: 'Finance',
  is_seen: false,
}

const videoData: VideoResponse = {
  videos: [video],
  sources: [{
    id: 'yt1',
    name: 'Channel',
    website: 'https://youtube.com',
    description: 'A channel',
    category: 'Finance',
  }],
  cached_at: '2026-08-01T00:00:00Z',
  cache_expires_at: '2026-08-01T01:00:00Z',
  total_items: 1,
}

function renderSection() {
  return render(
    <VideoSection
      videoData={videoData}
      filteredVideos={[video]}
      paginatedVideos={[video]}
      selectedVideoCategories={new Set(['Finance'])}
      toggleVideoCategory={vi.fn()}
      toggleAllVideoCategories={vi.fn()}
      allVideoCategoriesSelected={false}
      selectedVideoSources={new Set(['yt1'])}
      toggleVideoSource={vi.fn()}
      toggleAllVideoSources={vi.fn()}
      allVideoSourcesSelected={false}
      videoPage={1}
      setVideoPage={vi.fn()}
      videoTotalPages={1}
      pageSize={50}
      markSeen={vi.fn()}
      findVideo={vi.fn()}
    />,
  )
}

describe('VideoSection mobile targets', () => {
  beforeEach(() => {
    playerState.isPlaying = false
    playerState.currentVideo = null
  })

  test('gives mark-as-watched and open-on-YouTube 44px targets', () => {
    renderSection()

    expect(screen.getByRole('button', { name: 'Mark as watched' }).className).toMatch(/min-h-11/)
    expect(screen.getByRole('button', { name: 'Mark as watched' }).className).toMatch(/min-w-11/)
    expect(screen.getByTitle('Open on YouTube').className).toMatch(/min-h-11/)
    expect(screen.getByTitle('Open on YouTube').className).toMatch(/min-w-11/)
  })

  test('keeps the start-from dropdown inside the phone viewport', async () => {
    const user = userEvent.setup()
    renderSection()

    await user.click(screen.getByRole('button', { name: /start from video/i }))
    const panel = screen.getByText(/hover to preview/i).parentElement?.parentElement
    expect(panel?.className).toContain('min(20rem')
  })

  test('gives Find Playing a 44px target', () => {
    playerState.isPlaying = true
    playerState.currentVideo = { video_id: video.video_id }
    renderSection()
    expect(screen.getByTitle('Scroll to currently playing video').className).toContain('min-h-11')
  })
})

