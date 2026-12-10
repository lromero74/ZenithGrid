import { describe, test, expect, vi } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { TTSVoiceSpeedSelects } from './TTSVoiceSpeedSelects'

const voices = [
  { id: 'aria', name: 'Aria', gender: 'Female' as const, locale: 'US' },
  { id: 'neerja', name: 'Neerja', gender: 'Female' as const, locale: 'IN' },
]

describe('TTSVoiceSpeedSelects', () => {
  test('renders full-width stacked controls for the mobile player', () => {
    render(
      <TTSVoiceSpeedSelects
        voices={voices}
        currentVoice="aria"
        playbackRate={1}
        onSetVoice={() => {}}
        onSetRate={() => {}}
        layout="stacked"
      />,
    )
    expect(screen.getByLabelText('Voice').className).toContain('w-full')
    expect(screen.getByLabelText('Speed').className).toContain('min-h-11')
  })

  test('changes voice and speed', async () => {
    const user = userEvent.setup()
    const onSetVoice = vi.fn()
    const onSetRate = vi.fn()
    render(
      <TTSVoiceSpeedSelects
        voices={voices}
        currentVoice="aria"
        playbackRate={1}
        onSetVoice={onSetVoice}
        onSetRate={onSetRate}
      />,
    )
    await user.selectOptions(screen.getByLabelText('Voice'), 'neerja')
    await user.selectOptions(screen.getByLabelText('Speed'), '1.25')
    expect(onSetVoice).toHaveBeenCalledWith('neerja')
    expect(onSetRate).toHaveBeenCalledWith(1.25)
  })

  test('groups on-device voices separately from cloud voices', async () => {
    const user = userEvent.setup()
    const onSetVoice = vi.fn()
    render(
      <TTSVoiceSpeedSelects
        voices={[
          ...voices,
          {
            id: 'local:af_heart',
            name: 'Heart',
            gender: 'Female' as const,
            locale: 'US',
          },
        ]}
        currentVoice="aria"
        playbackRate={1}
        onSetVoice={onSetVoice}
        onSetRate={() => {}}
      />,
    )
    const group = screen.getByRole('group', { name: 'On-device' })
    expect(group).toBeTruthy()
    expect(
      within(group).getByRole('option', { name: /Heart/ }),
    ).toBeTruthy()
    await user.selectOptions(
      screen.getByLabelText('Voice'),
      'local:af_heart',
    )
    expect(onSetVoice).toHaveBeenCalledWith('local:af_heart')
  })
})
