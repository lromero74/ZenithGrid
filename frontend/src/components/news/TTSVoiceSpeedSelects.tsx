import type { TTSVoice } from '../../constants/voices'
import { isLocalVoiceId } from '../../constants/voices'

function renderVoiceOptions(voices: TTSVoice[]) {
  return voices.map((voice) => (
    <option key={voice.id} value={voice.id}>
      {voice.name} ({voice.gender}{voice.locale ? `, ${voice.locale}` : ''})
    </option>
  ))
}

interface TTSVoiceSpeedSelectsProps {
  voices: TTSVoice[]
  currentVoice: string
  playbackRate: number
  voiceDisabled?: boolean
  onSetVoice: (voice: string) => void
  onSetRate: (rate: number) => void
  layout?: 'inline' | 'stacked'
  voiceHint?: string
}

const RATES = [0.75, 1, 1.25, 1.5, 2]

export function TTSVoiceSpeedSelects({
  voices,
  currentVoice,
  playbackRate,
  voiceDisabled = false,
  onSetVoice,
  onSetRate,
  layout = 'inline',
  voiceHint,
}: TTSVoiceSpeedSelectsProps) {
  const stacked = layout === 'stacked'
  const cloudVoices = voices.filter((voice) => !isLocalVoiceId(voice.id))
  const localVoices = voices.filter((voice) => isLocalVoiceId(voice.id))
  return (
    <div className={stacked ? 'flex flex-col gap-3' : 'flex flex-wrap items-center gap-3'}>
      <div className={stacked ? '' : 'flex items-center space-x-2'}>
        <label className="mb-1 block text-xs text-slate-400" htmlFor="tts-voice-select">
          Voice
        </label>
        <select
          id="tts-voice-select"
          value={voices.some((voice) => voice.id === currentVoice) ? currentVoice : (voices[0]?.id ?? '')}
          onChange={(event) => onSetVoice(event.target.value)}
          disabled={voiceDisabled}
          className={`min-h-11 rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-sm text-white disabled:opacity-50 ${stacked ? 'w-full' : ''}`}
        >
          {cloudVoices.length > 0 && (
            <optgroup label="Cloud">
              {renderVoiceOptions(cloudVoices)}
            </optgroup>
          )}
          {localVoices.length > 0 && (
            <optgroup label="On-device">
              {renderVoiceOptions(localVoices)}
            </optgroup>
          )}
        </select>
        {voiceHint && <p className="mt-1 text-xs text-slate-500">{voiceHint}</p>}
      </div>
      <div className={stacked ? '' : 'flex items-center space-x-2'}>
        <label className="mb-1 block text-xs text-slate-400" htmlFor="tts-speed-select">
          Speed
        </label>
        <select
          id="tts-speed-select"
          value={playbackRate}
          onChange={(event) => onSetRate(parseFloat(event.target.value))}
          className={`min-h-11 rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-sm text-white ${stacked ? 'w-full' : ''}`}
        >
          {RATES.map((rate) => (
            <option key={rate} value={rate}>{rate}x</option>
          ))}
        </select>
      </div>
    </div>
  )
}
