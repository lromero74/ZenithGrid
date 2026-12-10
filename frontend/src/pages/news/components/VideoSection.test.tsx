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

function renderSection(resetFilters = vi.fn()) {
  return render(
    <VideoSection
      videoData={videoData}
      resetFilters={resetFilters}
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

describe('VideoSection category narrows channel pills', () => {
  const cryptoVideo: VideoItem = {
    ...video,
    id: 11,
    video_id: 'crypto1',
    source: 'yt-crypto',
    source_name: 'CryptoChan',
    channel_name: 'CryptoChan',
    category: 'CryptoCurrency',
  }
  const finVideo: VideoItem = {
    ...video,
    id: 12,
    video_id: 'fin1',
    source: 'yt-fin',
    source_name: 'FinChan',
    channel_name: 'FinChan',
    category: 'Finance',
  }
  const multiChannelData: VideoResponse = {
    ...videoData,
    videos: [cryptoVideo, finVideo],
    sources: [
      { id: 'yt-crypto', name: 'CryptoChan', website: 'https://youtube.com',
        description: 'Crypto channel', category: 'CryptoCurrency' },
      { id: 'yt-fin', name: 'FinChan', website: 'https://youtube.com',
        description: 'Finance channel', category: 'Finance' },
      { id: 'yt-quiet', name: 'QuietChan', website: 'https://youtube.com',
        description: 'Crypto channel with no videos yet', category: 'CryptoCurrency' },
    ],
  }

  function renderNarrowed(selected: Set<string>, allSelected: boolean) {
    return render(
      <VideoSection
        videoData={multiChannelData}
        filteredVideos={[cryptoVideo, finVideo]}
        paginatedVideos={[cryptoVideo, finVideo]}
        selectedVideoCategories={selected}
        toggleVideoCategory={vi.fn()}
        toggleAllVideoCategories={vi.fn()}
        allVideoCategoriesSelected={allSelected}
        selectedVideoSources={new Set(['yt-crypto'])}
        toggleVideoSource={vi.fn()}
        toggleAllVideoSources={vi.fn()}
        allVideoSourcesSelected={false}
        videoPage={1}
        setVideoPage={vi.fn()}
        videoTotalPages={1}
        pageSize={50}
        markSeen={vi.fn()}
        findVideo={vi.fn()}
        resetFilters={vi.fn()}
      />,
    )
  }

  test('selecting CryptoCurrency narrows channels to crypto channels only', () => {
    renderNarrowed(new Set(['CryptoCurrency']), false)

    expect(screen.getByRole('button', { name: /CryptoChan/ })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /FinChan/ })).not.toBeInTheDocument()
  })

  test('a selected-category channel with no videos stays visible greyed', () => {
    renderNarrowed(new Set(['CryptoCurrency']), false)

    // Zero-video entries keep the greyed unselected treatment, not removal.
    expect(screen.getByRole('button', { name: /QuietChan/ })).toBeInTheDocument()
  })

  test('clearing the categories restores every channel', () => {
    renderNarrowed(new Set(), false)

    expect(screen.getByRole('button', { name: /CryptoChan/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /FinChan/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /QuietChan/ })).toBeInTheDocument()
  })

  test('all categories selected shows every channel', () => {
    renderNarrowed(new Set(['CryptoCurrency', 'Finance']), true)

    expect(screen.getByRole('button', { name: /CryptoChan/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /FinChan/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /QuietChan/ })).toBeInTheDocument()
  })
})

describe('VideoSection reset filters', () => {
  test('Reset filters button restores defaults in one click', async () => {
    const user = userEvent.setup()
    const resetFilters = vi.fn()
    renderSection(resetFilters)

    await user.click(screen.getByRole('button', { name: 'Reset filters' }))

    expect(resetFilters).toHaveBeenCalledTimes(1)
  })
})
