/**
 * Dino Runner — canvas-based pixel-art endless runner.
 *
 * Features: keyboard + touch controls, variable-height jumps, ducking,
 * day/night cycle, progressive speed, high score tracking.
 */

import { useState, useCallback, useRef, useEffect, useMemo } from 'react'
import { GameLayout } from '../../GameLayout'
import { GameOverModal } from '../../GameOverModal'
import { useGameScores } from '../../../hooks/useGameScores'
import {
  createGame, update, computeAutoInput,
  CANVAS_WIDTH, CANVAS_HEIGHT, GROUND_Y,
  type GameState, type InputState,
} from 'shared-games/engines/dino-runner'
import { Eye, EyeOff, HelpCircle, Music } from 'lucide-react'
import type { GameStatus } from '../../../types'
import { useGameMusic } from '../../../audio/useGameMusic'
import { getSongForGame } from '../../../audio/songRegistry'
import { MusicToggle } from '../../MusicToggle'
import { useGameSFX } from '../../../audio/useGameSFX'
import { MultiplayerWrapper, type RoomConfig } from '../../multiplayer/MultiplayerWrapper'
import { RaceOverlay, CountdownOverlay } from '../../multiplayer/RaceOverlay'
import { useRaceMode } from '../../multiplayer/useRaceMode'
import { setGameRngStreams, resetGameRng } from 'shared-games/engines/dino-runner'
import { createSeededRandom } from '../../../utils/seededRandom'
import { DinoRunnerHelp } from './DinoRunnerHelp'
import { renderDinoState } from './dinoRunnerRender'

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------

function DinoRunnerSinglePlayer({ onGameEnd, onStateChange, isMultiplayer, inputBlocked, autoStart }: { onGameEnd?: (score: number) => void; onStateChange?: (state: object, intervalMs?: number) => void; isMultiplayer?: boolean; inputBlocked?: boolean; autoStart?: boolean } = {}) {
  const [gameStatus, setGameStatus] = useState<GameStatus>('idle')
  const [showHelp, setShowHelp] = useState(false)
  const [displayScore, setDisplayScore] = useState(0)
  const [displayHigh, setDisplayHigh] = useState(0)
  const { getHighScore, saveScore } = useGameScores()
  const bestScore = getHighScore('dino-runner') ?? 0

  const [rhythmMode, setRhythmMode] = useState(false)

  const canvasRef = useRef<HTMLCanvasElement>(null)
  const stateRef = useRef<GameState>(createGame(bestScore))
  const inputRef = useRef<InputState>({ jump: false, duck: false })
  const rafRef = useRef<number>(0)
  const gameStatusRef = useRef<GameStatus>('idle')
  const touchStartRef = useRef<{ x: number; y: number } | null>(null)
  const autoPlayRef = useRef(false)
  const [autoPlay, setAutoPlay] = useState(false)
  const inputBlockedRef = useRef(!!inputBlocked)
  inputBlockedRef.current = !!inputBlocked
  const onStateChangeRef = useRef(onStateChange)
  onStateChangeRef.current = onStateChange

  // Music engine
  const dinoSong = useMemo(() => getSongForGame('dino-runner'), [])
  const music = useGameMusic(dinoSong)
  const sfx = useGameSFX('dino-runner')

  // -----------------------------------------------------------------------
  // Landscape fullscreen on mobile
  // -----------------------------------------------------------------------

  const [isLandscape, setIsLandscape] = useState(false)

  useEffect(() => {
    const mql = window.matchMedia('(orientation: landscape) and (max-height: 500px)')
    const update = () => setIsLandscape(mql.matches)
    update()
    mql.addEventListener('change', update)
    return () => mql.removeEventListener('change', update)
  }, [])

  // -----------------------------------------------------------------------
  // Rendering
  // -----------------------------------------------------------------------

  const render = useCallback((state: GameState) => {
    const canvas = canvasRef.current
    if (!canvas) return
    const ctx = canvas.getContext('2d')
    if (!ctx) return
    renderDinoState(ctx, state)
  }, [])

  const gameLoop = useCallback(() => {
    const state = stateRef.current
    const input = autoPlayRef.current ? computeAutoInput(state) : (inputBlockedRef.current ? { jump: false, duck: false } : inputRef.current)
    const next = update(state, input)
    stateRef.current = next

    // Auto-play: auto-restart on death
    if (autoPlayRef.current && next.phase === 'dead') {
      const hi = Math.max(bestScore, Math.floor(next.highScore))
      stateRef.current = createGame(hi, next.rhythmMode)
      stateRef.current = { ...stateRef.current, phase: 'waiting' }
      render(stateRef.current)
      rafRef.current = requestAnimationFrame(gameLoop)
      return
    }

    // Sync React state only when needed
    if (next.phase !== state.phase) {
      if (next.phase === 'dead') {
        gameStatusRef.current = 'lost'
        setGameStatus('lost')
        saveScore('dino-runner', Math.floor(next.score))
        sfx.play('die')
        onGameEnd?.(Math.floor(next.score))
      } else if (next.phase === 'playing' && state.phase === 'waiting') {
        gameStatusRef.current = 'playing'
        setGameStatus('playing')
        music.start()
      }
    }
    // Detect score milestones (every 100 points)
    if (next.milestoneFlash > 0 && state.milestoneFlash === 0) {
      sfx.play('score')
    }
    // Update music parameters (every 10 frames to avoid thrashing)
    if (next.phase === 'playing' && next.frameCount % 10 === 0) {
      music.updateParams({
        speed: next.speed,
        score: next.score,
        isNight: next.nightTransition,
        weather: next.weather.type,
      })
    }
    // Update score display periodically (every 5 frames to reduce renders)
    if (next.frameCount % 5 === 0 || next.phase === 'dead') {
      setDisplayScore(Math.floor(next.score))
      setDisplayHigh(Math.floor(next.highScore))
    }

    render(next)

    // Broadcast game state for spectators.
    // Key state transitions (jump/duck/land/death) send immediately (interval=0)
    // to give the interpolation buffer crisp keyframes. Regular ticks use 200ms.
    if (onStateChangeRef.current && (next.phase === 'playing' || next.phase === 'dead')) {
      const dinoChanged = next.dino.ducking !== state.dino.ducking
        || (next.dino.y < GROUND_Y && state.dino.y >= GROUND_Y)   // jump start
        || (next.dino.y >= GROUND_Y && state.dino.y < GROUND_Y)   // landed
        || next.dino.dead !== state.dino.dead
      onStateChangeRef.current(next, dinoChanged ? 0 : 200)
    }

    rafRef.current = requestAnimationFrame(gameLoop)
  }, [render, saveScore, music, sfx, bestScore, onGameEnd])

  const restartGame = useCallback(() => {
    const hi = Math.max(bestScore, Math.floor(stateRef.current.highScore))
    stateRef.current = createGame(hi, rhythmMode)
    inputRef.current = { jump: false, duck: false }
    gameStatusRef.current = 'idle'
    setGameStatus('idle')
    setDisplayScore(0)
  }, [bestScore, rhythmMode])

  // -----------------------------------------------------------------------
  // Keyboard controls
  // -----------------------------------------------------------------------

  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === ' ' || e.key === 'ArrowUp') {
        e.preventDefault()
        if (inputBlockedRef.current) return
        music.init() // safe to call repeatedly; only inits once
        sfx.init()
        if (gameStatusRef.current === 'lost') {
          restartGame()
          return
        }
        inputRef.current.jump = true
        sfx.play('jump')
      }
      if (e.key === 'ArrowDown') {
        e.preventDefault()
        if (inputBlockedRef.current) return
        inputRef.current.duck = true
      }
    }
    const handleKeyUp = (e: KeyboardEvent) => {
      if (e.key === ' ' || e.key === 'ArrowUp') {
        inputRef.current.jump = false
      }
      if (e.key === 'ArrowDown') {
        inputRef.current.duck = false
      }
    }
    document.addEventListener('keydown', handleKeyDown)
    document.addEventListener('keyup', handleKeyUp)
    return () => {
      document.removeEventListener('keydown', handleKeyDown)
      document.removeEventListener('keyup', handleKeyUp)
    }
  }, [restartGame, music, sfx])

  // -----------------------------------------------------------------------
  // Touch controls
  // -----------------------------------------------------------------------

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return

    let jumpTimer: ReturnType<typeof setTimeout> | null = null

    const handleTouchStart = (e: TouchEvent) => {
      e.preventDefault()
      if (inputBlockedRef.current) return
      music.init() // safe to call repeatedly; only inits once
      sfx.init()
      const t = e.touches[0]
      touchStartRef.current = { x: t.clientX, y: t.clientY }

      if (gameStatusRef.current === 'lost') {
        restartGame()
        return
      }
      // Delay jump to give touchmove a chance to detect swipe-down (duck)
      if (jumpTimer) clearTimeout(jumpTimer)
      jumpTimer = setTimeout(() => {
        if (!inputRef.current.duck) {
          inputRef.current.jump = true
          sfx.play('jump')
        }
        jumpTimer = null
      }, 80)
    }
    const handleTouchMove = (e: TouchEvent) => {
      if (!touchStartRef.current || e.touches.length === 0) return
      const t = e.touches[0]
      const dy = t.clientY - touchStartRef.current.y
      if (dy > 20) {
        // Swiping down — duck, cancel pending jump
        if (jumpTimer) { clearTimeout(jumpTimer); jumpTimer = null }
        inputRef.current.jump = false
        inputRef.current.duck = true
      } else if (dy < -10) {
        // Swiping up — ensure jump
        inputRef.current.duck = false
        if (!inputRef.current.jump) {
          inputRef.current.jump = true
          sfx.play('jump')
        }
      }
    }
    const handleTouchEnd = () => {
      // If jump timer is still pending, it was a quick tap — fire a short jump
      if (jumpTimer) {
        clearTimeout(jumpTimer)
        jumpTimer = null
        if (!inputRef.current.duck) {
          inputRef.current.jump = true
          sfx.play('jump')
          // Release after one frame so the dino gets minimum jump height
          requestAnimationFrame(() => { inputRef.current.jump = false })
        }
      } else {
        // Finger lifted — release jump (ends variable-height hold)
        inputRef.current.jump = false
      }
      inputRef.current.duck = false
      touchStartRef.current = null
    }

    canvas.addEventListener('touchstart', handleTouchStart, { passive: false })
    canvas.addEventListener('touchmove', handleTouchMove, { passive: true })
    canvas.addEventListener('touchend', handleTouchEnd, { passive: true })
    return () => {
      canvas.removeEventListener('touchstart', handleTouchStart)
      canvas.removeEventListener('touchmove', handleTouchMove)
      canvas.removeEventListener('touchend', handleTouchEnd)
    }
  }, [restartGame, isLandscape, music, sfx])

  // -----------------------------------------------------------------------
  // Auto-start when countdown finishes (multiplayer sync-start)
  // -----------------------------------------------------------------------

  useEffect(() => {
    if (autoStart && stateRef.current.phase === 'waiting') {
      stateRef.current = { ...stateRef.current, phase: 'playing' }
      gameStatusRef.current = 'playing'
      setGameStatus('playing')
      music.init()
      sfx.init()
      music.start()
    }
  }, [autoStart, music, sfx])

  // -----------------------------------------------------------------------
  // Animation frame loop
  // -----------------------------------------------------------------------

  useEffect(() => {
    render(stateRef.current)
    rafRef.current = requestAnimationFrame(gameLoop)
    return () => cancelAnimationFrame(rafRef.current)
  }, [gameLoop, render])

  // -----------------------------------------------------------------------
  // Responsive canvas scaling
  // -----------------------------------------------------------------------

  const toggleAutoPlay = useCallback(() => {
    const next = !autoPlayRef.current
    autoPlayRef.current = next
    setAutoPlay(next)
    if (next) {
      // Auto-start if idle or dead
      const phase = stateRef.current.phase
      if (phase === 'waiting' || phase === 'dead') {
        const hi = Math.max(bestScore, Math.floor(stateRef.current.highScore))
        stateRef.current = createGame(hi, stateRef.current.rhythmMode)
        inputRef.current = { jump: false, duck: false }
        gameStatusRef.current = 'idle'
        setGameStatus('idle')
      }
    }
  }, [bestScore])

  const toggleRhythmMode = useCallback(() => {
    setRhythmMode(prev => {
      const next = !prev
      // Restart game with new mode
      const hi = Math.max(bestScore, Math.floor(stateRef.current.highScore))
      stateRef.current = createGame(hi, next)
      inputRef.current = { jump: false, duck: false }
      gameStatusRef.current = 'idle'
      setGameStatus('idle')
      setDisplayScore(0)
      return next
    })
  }, [bestScore])

  const controls = (
    <div className="flex items-center justify-between">
      <div className="flex items-center gap-2">
        <button
          onClick={toggleAutoPlay}
          className={`flex items-center gap-1.5 px-2.5 py-1 rounded text-xs font-medium transition-colors ${
            autoPlay
              ? 'bg-blue-600/20 text-blue-400 border border-blue-500/30'
              : 'bg-slate-700/50 text-slate-400 border border-slate-600/30 hover:bg-slate-700'
          }`}
        >
          {autoPlay ? <Eye className="w-3 h-3" /> : <EyeOff className="w-3 h-3" />}
          View Mode
        </button>
        <button
          onClick={toggleRhythmMode}
          className={`flex items-center gap-1.5 px-2.5 py-1 rounded text-xs font-medium transition-colors ${
            rhythmMode
              ? 'bg-purple-600/20 text-purple-400 border border-purple-500/30'
              : 'bg-slate-700/50 text-slate-400 border border-slate-600/30 hover:bg-slate-700'
          }`}
        >
          <Music className="w-3 h-3" />
          Rhythm
        </button>
        <MusicToggle music={music} sfx={sfx} />
        <button
          onClick={() => setShowHelp(true)}
          className="p-1.5 rounded hover:bg-slate-700 transition-colors text-slate-400 hover:text-white"
          title="How to Play"
        >
          <HelpCircle className="w-4 h-4" />
        </button>
      </div>
      <span className="text-xs text-slate-500">
        {autoPlay ? 'AI is playing — sit back and watch'
          : rhythmMode ? 'Rhythm Mode — obstacles sync to the beat'
          : 'Space / Tap = Jump  |  Down = Duck'}
      </span>
    </div>
  )

  return (
    <GameLayout title="Dino Runner" score={displayScore} bestScore={displayHigh} controls={controls}>
      {/*
        Canvas wrapper: in landscape, goes fullscreen via fixed positioning.
        Canvas stays in the same React tree position — no unmount/remount,
        so refs and event listeners survive orientation changes.
      */}
      <div
        className={isLandscape
          ? 'fixed inset-0 z-50 bg-black flex items-center justify-center'
          : 'relative flex flex-col items-center space-y-4'
        }
        style={isLandscape ? { touchAction: 'none' } : undefined}
      >
        <canvas
          ref={canvasRef}
          width={CANVAS_WIDTH}
          height={CANVAS_HEIGHT}
          className={isLandscape ? '' : 'rounded-lg border border-slate-700 w-full'}
          style={{
            maxWidth: isLandscape ? undefined : CANVAS_WIDTH,
            touchAction: 'none',
            imageRendering: 'pixelated',
            ...(isLandscape ? { width: '100vw', height: '100vh', objectFit: 'contain' } : {}),
          }}
        />
        {!isLandscape && (
          <p className="text-xs text-slate-500 sm:hidden">
            Tap to jump. Swipe down to duck.
          </p>
        )}
        {gameStatus === 'lost' && !autoPlay && !isMultiplayer && (
          <GameOverModal
            status="lost"
            score={displayScore}
            bestScore={displayHigh}
            onPlayAgain={restartGame}
            music={music}
            sfx={sfx}
          />
        )}
      </div>

      {showHelp && <DinoRunnerHelp onClose={() => setShowHelp(false)} />}
    </GameLayout>
  )
}

/**
 * Spectator canvas — ultra-smooth 60fps via snapshot interpolation.
 *
 * Instead of predicting and correcting (which always causes micro-stutter),
 * we buffer snapshots and always render BETWEEN two known-good states.
 * The spectator view runs ~one snapshot interval behind real-time (~200ms)
 * but every single frame is a mathematically perfect lerp — zero corrections,
 * zero jitter, buttery smooth.
 *
 * This is the same technique used by Source Engine, Overwatch, and Rocket
 * League for spectator/replay rendering.
 */

interface TimedSnapshot {
  state: GameState
  time: number // performance.now() when received
}

function DinoRunnerSpectatorView({ spectatorState }: { spectatorState: GameState | null }) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const rafRef = useRef(0)
  /** Ring buffer of recent snapshots (oldest first). */
  const bufferRef = useRef<TimedSnapshot[]>([])
  /** Scratch state used for rendering (mutated each frame). */
  const renderStateRef = useRef<GameState | null>(null)
  const [displayScore, setDisplayScore] = useState(0)
  const lastScoreRef = useRef(0)

  // Buffer incoming snapshots
  useEffect(() => {
    if (!spectatorState) return
    const buf = bufferRef.current
    buf.push({ state: spectatorState, time: performance.now() })
    // Keep at most 10 snapshots (~2s at 200ms intervals)
    if (buf.length > 10) buf.shift()
    // Initialize render state from first snapshot
    if (!renderStateRef.current) {
      renderStateRef.current = structuredClone(spectatorState)
    }
  }, [spectatorState])

  // 60fps render loop — pure interpolation between buffered snapshots
  useEffect(() => {
    const lerp = (a: number, b: number, t: number) => a + (b - a) * t

    /** Interpolate all positional fields between two snapshots. */
    function interpolate(out: GameState, a: GameState, b: GameState, t: number) {
      // Core numerics
      out.score = lerp(a.score, b.score, t)
      out.speed = lerp(a.speed, b.speed, t)
      out.nightTransition = lerp(a.nightTransition, b.nightTransition, t)
      out.ground.offset = lerp(a.ground.offset, b.ground.offset, t)
      out.parallax.farOffset = lerp(a.parallax.farOffset, b.parallax.farOffset, t)
      out.parallax.midOffset = lerp(a.parallax.midOffset, b.parallax.midOffset, t)
      out.parallax.nearOffset = lerp(a.parallax.nearOffset, b.parallax.nearOffset, t)

      // Dino
      out.dino.y = lerp(a.dino.y, b.dino.y, t)
      out.dino.vy = lerp(a.dino.vy, b.dino.vy, t)
      out.dino.frame = lerp(a.dino.frame, b.dino.frame, t)
      out.dino.ducking = t < 0.5 ? a.dino.ducking : b.dino.ducking
      out.dino.dead = b.dino.dead

      // Obstacles — match by nearest-x to avoid zipping artifacts.
      // Objects only move left, so if B[i].x >> A[i].x it's a new object
      // that replaced one that scrolled off — snap it, don't lerp.
      // Build a consumed-set so each A obstacle matches at most once.
      const usedA = new Set<number>()
      out.obstacles.length = b.obstacles.length
      for (let bi = 0; bi < b.obstacles.length; bi++) {
        const bObs = b.obstacles[bi]
        // Find closest A obstacle of the same type within reasonable range
        let bestAi = -1, bestDist = 80 // max 80px drift between snapshots
        for (let ai = 0; ai < a.obstacles.length; ai++) {
          if (usedA.has(ai)) continue
          if (a.obstacles[ai].type !== bObs.type) continue
          const dx = Math.abs(a.obstacles[ai].x - bObs.x)
          if (dx < bestDist) { bestDist = dx; bestAi = ai }
        }
        if (!out.obstacles[bi]) out.obstacles[bi] = { ...bObs }
        if (bestAi >= 0) {
          // Matched — interpolate smoothly
          usedA.add(bestAi)
          out.obstacles[bi].x = lerp(a.obstacles[bestAi].x, bObs.x, t)
          out.obstacles[bi].y = lerp(a.obstacles[bestAi].y, bObs.y, t)
          out.obstacles[bi].frame = lerp(a.obstacles[bestAi].frame, bObs.frame, t)
        } else {
          // New obstacle (just appeared on right) — snap directly
          out.obstacles[bi].x = bObs.x
          out.obstacles[bi].y = bObs.y
          out.obstacles[bi].frame = bObs.frame
        }
        out.obstacles[bi].type = bObs.type
      }

      // Clouds — same nearest-match logic
      out.clouds.length = b.clouds.length
      const usedACloud = new Set<number>()
      for (let bi = 0; bi < b.clouds.length; bi++) {
        const bCloud = b.clouds[bi]
        let bestAi = -1, bestDist = 60
        for (let ai = 0; ai < a.clouds.length; ai++) {
          if (usedACloud.has(ai)) continue
          const dx = Math.abs(a.clouds[ai].x - bCloud.x)
          if (dx < bestDist) { bestDist = dx; bestAi = ai }
        }
        if (!out.clouds[bi]) out.clouds[bi] = { ...bCloud }
        if (bestAi >= 0) {
          usedACloud.add(bestAi)
          out.clouds[bi].x = lerp(a.clouds[bestAi].x, bCloud.x, t)
          out.clouds[bi].y = a.clouds[bestAi].y
          out.clouds[bi].speed = a.clouds[bestAi].speed
        } else {
          out.clouds[bi].x = bCloud.x
          out.clouds[bi].y = bCloud.y
          out.clouds[bi].speed = bCloud.speed
        }
      }

      // Non-positional: snap to the later snapshot
      out.phase = b.phase
      out.nightMode = b.nightMode
      out.milestoneFlash = b.milestoneFlash
      out.frameCount = Math.round(lerp(a.frameCount, b.frameCount, t))
      out.weather.type = b.weather.type
      out.weather.intensity = lerp(a.weather.intensity, b.weather.intensity, t)
      out.weather.lightning = b.weather.lightning
      out.weather.windStrength = lerp(a.weather.windStrength, b.weather.windStrength, t)
      out.parallax.biomeIndex = b.parallax.biomeIndex
      out.parallax.prevBiomeIndex = b.parallax.prevBiomeIndex
      out.parallax.transitionProgress = lerp(a.parallax.transitionProgress, b.parallax.transitionProgress, t)

      // Cosmetic (particles, stars, popups): use later snapshot wholesale
      out.weather.particles = b.weather.particles
      out.weather.stormClouds = b.weather.stormClouds
      out.weather.impacts = b.weather.impacts
      out.stars = b.stars
      out.scorePopups = b.scorePopups
      out.ground.particles = b.ground.particles
    }

    const loop = (_now: number) => {
      const buf = bufferRef.current
      const out = renderStateRef.current

      if (out && buf.length >= 2 && canvasRef.current) {
        // Render time = now minus one snapshot interval (adaptive buffer delay).
        // This ensures we almost always have two snapshots bracketing renderTime.
        const latestTime = buf[buf.length - 1].time
        const prevTime = buf[buf.length - 2].time
        const interval = latestTime - prevTime
        const renderTime = performance.now() - Math.max(interval, 50)

        // Find the two snapshots that bracket renderTime
        let aIdx = 0
        for (let i = buf.length - 2; i >= 0; i--) {
          if (buf[i].time <= renderTime) { aIdx = i; break }
        }
        const bIdx = Math.min(aIdx + 1, buf.length - 1)

        const a = buf[aIdx]
        const b = buf[bIdx]
        const span = b.time - a.time
        // t goes 0→1 between snapshot A and snapshot B
        const t = span > 0 ? Math.max(0, Math.min((renderTime - a.time) / span, 1)) : 1

        interpolate(out, a.state, b.state, t)

        const ctx = canvasRef.current.getContext('2d')
        if (ctx) renderDinoState(ctx, out)

        if (out.frameCount % 5 === 0) {
          const s = Math.floor(out.score)
          if (s !== lastScoreRef.current) {
            lastScoreRef.current = s
            setDisplayScore(s)
          }
        }
      } else if (out && buf.length === 1 && canvasRef.current) {
        // Only one snapshot so far — render it directly
        const snap = buf[0].state
        Object.assign(out, snap)
        const ctx = canvasRef.current.getContext('2d')
        if (ctx) renderDinoState(ctx, out)
        const s = Math.floor(out.score)
        if (s !== lastScoreRef.current) {
          lastScoreRef.current = s
          setDisplayScore(s)
        }
      }

      rafRef.current = requestAnimationFrame(loop)
    }
    rafRef.current = requestAnimationFrame(loop)
    return () => cancelAnimationFrame(rafRef.current)
  }, [])

  if (!spectatorState) {
    return (
      <div className="flex flex-col items-center justify-center py-16 text-slate-400">
        <Eye className="w-8 h-8 mb-2 animate-pulse" />
        <span className="text-sm">Waiting for opponent's game data...</span>
      </div>
    )
  }

  return (
    <div className="flex flex-col items-center">
      <canvas
        ref={canvasRef}
        width={CANVAS_WIDTH}
        height={CANVAS_HEIGHT}
        className="border border-indigo-500/30 rounded-lg"
        style={{ imageRendering: 'pixelated', maxWidth: '100%' }}
      />
      <div className="mt-2 text-xs text-indigo-300/70">
        Score: {String(displayScore).padStart(5, '0')}
      </div>
    </div>
  )
}

function DinoRunnerRaceWrapper({ roomId, roomConfig, onLeave, playerNames }: { roomId: string; roomConfig: RoomConfig; onLeave?: () => void; playerNames?: Record<number, string> }) {
  const raceType = (roomConfig.race_type as 'survival' | 'best_score') || 'survival'
  const {
    opponentStatus, raceResult, localScore, localFinished, opponentLevelUp,
    opponentDisconnected, reconnectCountdown, selfDisconnected,
    throttledBroadcast, reportFinish, reportScore, spectatorState, leaveRoom,
    spectatablePlayers, spectateTarget, spectateNext, spectatePrev,
    gameStarted, countdownValue, gameSeed, localReady, sendReady,
  } = useRaceMode(roomId, raceType, { syncStart: true })
  const finishedRef = useRef(false)

  // Seed the shared PRNG when multiplayer seed arrives.
  // We track which seed is currently installed so we can re-key the game
  // component — forcing a fresh createGame() with the seeded RNG active.
  const installedSeedRef = useRef<number | null>(null)
  if (gameSeed != null && installedSeedRef.current !== gameSeed) {
    setGameRngStreams({
      obstacle: createSeededRandom(gameSeed),
      weather: createSeededRandom(gameSeed + 1),
      cosmetic: createSeededRandom(gameSeed + 2),
    })
    installedSeedRef.current = gameSeed
  }
  // Clean up on unmount
  useEffect(() => {
    return () => resetGameRng()
  }, [])

  const handleGameEnd = useCallback((score: number) => {
    if (finishedRef.current) return
    finishedRef.current = true
    reportFinish('loss', score)
    reportScore(score)
  }, [reportFinish, reportScore])

  // Cap large arrays to stay under WebSocket size limits while keeping full visual fidelity.
  const slimBroadcast = useCallback((state: object, intervalMs?: number) => {
    const s = state as GameState
    const slim = {
      ...s,
      weather: {
        ...s.weather,
        particles: s.weather.particles.slice(0, 50),
        impacts: s.weather.impacts.slice(0, 10),
        stormClouds: s.weather.stormClouds.slice(0, 5),
      },
      ground: { offset: s.ground.offset, particles: s.ground.particles.slice(0, 40) },
      stars: s.stars.slice(0, 25),
      scorePopups: s.scorePopups.slice(0, 5),
      nextObstacleDistance: 0,
      nextWeatherCheck: 0,
      rhythmQueue: [],
    }
    throttledBroadcast(slim, intervalMs)
  }, [throttledBroadcast])

  // Show spectator view when local player is dead and race isn't decided yet
  const showSpectator = localFinished && !raceResult && spectatablePlayers.length > 0

  return (
    <div className="relative">
      <RaceOverlay
        raceResult={raceResult}
        localScore={localScore}
        opponentScore={opponentStatus.score}
        opponentFinished={opponentStatus.finished}
        opponentLevelUp={opponentLevelUp}
        opponentDisconnected={opponentDisconnected}
        reconnectCountdown={reconnectCountdown}
        selfDisconnected={selfDisconnected}
        onDismiss={onLeave}
        localFinished={localFinished}
        spectatablePlayers={spectatablePlayers}
        spectateTarget={spectateTarget}
        playerNames={playerNames}
        onSpectatePrev={spectatePrev}
        onSpectateNext={spectateNext}
        onLeaveGame={leaveRoom}
        onBackToLobby={onLeave}
      />
      {!gameStarted && (
        <CountdownOverlay countdownValue={countdownValue} localReady={localReady} onReady={sendReady} onLeave={leaveRoom} onBackToLobby={onLeave} />
      )}
      {showSpectator && (
        <DinoRunnerSpectatorView spectatorState={spectatorState as GameState | null} />
      )}
      <div style={showSpectator ? { display: 'none' } : undefined}>
        <DinoRunnerSinglePlayer key={gameSeed ?? 'no-seed'} onGameEnd={handleGameEnd} onStateChange={slimBroadcast} isMultiplayer inputBlocked={!gameStarted} autoStart={gameStarted} />
      </div>
    </div>
  )
}

export default function DinoRunner() {
  return (
    <MultiplayerWrapper
      config={{
        gameId: 'dino-runner',
        gameName: 'Dino Runner',
        modes: ['survival', 'best_score'],
        maxPlayers: 2,
        modeDescriptions: { survival: 'Last dino standing wins', best_score: 'Highest score wins' },
      }}
      renderSinglePlayer={() => <DinoRunnerSinglePlayer />}
      renderMultiplayer={(roomId, _players, playerNames, _mode, roomConfig, onLeave) => (
        <DinoRunnerRaceWrapper roomId={roomId} roomConfig={roomConfig} onLeave={onLeave} playerNames={playerNames} />
      )}
    />
  )
}
