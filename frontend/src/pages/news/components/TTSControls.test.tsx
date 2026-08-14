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
