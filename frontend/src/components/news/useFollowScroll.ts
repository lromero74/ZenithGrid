import { useCallback, useEffect, useRef, type RefObject } from 'react'
import { isEditableHotkeyTarget } from '../../utils/mediaHotkeys'

// When the user pans the expanded reader to read ahead, follow-scroll
// waits this long after the last scroll input (and after the pointer or
// finger is lifted) before easing the view back to the spoken word.
export const FOLLOW_SCROLL_RESUME_MS = 3000

interface FollowScrollOptions {
  contentRef: RefObject<HTMLDivElement | null>
  wordRefs: RefObject<(HTMLSpanElement | null)[]>
  currentWordIndex: number
  isExpanded: boolean
}

/**
 * Follow-scroll for the expanded article reader: keep the spoken word in
 * view as playback advances — unless the user is panning the text
 * themselves. Any pan input (wheel, touch, pointer, scroll keys) holds
 * the follow; the hold releases FOLLOW_SCROLL_RESUME_MS after the last
 * input AND after the pointer/finger lifts, then the view eases back
 * to the spoken word once. Input during the dwell resets it; input
 * during the return scroll snap-stops the return at the current offset.
 * Word highlighting lives in the component and advances either way.
 */
export function useFollowScroll({ contentRef, wordRefs, currentWordIndex, isExpanded }: FollowScrollOptions): void {
  const currentWordIndexRef = useRef(currentWordIndex)
  const userScrollHoldRef = useRef(false)
  const scrollContactRef = useRef(false)
  const followResumeTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const returnScrollTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const returnScrollInFlightRef = useRef(false)

  // Scroll so the spoken word is back in view when it has drifted out
  // of the ±50px band — shared by the word-tick effect and the
  // post-scroll dwell return below.
  const followCurrentWord = useCallback(() => {
    const idx = currentWordIndexRef.current
    const wordEl = idx >= 0 ? wordRefs.current[idx] : null
    const container = contentRef.current
    if (!wordEl || !container) return

    const wordRect = wordEl.getBoundingClientRect()
    const containerRect = container.getBoundingClientRect()

    const isAbove = wordRect.top < containerRect.top + 50
    const isBelow = wordRect.bottom > containerRect.bottom - 50

    if (isAbove || isBelow) {
      wordEl.scrollIntoView({
        behavior: 'smooth',
        block: 'center',
      })
    }
  }, [contentRef, wordRefs])

  useEffect(() => {
    currentWordIndexRef.current = currentWordIndex
  }, [currentWordIndex])

  // Auto-scroll to keep the current word visible in expanded mode —
  // unless the user is panning the text themselves (hold effect below).
  useEffect(() => {
    if (!isExpanded) return
    if (userScrollHoldRef.current) return
    followCurrentWord()
  }, [currentWordIndex, isExpanded, followCurrentWord])

  // User-wins scrolling: track pan input on the content container and
  // manage the hold/dwell/return lifecycle described above.
  useEffect(() => {
    if (!isExpanded) return
    const container = contentRef.current
    if (!container) return

    const scheduleResume = () => {
      if (followResumeTimerRef.current) clearTimeout(followResumeTimerRef.current)
      followResumeTimerRef.current = setTimeout(() => {
        followResumeTimerRef.current = null
        if (scrollContactRef.current) {
          // Still touching — the release restarts the dwell.
          scheduleResume()
          return
        }
        userScrollHoldRef.current = false
        returnScrollInFlightRef.current = true
        followCurrentWord()
        if (returnScrollTimerRef.current) clearTimeout(returnScrollTimerRef.current)
        returnScrollTimerRef.current = setTimeout(() => {
          returnScrollTimerRef.current = null
          returnScrollInFlightRef.current = false
        }, 700)
      }, FOLLOW_SCROLL_RESUME_MS)
    }

    const noteUserScroll = () => {
      userScrollHoldRef.current = true
      if (followResumeTimerRef.current) {
        clearTimeout(followResumeTimerRef.current)
        followResumeTimerRef.current = null
      }
      if (returnScrollInFlightRef.current) {
        // Snap-stop our own smooth return scroll at the current offset.
        container.scrollTo({ top: container.scrollTop })
        returnScrollInFlightRef.current = false
        if (returnScrollTimerRef.current) {
          clearTimeout(returnScrollTimerRef.current)
          returnScrollTimerRef.current = null
        }
      }
      scheduleResume()
    }

    const onContactStart = () => {
      scrollContactRef.current = true
      noteUserScroll()
    }
    const onContactEnd = () => {
      scrollContactRef.current = false
      noteUserScroll()
    }
    const SCROLL_KEYS = new Set(['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End'])
    const onKeyDown = (e: KeyboardEvent) => {
      if (!SCROLL_KEYS.has(e.key) || isEditableHotkeyTarget(e.target)) return
      noteUserScroll()
    }

    container.addEventListener('wheel', noteUserScroll, { passive: true })
    container.addEventListener('touchstart', onContactStart, { passive: true })
    container.addEventListener('touchmove', noteUserScroll, { passive: true })
    container.addEventListener('touchend', onContactEnd)
    container.addEventListener('touchcancel', onContactEnd)
    container.addEventListener('pointerdown', onContactStart)
    container.addEventListener('pointerup', onContactEnd)
    container.addEventListener('pointercancel', onContactEnd)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      container.removeEventListener('wheel', noteUserScroll)
      container.removeEventListener('touchstart', onContactStart)
      container.removeEventListener('touchmove', noteUserScroll)
      container.removeEventListener('touchend', onContactEnd)
      container.removeEventListener('touchcancel', onContactEnd)
      container.removeEventListener('pointerdown', onContactStart)
      container.removeEventListener('pointerup', onContactEnd)
      container.removeEventListener('pointercancel', onContactEnd)
      document.removeEventListener('keydown', onKeyDown)
      if (followResumeTimerRef.current) {
        clearTimeout(followResumeTimerRef.current)
        followResumeTimerRef.current = null
      }
      if (returnScrollTimerRef.current) {
        clearTimeout(returnScrollTimerRef.current)
        returnScrollTimerRef.current = null
      }
      userScrollHoldRef.current = false
      scrollContactRef.current = false
      returnScrollInFlightRef.current = false
    }
  }, [isExpanded, followCurrentWord, contentRef])
}
