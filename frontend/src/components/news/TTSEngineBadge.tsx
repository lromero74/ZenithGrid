/**
 * Engine badge: which TTS engine rendered the playback.
 * "Cloud" for edge-tts, "On-device" for the local Kokoro model.
 * Renders nothing when the engine is unknown (old cached responses) —
 * never guess.
 */

export function TTSEngineBadge({ engine }: { engine?: string | null }) {
  if (engine !== 'edge' && engine !== 'local') return null
  return (
    <span className="px-1.5 py-0.5 rounded text-xs font-medium bg-slate-700/50 text-slate-400 border border-slate-600">
      {engine === 'edge' ? 'Cloud' : 'On-device'}
    </span>
  )
}
