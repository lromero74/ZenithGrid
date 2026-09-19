/**
 * Development-only diagnostics. Single home for console noise that must
 * never reach production browsers: websocket lifecycle chatter, TTS flow
 * tracing, and similar. Errors and warnings keep using console directly.
 */
export function isDevLogEnabled(): boolean {
  try {
    const flag: unknown = import.meta.env?.DEV
    return flag === true || flag === 'true'
  } catch {
    return false
  }
}

export function devLog(...args: unknown[]): void {
  if (isDevLogEnabled()) {
    // eslint-disable-next-line no-console
    console.debug(...args)
  }
}
