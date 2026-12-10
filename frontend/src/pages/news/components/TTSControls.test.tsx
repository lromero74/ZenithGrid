import { describe, test, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { TTSControls } from './TTSControls'

const idleHandlers = {
  onLoadAndPlay: vi.fn(),
  onPlay: vi.fn(),
  onPause: vi.fn(),
  onResume: vi.fn(),
  onStop: vi.fn(),
  onReplay: vi.fn(),
  onSkipWords: vi.fn(),
  onSetVoice: vi.fn(),
  onSetRate: vi.fn(),
}

function renderPlaying() {
  return render(
    <TTSControls
      isLoading={false}
      isPlaying
      isPaused={false}
      isReady
      error={null}
      currentTime={12}
      duration={60}
      currentVoice="en-US-AriaNeural"
      playbackRate={1}
      {...idleHandlers}
    />,
  )
}

describe('TTSControls tap targets', () => {
  test('names skip/restart/stop and gives them a 44px target while playing', () => {
    renderPlaying()

    for (const name of ['Restart', 'Back 10 words', 'Forward 10 words', 'Stop']) {
      const button = screen.getByRole('button', { name })
      expect(button).toHaveAttribute('aria-label', name)
      expect(button.className).toContain('min-h-11')
      expect(button.className).toContain('min-w-11')
    }
  })
})

describe('TTSControls engine badge', () => {
  function renderIdle(engine?: string | null) {
    return render(
      <TTSControls
        isLoading={false}
        isPlaying={false}
        isPaused={false}
        isReady={false}
        error={null}
        currentTime={0}
        duration={0}
        currentVoice="aria"
        playbackRate={1}
        engine={engine}
        {...idleHandlers}
      />,
    )
  }

  test('shows a Cloud badge for the edge engine', () => {
    renderIdle('edge')
    expect(screen.getByText('Cloud')).toBeTruthy()
    expect(screen.queryByText('On-device')).toBeNull()
  })

  test('shows an On-device badge for the local engine', () => {
    renderIdle('local')
    expect(screen.getByText('On-device')).toBeTruthy()
    expect(screen.queryByText('Cloud')).toBeNull()
  })

  test('shows no badge when the engine is absent', () => {
    renderIdle(undefined)
    expect(screen.queryByText('Cloud')).toBeNull()
    expect(screen.queryByText('On-device')).toBeNull()
  })
})
