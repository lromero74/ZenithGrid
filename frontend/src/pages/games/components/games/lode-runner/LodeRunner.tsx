/**
 * Lode Runner — canvas-based puzzle-platformer.
 *
 * Features: keyboard + mobile d-pad controls, 150 classic levels,
 * gold collection, brick digging, guard AI, responsive scaling.
 */

import { useState, useCallback, useRef, useEffect, useMemo} from 'react'
import { GameLayout } from '../../GameLayout'
import { GameOverModal } from '../../GameOverModal'
import { useGameScores } from '../../../hooks/useGameScores'
import {
  loadLevel, updateGame, nextLevel,
  GAME_WIDTH, GAME_HEIGHT, CELL, TOTAL_LEVELS,
  type GameState, type Input,
} from 'shared-games/engines/lode-runner'
import { useGameState } from '../../../hooks/useGameState'
import type { GameStatus } from '../../../types'
import { useGameMusic } from '../../../audio/useGameMusic'
import { getSongForGame } from '../../../audio/songRegistry'
import { MusicToggle } from '../../MusicToggle'
import { useGameSFX } from '../../../audio/useGameSFX'
import { HelpCircle, Eye } from 'lucide-react'
import { MultiplayerWrapper } from '../../multiplayer/MultiplayerWrapper'
import { RaceOverlay } from '../../multiplayer/RaceOverlay'
import { useRaceMode } from '../../multiplayer/useRaceMode'
import { LodeRunnerHelp } from './LodeRunnerHelp'
import {
  drawBackground, drawTiles, drawGold, drawGuard, drawPlayer, drawHUD, renderLodeRunnerState,
} from './lodeRunnerRender'

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------

const emptyInput: Input = {
  left: false, right: false, up: false, down: false,
  digLeft: false, digRight: false,
}

function LodeRunnerSinglePlayer({ onGameEnd, onStateChange, isMultiplayer }: { onGameEnd?: (result: 'win' | 'loss' | 'draw', score?: number) => void; onStateChange?: (state: object, intervalMs?: number) => void; isMultiplayer?: boolean } = {}) {
  const { getHighScore, saveScore } = useGameScores()
  const bestScore = getHighScore('lode-runner') ?? 0
  const { load: loadSaved, save: saveState, clear: clearSaved } = useGameState<GameState>('lode-runner')

  // Music
  const song = useMemo(() => getSongForGame('lode-runner'), [])
  const music = useGameMusic(song)
  const sfx = useGameSFX('lode-runner')

  const [gameStatus, setGameStatus] = useState<GameStatus>('idle')
  const [score, setScore] = useState(0)
  const [level, setLevel] = useState(1)
  const [lives, setLives] = useState(3)
  const [showHelp, setShowHelp] = useState(false)

  const canvasRef = useRef<HTMLCanvasElement>(null)
  const containerRef = useRef<HTMLDivElement>(null)
  const scaleRef = useRef(1)

  const gsRef = useRef<GameState>(loadLevel(1))
  const gameStatusRef = useRef<GameStatus>('idle')
  const animFrameRef = useRef(0)
  const lastTimeRef = useRef(0)

  // Input tracking
  const keysRef = useRef<Set<string>>(new Set())
  // Track single-press dig actions (consumed once per press)
  const digLeftPressedRef = useRef(false)
  const digRightPressedRef = useRef(false)
  // Mobile d-pad input
  const mobileInputRef = useRef<Input>({ ...emptyInput })

  // -------------------------------------------------------------------------
  // Draw
  // -------------------------------------------------------------------------

  const draw = useCallback(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const ctx = canvas.getContext('2d')
    if (!ctx) return

    const scale = scaleRef.current
    canvas.width = Math.floor(GAME_WIDTH * scale)
    canvas.height = Math.floor(GAME_HEIGHT * scale)

    ctx.save()
    ctx.scale(scale, scale)

    const gs = gsRef.current

    drawBackground(ctx)
    drawTiles(ctx, gs)
    drawGold(ctx, gs)

    // Draw guards
    for (const g of gs.guards) {
      drawGuard(ctx, g, gs.animTime)
    }

    // Draw player
    drawPlayer(ctx, gs.player, gs.animTime)

    // Draw dig projectiles (A11)
    for (const dp of gs.digProjectiles) {
      const alpha = dp.timer / 0.25
      ctx.save()
      ctx.globalAlpha = alpha
      ctx.strokeStyle = '#fbbf24'
      ctx.lineWidth = 2
      // Line from player hand down to target brick
      const px = gs.player.x + (dp.fromLeft ? -6 : 6)
      const py = gs.player.y + 4
      const tx = dp.col * CELL + CELL / 2
      const ty = dp.row * CELL
      ctx.beginPath()
      ctx.moveTo(px, py)
      ctx.lineTo(tx, ty)
      ctx.stroke()
      ctx.restore()
    }

    // HUD
    drawHUD(ctx, gs)

    ctx.restore()
  }, [])

  // -------------------------------------------------------------------------
  // Game loop
  // -------------------------------------------------------------------------

  const tick = useCallback((timestamp: number) => {
    if (gameStatusRef.current !== 'playing') return

    const dt = Math.min((timestamp - lastTimeRef.current) / 1000, 0.05)
    lastTimeRef.current = timestamp

    // Build input from keyboard + mobile
    const keys = keysRef.current
    const mobile = mobileInputRef.current
    const input: Input = {
      left: keys.has('ArrowLeft') || keys.has('a') || keys.has('A') || mobile.left,
      right: keys.has('ArrowRight') || keys.has('d') || keys.has('D') || mobile.right,
      up: keys.has('ArrowUp') || keys.has('w') || keys.has('W') || mobile.up,
      down: keys.has('ArrowDown') || keys.has('s') || keys.has('S') || mobile.down,
      digLeft: digLeftPressedRef.current || mobile.digLeft,
      digRight: digRightPressedRef.current || mobile.digRight,
    }
    // Consume dig presses only when player is aligned and grounded —
    // otherwise the press is lost before the engine can process it
    const pl = gsRef.current.player
    const cx = pl.col * CELL + CELL / 2
    const cy = pl.row * CELL + CELL / 2
    const aligned = Math.abs(pl.x - cx) <= 2 && Math.abs(pl.y - cy) <= 2
    if (aligned && !pl.falling) {
      digLeftPressedRef.current = false
      digRightPressedRef.current = false
    }

    const prevScore = gsRef.current.score
    const prevPlayerAlive = gsRef.current.player.alive
    const gs = updateGame(gsRef.current, dt, input)
    gsRef.current = gs

    // Detect gold collection (score increased)
    if (gs.score > prevScore) {
      sfx.play('collect')
    }

    // Detect dig action
    if (input.digLeft || input.digRight) {
      sfx.play('dig')
    }

    // Detect player death
    if (prevPlayerAlive && !gs.player.alive) {
      sfx.play('die')
    }

    // Sync React state
    setScore(gs.score)
    setLevel(gs.level)
    setLives(gs.lives)

    // Check game over
    if (gs.gameOver) {
      gameStatusRef.current = 'lost'
      setGameStatus('lost')
      saveScore('lode-runner', gs.score)
      clearSaved()
      onGameEnd?.('loss', gs.level)
      draw()
      return
    }

    // Check level complete
    if (gs.levelComplete) {
      sfx.play('level')
      const next = nextLevel(gs)
      gsRef.current = next
      if (next.won) {
        gameStatusRef.current = 'won'
        setGameStatus('won')
        saveScore('lode-runner', next.score)
        clearSaved()
        onGameEnd?.('win', next.level)
        draw()
        return
      }
      setLevel(next.level)
      onGameEnd?.('win', next.level)
    }

    // Auto-save game state (skip if player is dead — next frame handles respawn)
    if (gs.player.alive) saveState(gs)

    draw()
    onStateChange?.(gsRef.current, 200)
    animFrameRef.current = requestAnimationFrame(tick)
  }, [draw, saveScore, saveState, clearSaved, onStateChange, sfx, onGameEnd])

  // -------------------------------------------------------------------------
  // Start / restart
  // -------------------------------------------------------------------------

  const startGame = useCallback(() => {
    clearSaved()
    gsRef.current = loadLevel(1)
    setScore(0)
    setLevel(1)
    setLives(3)
    keysRef.current.clear()
    digLeftPressedRef.current = false
    digRightPressedRef.current = false
    mobileInputRef.current = { ...emptyInput }

    gameStatusRef.current = 'playing'
    setGameStatus('playing')
    music.init()
    sfx.init()
    music.start()
    lastTimeRef.current = performance.now()
    draw()
    animFrameRef.current = requestAnimationFrame(tick)
  }, [draw, tick, clearSaved, music, sfx])

  // -------------------------------------------------------------------------
  // Keyboard controls
  // -------------------------------------------------------------------------

  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      const gameKeys = [
        'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight',
        'w', 'a', 's', 'd', 'W', 'A', 'S', 'D',
        'q', 'Q', 'z', 'Z', 'e', 'E', 'x', 'X',
      ]
      if (gameKeys.includes(e.key)) {
        e.preventDefault()
        keysRef.current.add(e.key)
      }

      // Dig actions — single press
      if ((e.key === 'q' || e.key === 'Q' || e.key === 'z' || e.key === 'Z') && !e.repeat) {
        digLeftPressedRef.current = true
      }
      if ((e.key === 'e' || e.key === 'E' || e.key === 'x' || e.key === 'X') && !e.repeat) {
        digRightPressedRef.current = true
      }
    }
    const handleKeyUp = (e: KeyboardEvent) => {
      keysRef.current.delete(e.key)
    }
    document.addEventListener('keydown', handleKeyDown)
    document.addEventListener('keyup', handleKeyUp)
    return () => {
      document.removeEventListener('keydown', handleKeyDown)
      document.removeEventListener('keyup', handleKeyUp)
    }
  }, [])

  // -------------------------------------------------------------------------
  // Responsive scaling
  // -------------------------------------------------------------------------

  useEffect(() => {
    const container = containerRef.current
    if (!container) return
    const updateScale = () => {
      const w = container.clientWidth
      const availableHeight = window.innerHeight - 320
      scaleRef.current = Math.min(1, w / GAME_WIDTH, availableHeight / GAME_HEIGHT)
      draw()
    }
    updateScale()
    const observer = new ResizeObserver(updateScale)
    observer.observe(container)
    return () => observer.disconnect()
  }, [draw])

  // Load saved state on mount
  useEffect(() => {
    const saved = loadSaved()
    if (saved && !saved.gameOver && !saved.won
        && Array.isArray(saved.grid)
        && Array.isArray(saved.guards)
        && Array.isArray(saved.dugBricks)
        && Array.isArray(saved.digProjectiles)
        && Array.isArray(saved.goldMap)
        && saved.player
        && typeof saved.animTime === 'number'
        && Number.isFinite(saved.animTime)) {
      gsRef.current = saved
      setScore(saved.score)
      setLevel(saved.level)
      setLives(saved.lives)
      gameStatusRef.current = 'playing'
      setGameStatus('playing')
      lastTimeRef.current = performance.now()
      draw()
      animFrameRef.current = requestAnimationFrame(tick)
    } else if (saved) {
      clearSaved()  // discard corrupted/stale state
    }
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  // Initial draw
  useEffect(() => { draw() }, [draw])

  // Cleanup — save state and cancel animation
  useEffect(() => {
    return () => {
      cancelAnimationFrame(animFrameRef.current)
      if (gameStatusRef.current === 'playing') {
        saveState(gsRef.current)
      }
    }
  }, [saveState])

  // -------------------------------------------------------------------------
  // Mobile d-pad helpers
  // -------------------------------------------------------------------------

  const setMobileKey = useCallback((key: keyof Input, active: boolean) => {
    mobileInputRef.current = { ...mobileInputRef.current, [key]: active }
  }, [])

  const dpadBtn = (label: string, key: keyof Input, extraClass: string = '') => (
    <button
      className={`w-12 h-12 rounded-lg bg-slate-700/80 active:bg-slate-600
        text-slate-300 font-bold text-lg select-none touch-none ${extraClass}`}
      onPointerDown={(e) => { e.preventDefault(); setMobileKey(key, true) }}
      onPointerUp={() => setMobileKey(key, false)}
      onPointerLeave={() => setMobileKey(key, false)}
      onPointerCancel={() => setMobileKey(key, false)}
    >
      {label}
    </button>
  )

  // -------------------------------------------------------------------------
  // Controls bar
  // -------------------------------------------------------------------------

  const controls = (
    <div className="flex items-center justify-between">
      <div className="flex items-center space-x-2">
        <span className="text-xs text-slate-400">Lives:</span>
        <div className="flex space-x-1">
          {Array.from({ length: lives }).map((_, i) => (
            <span key={i} className="text-yellow-500 text-sm font-bold">@</span>
          ))}
        </div>
      </div>
      <span className="text-xs text-slate-400">
        Lvl {level}/{TOTAL_LEVELS}
      </span>
      <div className="flex items-center gap-2">
        <button
          onClick={() => setShowHelp(true)}
          className="p-1.5 rounded hover:bg-slate-700 transition-colors text-slate-400 hover:text-white"
          title="How to play"
        >
          <HelpCircle className="w-4 h-4" />
        </button>
        <MusicToggle music={music} sfx={sfx} />
        <button
          onClick={startGame}
          className="px-3 py-1 rounded text-xs font-medium bg-slate-700 text-slate-300
                     hover:bg-slate-600 transition-colors"
        >
          New Game
        </button>
      </div>
    </div>
  )

  // -------------------------------------------------------------------------
  // Render
  // -------------------------------------------------------------------------

  return (
    <GameLayout title="Lode Runner" score={score} bestScore={bestScore} controls={controls}>
      <div className="relative flex flex-col items-center space-y-3" ref={containerRef}>
        <canvas
          ref={canvasRef}
          className="rounded-lg border border-slate-700 max-w-full"
          style={{ touchAction: 'none' }}
        />

        {/* Mobile d-pad — visible on small screens */}
        {gameStatus === 'playing' && (
          <div className="flex sm:hidden items-center justify-between w-full max-w-sm px-4 gap-4">
            {/* Dig left */}
            <div className="flex flex-col items-center space-y-1">
              {dpadBtn('DL', 'digLeft', 'w-11 h-11 text-sm bg-amber-800/60 active:bg-amber-700')}
              <span className="text-[10px] text-slate-500">Dig L</span>
            </div>

            {/* D-pad cross */}
            <div className="flex flex-col items-center">
              <div className="flex justify-center">
                {dpadBtn('\u25B2', 'up')}
              </div>
              <div className="flex space-x-2">
                {dpadBtn('\u25C0', 'left')}
                <div className="w-12 h-12" /> {/* spacer */}
                {dpadBtn('\u25B6', 'right')}
              </div>
              <div className="flex justify-center">
                {dpadBtn('\u25BC', 'down')}
              </div>
            </div>

            {/* Dig right */}
            <div className="flex flex-col items-center space-y-1">
              {dpadBtn('DR', 'digRight', 'w-11 h-11 text-sm bg-amber-800/60 active:bg-amber-700')}
              <span className="text-[10px] text-slate-500">Dig R</span>
            </div>
          </div>
        )}

        {/* Idle overlay */}
        {gameStatus === 'idle' && (
          <div className="absolute inset-0 flex items-center justify-center bg-slate-900/70 rounded-lg">
            <div className="text-center">
              <button
                onClick={startGame}
                className="px-6 py-3 bg-blue-600 hover:bg-blue-500 text-white
                           rounded-lg font-semibold transition-colors"
              >
                Start Game
              </button>
              <p className="text-xs text-slate-400 mt-3">
                Collect all gold, then escape at the top!
              </p>
            </div>
          </div>
        )}

        {/* Game over */}
        {gameStatus === 'lost' && !isMultiplayer && (
          <GameOverModal
            status="lost"
            score={score}
            bestScore={bestScore}
            message={`Reached level ${level} of ${TOTAL_LEVELS}`}
            onPlayAgain={startGame}
            music={music}
            sfx={sfx}
          />
        )}

        {/* Victory */}
        {gameStatus === 'won' && (
          <GameOverModal
            status="won"
            score={score}
            bestScore={bestScore}
            message="All 10 levels completed!"
            onPlayAgain={startGame}
            music={music}
            sfx={sfx}
          />
        )}

        {/* Controls hint */}
        <p className="text-xs text-slate-500 hidden sm:block">
          Arrow keys / WASD to move. Q/Z dig left. E/X dig right.
        </p>
      </div>

      {showHelp && <LodeRunnerHelp onClose={() => setShowHelp(false)} />}
    </GameLayout>
  )
}


// ── Spectator view ───────────────────────────────────────────────────

function LodeRunnerSpectatorView({ spectatorState }: { spectatorState: GameState | null }) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const rafRef = useRef(0)
  const lastStateRef = useRef<GameState | null>(null)
  const [displayLevel, setDisplayLevel] = useState(0)
  const lastLevelRef = useRef(0)

  useEffect(() => {
    if (!spectatorState) return
    lastStateRef.current = spectatorState
    const lvl = spectatorState.level
    if (lvl !== lastLevelRef.current) {
      lastLevelRef.current = lvl
      setDisplayLevel(lvl)
    }
  }, [spectatorState])

  useEffect(() => {
    const loop = () => {
      const gs = lastStateRef.current
      const canvas = canvasRef.current
      if (gs && canvas) {
        const ctx = canvas.getContext('2d')
        if (ctx) {
          canvas.width = GAME_WIDTH
          canvas.height = GAME_HEIGHT
          renderLodeRunnerState(ctx, gs)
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
        <span className="text-sm">Waiting for opponent&apos;s game data...</span>
      </div>
    )
  }

  return (
    <div className="flex flex-col items-center">
      <canvas
        ref={canvasRef}
        width={GAME_WIDTH}
        height={GAME_HEIGHT}
        className="rounded-lg border border-slate-700 max-w-full"
      />
      <p className="text-xs text-slate-400 mt-2">Spectating — Level {displayLevel}</p>
    </div>
  )
}

// ── Race wrapper (highest level reached wins) ─────────────────────────

function LodeRunnerRaceWrapper({ roomId, difficulty: _difficulty, onLeave, playerNames }: { roomId: string; difficulty?: string; onLeave?: () => void; playerNames?: Record<number, string> }) {
  const {
    opponentStatus, raceResult, localScore, localFinished, opponentLevelUp,
    throttledBroadcast, reportScore, reportFinish, leaveRoom,
    spectatorState, spectatablePlayers, spectateTarget, spectateNext, spectatePrev,
  } = useRaceMode(roomId, 'best_score')
  const finishedRef = useRef(false)

  const handleGameEnd = useCallback((result: 'win' | 'loss' | 'draw', score?: number) => {
    const lvl = score ?? 1
    reportScore(lvl)
    if (finishedRef.current) return
    finishedRef.current = true
    reportFinish(result === 'draw' ? 'loss' : result, lvl)
  }, [reportScore, reportFinish])

  const showSpectator = localFinished && !raceResult && spectatablePlayers.length > 0

  return (
    <div className="relative">
      <RaceOverlay
        raceResult={raceResult}
        localScore={localScore}
        opponentScore={opponentStatus.score}
        opponentFinished={opponentStatus.finished}
        opponentLevelUp={opponentLevelUp}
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
      {showSpectator && (
        <LodeRunnerSpectatorView spectatorState={spectatorState as GameState | null} />
      )}
      <div style={showSpectator ? { display: 'none' } : undefined}>
        <LodeRunnerSinglePlayer onGameEnd={handleGameEnd} onStateChange={throttledBroadcast} isMultiplayer />
      </div>
    </div>
  )
}

export default function LodeRunner() {
  return (
    <MultiplayerWrapper
      config={{
        gameId: 'lode-runner',
        gameName: 'Lode Runner',
        modes: ['best_score'],
        maxPlayers: 2,
        hasDifficulty: true,
        modeDescriptions: { best_score: 'Highest level reached wins' },
      }}
      renderSinglePlayer={() => <LodeRunnerSinglePlayer />}
      renderMultiplayer={(roomId, _players, playerNames, _mode, roomConfig, onLeave) =>
        <LodeRunnerRaceWrapper roomId={roomId} difficulty={roomConfig.difficulty} onLeave={onLeave} playerNames={playerNames} />
      }
    />
  )
}
