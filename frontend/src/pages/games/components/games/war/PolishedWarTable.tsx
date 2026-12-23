/**
 * The polished SharedGames War table, mounted chromelessly into ZenithGrid.
 * The embed owns the deal lifecycle (it can restart internally via its own
 * Play Again); the host owns reporting, persistence choice display and
 * disposal. Solo play only — rooms stay on the Classic table until the
 * room-intent seam lands.
 */

import { useEffect, useRef } from 'react'
import type { WarState } from 'shared-games/engines/war'
import type { MatchResult } from 'shared-games/protocol'
import { ZENITHGRID_APP_ID } from '../../../utils/engineOutcome'

/** Shape of the mounted polished table handle (subset we use). */
interface MountedTable {
  dispose?: () => void
}

interface MountGameOptions {
  gameId: string
  appId?: string
  initialState?: WarState
  onState?: (state: WarState) => void
  onGameOver?: (match: MatchResult) => void
}

interface PolishedWarTableProps {
  initialState?: WarState
  onState?: (state: WarState) => void
  onGameOver?: (match: MatchResult) => void
  onMountError?: () => void
}

export function PolishedWarTable({ initialState, onState, onGameOver, onMountError }: PolishedWarTableProps) {
  const mountRef = useRef<HTMLDivElement>(null)
  const handleRef = useRef<MountedTable | null>(null)
  const callbacksRef = useRef({ onState, onGameOver })
  callbacksRef.current = { onState, onGameOver }

  useEffect(() => {
    let cancelled = false
    const mountEl = mountRef.current
    const onMountErrorRef = { current: onMountError }
    onMountErrorRef.current = onMountError
    void (async () => {
      try {
        // The package ships shared-games/mount as untyped JS (no mount.d.ts
        // upstream yet — asked for in the shared-games-contract room). The
        // boundary below stays fully typed; drop the suppression once the
        // upstream types land.
        // @ts-expect-error untyped subpath: shared-games/mount
        const mountModule = await import('shared-games/mount')
        const mountGame = mountModule.mountGame as (
          el: HTMLElement,
          opts: MountGameOptions,
        ) => Promise<MountedTable>
        if (cancelled || !mountEl) {
          return
        }
        const handle = await mountGame(mountEl, {
          gameId: 'war',
          appId: ZENITHGRID_APP_ID,
          initialState,
          onState: (s: WarState) => callbacksRef.current.onState?.(s),
          onGameOver: (m: MatchResult) => callbacksRef.current.onGameOver?.(m),
        })
        if (cancelled) {
          // Unmounted while the mount was in flight: dispose immediately
          // so no orphaned pacer or listener survives.
          try {
            handle.dispose?.()
          } finally {
            if (mountEl) {
              mountEl.innerHTML = ''
            }
          }
          return
        }
        handleRef.current = handle
      } catch {
        if (!cancelled) {
          onMountErrorRef.current?.()
        }
      }
    })()
    return () => {
      cancelled = true
      try {
        handleRef.current?.dispose?.()
      } finally {
        handleRef.current = null
        if (mountEl) {
          mountEl.innerHTML = ''
        }
      }
    }
    // Mount once per mount of this element; switching tables unmounts it.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  return <div ref={mountRef} className="w-full" data-testid="polished-war-table" />
}
