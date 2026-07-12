/**
 * Space Invaders — canvas-based arcade game.
 *
 * Features: keyboard + pointer/touch controls, classic alien formations,
 * bunkers, UFO bonus, wave progression, high score tracking.
 */

import { useState, useCallback, useRef, useEffect, useMemo} from 'react'
import { HelpCircle, X } from 'lucide-react'
import { GameLayout } from '../../GameLayout'
import { GameOverModal } from '../../GameOverModal'
import { useGameScores } from '../../../hooks/useGameScores'
import {
  createInitialState, updateGame, firePlayerBullet, getAliveCount,
  GAME_WIDTH, GAME_HEIGHT,
  type GameState, type Player, type Alien, type Bullet,
  type BunkerBlock, type UFO,
} from './spaceInvadersEngine'
import type { GameStatus } from '../../../types'
import { useGameMusic } from '../../../audio/useGameMusic'
import { getSongForGame } from '../../../audio/songRegistry'
import { MusicToggle } from '../../MusicToggle'
import { useGameSFX } from '../../../audio/useGameSFX'
import { MultiplayerWrapper, type RoomConfig } from '../../multiplayer/MultiplayerWrapper'
import { RaceOverlay, CountdownOverlay } from '../../multiplayer/RaceOverlay'
import { useRaceMode } from '../../multiplayer/useRaceMode'

// ---------------------------------------------------------------------------
// Drawing helpers
// ---------------------------------------------------------------------------

const COLOR_PLAYER_BULLET = '#ffffff'
const COLOR_ALIEN_BULLET = '#facc15'
const COLOR_PLAYER = '#22c55e'
const COLOR_BUNKER = '#22c55e'
const COLOR_BG = '#000000'
const COLOR_HUD = '#ffffff'

type PixelSprite = number[][]

export const PLAYER_SPRITE: PixelSprite = [
  [0, 0, 0, 0, 1, 1, 0, 0, 0, 0],
  [0, 0, 0, 1, 1, 2, 1, 1, 0, 0],
  [0, 0, 1, 1, 1, 1, 1, 1, 1, 0],
  [1, 1, 1, 1, 1, 1, 1, 1, 1, 1],
  [0, 0, 0, 1, 1, 1, 1, 0, 0, 0],
]

export const UFO_SPRITE: PixelSprite = [
  [0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 0, 0],
  [0, 0, 1, 1, 2, 2, 2, 2, 1, 1, 0, 0],
  [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1],
  [0, 0, 1, 0, 0, 1, 1, 0, 0, 1, 0, 0],
  [0, 0, 0, 1, 1, 0, 0, 1, 1, 0, 0, 0],
]

export const ALIEN_SPRITES: PixelSprite[][] = [
  [
    [
      [0, 0, 0, 1, 1, 0, 0, 0, 0, 0],
      [0, 0, 1, 1, 1, 1, 0, 0, 0, 0],
      [0, 1, 1, 2, 2, 1, 1, 0, 0, 0],
      [1, 1, 0, 1, 1, 0, 1, 1, 0, 0],
      [1, 1, 1, 1, 1, 1, 1, 1, 0, 0],
      [0, 1, 0, 0, 1, 0, 0, 1, 0, 0],
      [1, 0, 1, 0, 1, 0, 1, 0, 1, 0],
      [0, 1, 0, 0, 0, 0, 0, 1, 0, 0],
    ],
    [
      [0, 0, 0, 1, 1, 0, 0, 0, 0, 0],
      [0, 1, 1, 1, 1, 1, 1, 0, 0, 0],
      [1, 1, 2, 2, 2, 2, 1, 1, 0, 0],
      [1, 1, 0, 1, 1, 0, 1, 1, 0, 0],
      [0, 1, 1, 1, 1, 1, 1, 0, 0, 0],
      [1, 0, 0, 1, 1, 0, 0, 1, 0, 0],
      [0, 1, 0, 1, 1, 0, 1, 0, 1, 0],
      [1, 0, 0, 0, 0, 0, 0, 0, 0, 0],
    ],
  ],
  [
    [
      [0, 0, 1, 1, 1, 1, 0, 0, 0, 0],
      [0, 1, 1, 2, 2, 1, 1, 0, 0, 0],
      [1, 1, 1, 1, 1, 1, 1, 1, 0, 0],
      [1, 1, 0, 1, 1, 0, 1, 1, 0, 0],
      [0, 0, 1, 1, 1, 1, 1, 0, 0, 0],
      [0, 1, 0, 0, 1, 0, 0, 1, 0, 0],
      [1, 0, 1, 0, 1, 0, 1, 0, 1, 0],
      [0, 0, 1, 0, 0, 1, 0, 0, 1, 0],
    ],
    [
      [0, 0, 1, 1, 1, 1, 0, 0, 0, 0],
      [0, 1, 1, 2, 2, 1, 1, 0, 0, 0],
      [1, 1, 1, 1, 1, 1, 1, 1, 0, 0],
      [1, 1, 0, 1, 1, 0, 1, 1, 0, 0],
      [0, 0, 1, 1, 1, 1, 1, 0, 0, 0],
      [1, 0, 0, 1, 1, 0, 0, 1, 0, 0],
      [0, 1, 0, 1, 1, 0, 1, 0, 1, 0],
      [0, 0, 1, 0, 0, 1, 0, 0, 1, 0],
    ],
  ],
  [
    [
      [0, 0, 0, 1, 1, 1, 1, 0, 0, 0],
      [0, 0, 1, 1, 2, 2, 1, 1, 0, 0],
      [0, 1, 1, 1, 1, 1, 1, 1, 1, 0],
      [1, 1, 0, 1, 1, 0, 1, 1, 0, 0],
      [0, 1, 1, 1, 1, 1, 1, 1, 0, 0],
      [0, 1, 0, 1, 1, 1, 1, 0, 1, 0],
      [1, 0, 1, 0, 1, 0, 1, 0, 1, 0],
      [0, 1, 0, 0, 1, 0, 0, 1, 0, 0],
    ],
    [
      [0, 0, 0, 1, 1, 1, 1, 0, 0, 0],
      [0, 0, 1, 1, 2, 2, 1, 1, 0, 0],
      [0, 1, 1, 1, 1, 1, 1, 1, 1, 0],
      [1, 1, 0, 1, 1, 0, 1, 1, 0, 0],
      [0, 1, 1, 1, 1, 1, 1, 1, 0, 0],
      [1, 0, 1, 1, 1, 1, 1, 0, 1, 0],
      [0, 1, 0, 1, 0, 1, 0, 1, 0, 0],
      [0, 0, 1, 0, 0, 0, 1, 0, 0, 0],
    ],
  ],
  [
    [
      [0, 0, 0, 1, 1, 1, 1, 0, 0, 0],
      [0, 1, 1, 1, 2, 2, 1, 1, 1, 0],
      [1, 1, 1, 1, 1, 1, 1, 1, 1, 1],
      [1, 1, 0, 1, 1, 0, 1, 1, 0, 0],
      [0, 1, 1, 1, 1, 1, 1, 1, 0, 0],
      [0, 1, 0, 0, 1, 0, 0, 1, 0, 0],
      [1, 0, 1, 0, 1, 0, 1, 0, 1, 0],
      [0, 0, 1, 0, 0, 1, 0, 0, 1, 0],
    ],
    [
      [0, 0, 0, 1, 1, 1, 1, 0, 0, 0],
      [0, 1, 1, 1, 2, 2, 1, 1, 1, 0],
      [1, 1, 1, 1, 1, 1, 1, 1, 1, 1],
      [1, 1, 0, 1, 1, 0, 1, 1, 0, 0],
      [0, 1, 1, 1, 1, 1, 1, 1, 0, 0],
      [1, 0, 0, 1, 1, 0, 0, 1, 0, 0],
      [0, 1, 0, 1, 0, 1, 0, 1, 0, 0],
      [0, 0, 1, 0, 0, 1, 0, 0, 1, 0],
    ],
  ],
  [
    [
      [0, 0, 0, 1, 1, 1, 1, 0, 0, 0],
      [0, 1, 1, 1, 2, 2, 1, 1, 1, 0],
      [1, 1, 1, 1, 1, 1, 1, 1, 1, 1],
      [1, 1, 0, 1, 1, 0, 1, 1, 0, 0],
      [0, 1, 1, 1, 1, 1, 1, 1, 0, 0],
      [1, 0, 1, 0, 1, 0, 1, 0, 1, 0],
      [0, 1, 0, 1, 0, 1, 0, 1, 0, 0],
      [1, 0, 0, 1, 0, 0, 1, 0, 0, 0],
    ],
    [
      [0, 0, 0, 1, 1, 1, 1, 0, 0, 0],
      [0, 1, 1, 1, 2, 2, 1, 1, 1, 0],
      [1, 1, 1, 1, 1, 1, 1, 1, 1, 1],
      [1, 1, 0, 1, 1, 0, 1, 1, 0, 0],
      [0, 1, 1, 1, 1, 1, 1, 1, 0, 0],
      [0, 1, 0, 1, 0, 1, 0, 1, 0, 0],
      [1, 0, 1, 0, 1, 0, 1, 0, 1, 0],
      [0, 0, 1, 0, 0, 1, 0, 0, 1, 0],
    ],
  ],
]

const ALIEN_PALETTES: string[][] = [
  ['#ffffff', '#67e8f9'],
  ['#67e8f9', '#3b82f6'],
  ['#67e8f9', '#3b82f6'],
  ['#22c55e', '#4ade80'],
  ['#22c55e', '#4ade80'],
]

const PLAYER_PALETTE = ['#22c55e', '#86efac']
const UFO_PALETTE = ['#ef4444', '#f87171', '#fbbf24']

function drawSpriteFrame(
  ctx: CanvasRenderingContext2D,
  frame: PixelSprite,
  x: number,
  y: number,
  scale: number,
  palette: string[],
): void {
  const px = Math.max(1, Math.round(scale))
  for (let row = 0; row < frame.length; row++) {
    for (let col = 0; col < frame[row].length; col++) {
      const color = frame[row][col]
      if (color === 0) continue
      ctx.fillStyle = palette[color - 1] ?? palette[0]
      ctx.fillRect(x + col * px, y + row * px, px, px)
    }
  }
}

function drawPlayer(ctx: CanvasRenderingContext2D, p: Player) {
  drawSpriteFrame(ctx, PLAYER_SPRITE, p.x, p.y, 4, PLAYER_PALETTE)
}

function drawAlien(ctx: CanvasRenderingContext2D, a: Alien) {
  if (!a.alive) return
  drawSpriteFrame(ctx, ALIEN_SPRITES[a.type][a.frame], a.x, a.y, 3, ALIEN_PALETTES[a.type])
}

function drawBullet(
  ctx: CanvasRenderingContext2D,
  b: Bullet,
  isAlien: boolean,
) {
  ctx.save()
  if (isAlien) {
    // Zigzag lightning bolt pattern
    ctx.strokeStyle = COLOR_ALIEN_BULLET
    ctx.lineWidth = 2
    ctx.beginPath()
    ctx.moveTo(b.x + b.width / 2, b.y)
    ctx.lineTo(b.x + b.width, b.y + b.height * 0.33)
    ctx.lineTo(b.x, b.y + b.height * 0.66)
    ctx.lineTo(b.x + b.width / 2, b.y + b.height)
    ctx.stroke()
  } else {
    ctx.fillStyle = COLOR_PLAYER_BULLET
    ctx.fillRect(b.x, b.y, b.width, b.height)
  }
  ctx.restore()
}

function drawBunkerBlocks(
  ctx: CanvasRenderingContext2D,
  bunkers: BunkerBlock[][],
) {
  ctx.save()
  ctx.fillStyle = COLOR_BUNKER
  for (const bunker of bunkers) {
    for (const bl of bunker) {
      if (bl.alive) {
        ctx.fillRect(bl.x, bl.y, bl.width, bl.height)
      }
    }
  }
  ctx.restore()
}

function drawUFO(ctx: CanvasRenderingContext2D, ufo: UFO) {
  if (!ufo.alive) return
  drawSpriteFrame(ctx, UFO_SPRITE, ufo.x, ufo.y, 3, UFO_PALETTE)
}

function drawPlayerLifeIcon(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
) {
  drawSpriteFrame(ctx, PLAYER_SPRITE, x, y + 1, 2, PLAYER_PALETTE)
}

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------

// ── Help modal ──────────────────────────────────────────────────────
function SpaceInvadersHelp({ onClose }: { onClose: () => void }) {
  const Sec = ({ title, children }: { title: string; children: React.ReactNode }) => (
    <div className="mb-4"><h3 className="text-sm font-semibold text-slate-200 mb-1">{title}</h3><div className="text-xs leading-relaxed text-slate-400">{children}</div></div>
  )
  const Li = ({ children }: { children: React.ReactNode }) => (
    <li className="flex gap-1.5 text-xs"><span className="text-slate-600 mt-0.5">&bull;</span><span>{children}</span></li>
  )
  const B = ({ children }: { children: React.ReactNode }) => <span className="text-white font-medium">{children}</span>

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/70" onClick={onClose}>
      <div className="relative w-full max-w-lg max-h-[85vh] overflow-y-auto bg-slate-900 border border-slate-700 rounded-xl shadow-2xl p-5 sm:p-6" onClick={e => e.stopPropagation()}>
        <button onClick={onClose} className="absolute top-3 right-3 text-slate-400 hover:text-white"><X className="w-5 h-5" /></button>
        <h2 className="text-lg font-bold text-white mb-4">How to Play Space Invaders</h2>

        <Sec title="Goal">
          <p>Destroy all waves of alien invaders before they reach the bottom. Survive as long as possible and rack up points.</p>
        </Sec>

        <Sec title="Aliens">
          <ul className="space-y-1">
            <Li>5 rows of 11 aliens march across the screen and step down when they reach an edge.</Li>
            <Li><B>Top row</B> — 30 points each (small aliens).</Li>
            <Li><B>Middle rows</B> — 20 points each.</Li>
            <Li><B>Bottom rows</B> — 10 points each.</Li>
            <Li>Aliens speed up as fewer remain.</Li>
          </ul>
        </Sec>

        <Sec title="UFO">
          <p>A <B>mystery UFO</B> flies across the top periodically, worth 50–300 bonus points. Shoot it for a big score boost!</p>
        </Sec>

        <Sec title="Shields">
          <p>Four shields protect you from alien fire. Both your bullets and alien bullets erode them over time.</p>
        </Sec>

        <Sec title="Lives & Waves">
          <ul className="space-y-1">
            <Li>You start with <B>3 lives</B>. Getting hit costs one life.</Li>
            <Li>Clear all aliens to advance to the next <B>wave</B> (aliens start lower and faster).</Li>
            <Li>Game over if aliens reach your position or you lose all lives.</Li>
          </ul>
        </Sec>

        <Sec title="Controls">
          <ul className="space-y-1">
            <Li><B>Arrow keys / A, D</B> — Move left and right.</Li>
            <Li><B>Space</B> — Fire (one bullet at a time).</Li>
            <Li><B>Touch/drag</B> — Move on mobile; tap to shoot.</Li>
          </ul>
        </Sec>

        <Sec title="Strategy Tips">
          <ul className="space-y-1">
            <Li>Pick off aliens from the edges to slow their descent.</Li>
            <Li>Target top-row aliens for more points when safe.</Li>
            <Li>Use shields strategically — they won't last forever.</Li>
            <Li>Watch for the UFO — it's worth big points but easy to miss.</Li>
          </ul>
        </Sec>
      </div>
    </div>
  )
}

function SpaceInvadersSinglePlayer({ onGameEnd, onStateChange: _onStateChange, isMultiplayer, inputBlocked, autoStart }: { onGameEnd?: (result: 'win' | 'loss' | 'draw', score?: number) => void; onStateChange?: (state: object, intervalMs?: number) => void; isMultiplayer?: boolean; inputBlocked?: boolean; autoStart?: boolean } = {}) {
  // Music
  const song = useMemo(() => getSongForGame('space-invaders'), [])
  const music = useGameMusic(song)
  const sfx = useGameSFX('space-invaders')

  const [showHelp, setShowHelp] = useState(false)
  const [gameStatus, setGameStatus] = useState<GameStatus>('idle')
  const [score, setScore] = useState(0)
  const [lives, setLives] = useState(3)
  const [wave, setWave] = useState(1)
  const { getHighScore, saveScore } = useGameScores()
  const bestScore = getHighScore('space-invaders') ?? 0

  const canvasRef = useRef<HTMLCanvasElement>(null)
  const containerRef = useRef<HTMLDivElement>(null)
  const stateRef = useRef<GameState>(createInitialState())
  const gameStatusRef = useRef<GameStatus>('idle')
  const animFrameRef = useRef<number>(0)
  const lastTimeRef = useRef<number>(0)
  const scaleRef = useRef(1)

  // Input blocking for sync-start multiplayer
  const inputBlockedRef = useRef(!!inputBlocked)
  inputBlockedRef.current = !!inputBlocked

  // Key tracking for continuous movement
  const keysRef = useRef<Set<string>>(new Set())
  // Pointer tracking for mobile
  const pointerActiveRef = useRef(false)
  const pointerXRef = useRef(GAME_WIDTH / 2)
  const autoFireIntervalRef = useRef<ReturnType<typeof setInterval> | null>(null)
  // Invulnerability after death
  const invulnTimerRef = useRef(0)
  // Track last score for carry-over between waves
  const carryScoreRef = useRef(0)

  // -----------------------------------------------------------------------
  // Draw
  // -----------------------------------------------------------------------
  const draw = useCallback(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const ctx = canvas.getContext('2d')
    if (!ctx) return

    const scale = scaleRef.current
    const w = Math.floor(GAME_WIDTH * scale)
    const h = Math.floor(GAME_HEIGHT * scale)
    canvas.width = w
    canvas.height = h

    ctx.save()
    ctx.scale(scale, scale)

    // Background
    ctx.fillStyle = COLOR_BG
    ctx.fillRect(0, 0, GAME_WIDTH, GAME_HEIGHT)

    const gs = stateRef.current

    // HUD: Score + Lives + Wave (top bar)
    ctx.fillStyle = COLOR_HUD
    ctx.font = 'bold 14px monospace'
    ctx.textAlign = 'left'
    ctx.textBaseline = 'top'
    ctx.fillText(`SCORE ${gs.score}`, 8, 6)

    ctx.textAlign = 'center'
    ctx.fillText(`WAVE ${gs.wave}`, GAME_WIDTH / 2, 6)

    // Lives as ship icons on right
    ctx.textAlign = 'right'
    ctx.fillText(`${gs.lives}`, GAME_WIDTH - 8, 6)
    for (let i = 0; i < gs.lives - 1; i++) {
      drawPlayerLifeIcon(ctx, GAME_WIDTH - 32 - i * 22, 4)
    }

    // Separator line below HUD
    ctx.strokeStyle = '#22c55e33'
    ctx.lineWidth = 1
    ctx.beginPath()
    ctx.moveTo(0, 26)
    ctx.lineTo(GAME_WIDTH, 26)
    ctx.stroke()

    // Bottom line (above which aliens must not pass in the classic game)
    ctx.strokeStyle = '#22c55e33'
    ctx.beginPath()
    ctx.moveTo(0, GAME_HEIGHT - 20)
    ctx.lineTo(GAME_WIDTH, GAME_HEIGHT - 20)
    ctx.stroke()

    // UFO
    if (gs.ufo) drawUFO(ctx, gs.ufo)

    // Aliens
    for (const a of gs.aliens) {
      drawAlien(ctx, a)
    }

    // Bunkers
    drawBunkerBlocks(ctx, gs.bunkers)

    // Player (blink if invulnerable)
    const showPlayer = invulnTimerRef.current <= 0
      || Math.floor(invulnTimerRef.current * 10) % 2 === 0
    if (showPlayer) {
      drawPlayer(ctx, gs.player)
    }

    // Player bullets
    for (const b of gs.playerBullets) {
      drawBullet(ctx, b, false)
    }

    // Alien bullets
    for (const b of gs.alienBullets) {
      drawBullet(ctx, b, true)
    }

    ctx.restore()
  }, [])

  // -----------------------------------------------------------------------
  // Game loop
  // -----------------------------------------------------------------------
  const tick = useCallback((timestamp: number) => {
    if (gameStatusRef.current !== 'playing') return

    const dt = Math.min((timestamp - lastTimeRef.current) / 1000, 0.05)
    lastTimeRef.current = timestamp

    // Determine player movement direction from held keys or pointer (suppressed when input blocked)
    let playerDx = 0
    if (!inputBlockedRef.current) {
      if (pointerActiveRef.current) {
        // Move toward pointer X
        const gs = stateRef.current
        const targetX = pointerXRef.current - gs.player.width / 2
        const diff = targetX - gs.player.x
        if (Math.abs(diff) > 2) {
          playerDx = diff > 0 ? 1 : -1
        }
      } else {
        if (keysRef.current.has('ArrowLeft') || keysRef.current.has('a') || keysRef.current.has('A')) {
          playerDx -= 1
        }
        if (keysRef.current.has('ArrowRight') || keysRef.current.has('d') || keysRef.current.has('D')) {
          playerDx += 1
        }
      }
    }

    // Invulnerability countdown
    if (invulnTimerRef.current > 0) {
      invulnTimerRef.current -= dt
    }

    // Store pre-update lives and score to detect events
    const prevLives = stateRef.current.lives
    const prevScore = stateRef.current.score

    // Update game state
    let nextState = updateGame(stateRef.current, dt, playerDx)

    // Detect alien hit (score increased)
    if (nextState.score > prevScore) {
      sfx.play('hit')
    }

    // Detect if player just lost a life
    if (nextState.lives < prevLives && !nextState.gameOver) {
      sfx.play('die')
      invulnTimerRef.current = 2.0 // 2 seconds invulnerability
    }

    // Carry over score from previous waves
    if (nextState.score === 0 && carryScoreRef.current > 0) {
      nextState = { ...nextState, score: carryScoreRef.current }
    }

    stateRef.current = nextState

    // Sync React state
    setScore(nextState.score)
    setLives(nextState.lives)

    // Check wave clear
    if (getAliveCount(nextState.aliens) === 0 && !nextState.gameOver) {
      const nextWave = nextState.wave + 1
      carryScoreRef.current = nextState.score
      const fresh = createInitialState(nextWave)
      stateRef.current = {
        ...fresh,
        score: nextState.score,
        lives: nextState.lives,
      }
      setWave(nextWave)
      draw()
      animFrameRef.current = requestAnimationFrame(tick)
      return
    }

    // Check game over
    if (nextState.gameOver) {
      gameStatusRef.current = 'lost'
      setGameStatus('lost')
      saveScore('space-invaders', nextState.score)
      sfx.play('die')
      onGameEnd?.('loss', nextState.score)
      draw()
      return
    }

    draw()
    animFrameRef.current = requestAnimationFrame(tick)
  }, [draw, saveScore, sfx, onGameEnd])

  // -----------------------------------------------------------------------
  // Start / restart
  // -----------------------------------------------------------------------
  const startGame = useCallback(() => {
    const initial = createInitialState(1)
    stateRef.current = initial
    carryScoreRef.current = 0
    invulnTimerRef.current = 0
    keysRef.current.clear()
    pointerActiveRef.current = false

    setScore(0)
    setLives(3)
    setWave(1)
    gameStatusRef.current = 'playing'
    setGameStatus('playing')
    music.init()
    sfx.init()
    music.start()

    lastTimeRef.current = performance.now()
    draw()
    animFrameRef.current = requestAnimationFrame(tick)
  }, [draw, tick, music, sfx])

  // Auto-start when countdown finishes (multiplayer sync-start)
  useEffect(() => {
    if (autoStart && gameStatusRef.current === 'idle') {
      startGame()
    }
  }, [autoStart, startGame])

  // -----------------------------------------------------------------------
  // Keyboard controls
  // -----------------------------------------------------------------------
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      const movementKeys = [
        'ArrowLeft', 'ArrowRight', 'a', 'A', 'd', 'D', ' ',
      ]
      if (movementKeys.includes(e.key)) {
        e.preventDefault()
      }
      if (inputBlockedRef.current) return

      keysRef.current.add(e.key)

      if (e.key === ' ' && gameStatusRef.current === 'playing') {
        sfx.play('fire')
        stateRef.current = firePlayerBullet(stateRef.current)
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
  }, [sfx])

  // -----------------------------------------------------------------------
  // Pointer/touch controls
  // -----------------------------------------------------------------------
  const handlePointerDown = useCallback((e: React.PointerEvent<HTMLCanvasElement>) => {
    e.preventDefault()
    if (inputBlockedRef.current) return
    if (gameStatusRef.current !== 'playing') return

    const canvas = canvasRef.current
    if (!canvas) return
    const rect = canvas.getBoundingClientRect()
    const scale = scaleRef.current
    const gameX = (e.clientX - rect.left) / scale

    pointerActiveRef.current = true
    pointerXRef.current = Math.max(0, Math.min(GAME_WIDTH, gameX))

    // Fire immediately
    sfx.play('fire')
    stateRef.current = firePlayerBullet(stateRef.current)

    // Start auto-fire interval
    if (autoFireIntervalRef.current) clearInterval(autoFireIntervalRef.current)
    autoFireIntervalRef.current = setInterval(() => {
      if (gameStatusRef.current === 'playing') {
        sfx.play('fire')
        stateRef.current = firePlayerBullet(stateRef.current)
      }
    }, 250)
  }, [sfx])

  const handlePointerMove = useCallback((e: React.PointerEvent<HTMLCanvasElement>) => {
    if (!pointerActiveRef.current) return
    const canvas = canvasRef.current
    if (!canvas) return
    const rect = canvas.getBoundingClientRect()
    const scale = scaleRef.current
    const gameX = (e.clientX - rect.left) / scale
    pointerXRef.current = Math.max(0, Math.min(GAME_WIDTH, gameX))
  }, [])

  const handlePointerUp = useCallback(() => {
    pointerActiveRef.current = false
    if (autoFireIntervalRef.current) {
      clearInterval(autoFireIntervalRef.current)
      autoFireIntervalRef.current = null
    }
  }, [])

  // -----------------------------------------------------------------------
  // Responsive scaling
  // -----------------------------------------------------------------------
  useEffect(() => {
    const container = containerRef.current
    if (!container) return

    const updateScale = () => {
      const w = container.clientWidth
      const availableHeight = window.innerHeight - 260
      scaleRef.current = Math.min(1, w / GAME_WIDTH, availableHeight / GAME_HEIGHT)
      draw()
    }

    updateScale()
    const observer = new ResizeObserver(updateScale)
    observer.observe(container)
    return () => observer.disconnect()
  }, [draw])

  // Initial draw
  useEffect(() => { draw() }, [draw])

  // Cleanup
  useEffect(() => {
    return () => {
      cancelAnimationFrame(animFrameRef.current)
      if (autoFireIntervalRef.current) clearInterval(autoFireIntervalRef.current)
    }
  }, [])

  // -----------------------------------------------------------------------
  // Controls bar
  // -----------------------------------------------------------------------
  const controls = (
    <div className="flex items-center justify-between">
      <div className="flex items-center space-x-2">
        <span className="text-xs text-slate-400">Lives:</span>
        <div className="flex space-x-1">
          {Array.from({ length: lives }).map((_, i) => (
            <svg key={i} width="16" height="12" viewBox="0 0 16 12">
              <rect x="0" y="7" width="16" height="5" fill={COLOR_PLAYER} />
              <rect x="4" y="4" width="8" height="4" fill={COLOR_PLAYER} />
              <rect x="7" y="0" width="2" height="5" fill={COLOR_PLAYER} />
            </svg>
          ))}
        </div>
      </div>
      <span className="text-xs text-slate-400">Wave {wave}</span>
      <div className="flex items-center gap-2">
        <button onClick={() => setShowHelp(true)} className="p-1 hover:bg-slate-700 rounded transition-colors" title="How to Play">
          <HelpCircle className="w-4 h-4 text-blue-400" />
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

  return (
    <GameLayout title="Space Invaders" score={score} bestScore={bestScore} controls={controls}>
      <div className="relative flex flex-col items-center space-y-4" ref={containerRef}>
        <canvas
          ref={canvasRef}
          className="rounded-lg border border-slate-700 cursor-crosshair max-w-full"
          style={{ touchAction: 'none' }}
          onPointerDown={handlePointerDown}
          onPointerMove={handlePointerMove}
          onPointerUp={handlePointerUp}
          onPointerLeave={handlePointerUp}
          onPointerCancel={handlePointerUp}
        />

        {/* Idle overlay */}
        {gameStatus === 'idle' && (
          <div className="absolute inset-0 flex items-center justify-center bg-slate-900/70 rounded-lg">
            <button
              onClick={startGame}
              className="px-6 py-3 bg-emerald-600 hover:bg-emerald-500 text-white
                         rounded-lg font-semibold transition-colors"
            >
              Start Game
            </button>
          </div>
        )}

        {/* Game over modal */}
        {gameStatus === 'lost' && !isMultiplayer && (
          <GameOverModal
            status="lost"
            score={score}
            bestScore={bestScore}
            message={`You reached wave ${wave}`}
            onPlayAgain={startGame}
            music={music}
            sfx={sfx}
          />
        )}

        {/* Controls hint */}
        <p className="text-xs text-slate-500 hidden sm:block">
          Arrow keys or A/D to move. Space to shoot. Touch/click and drag on mobile.
        </p>
      </div>
      {showHelp && <SpaceInvadersHelp onClose={() => setShowHelp(false)} />}
    </GameLayout>
  )
}

function SpaceInvadersRaceWrapper({ roomId, roomConfig, onLeave }: { roomId: string; roomConfig: RoomConfig; onLeave?: () => void }) {
  const raceType = (roomConfig.race_type as 'survival' | 'best_score') || 'survival'
  const {
    opponentStatus, raceResult, localScore, opponentLevelUp, throttledBroadcast, reportFinish, leaveRoom,
    gameStarted, countdownValue, localReady, sendReady,
  } = useRaceMode(roomId, raceType, { syncStart: true })
  const finishedRef = useRef(false)

  const handleGameEnd = useCallback((_result: 'win' | 'loss' | 'draw', score?: number) => {
    if (finishedRef.current) return
    finishedRef.current = true
    reportFinish('loss', score ?? 0)
  }, [reportFinish])

  return (
    <div className="relative">
      <RaceOverlay
        raceResult={raceResult}
        localScore={localScore}
        opponentScore={opponentStatus.score}
        opponentFinished={opponentStatus.finished}
        opponentLevelUp={opponentLevelUp}
        onDismiss={onLeave}
        onLeaveGame={leaveRoom}
        onBackToLobby={onLeave}
      />
      {!gameStarted && (
        <CountdownOverlay countdownValue={countdownValue} localReady={localReady} onReady={sendReady} onLeave={leaveRoom} onBackToLobby={onLeave} />
      )}
      <SpaceInvadersSinglePlayer onGameEnd={handleGameEnd} onStateChange={throttledBroadcast} isMultiplayer inputBlocked={!gameStarted} autoStart={gameStarted} />
    </div>
  )
}

export default function SpaceInvaders() {
  return (
    <MultiplayerWrapper
      config={{
        gameId: 'space-invaders',
        gameName: 'Space Invaders',
        modes: ['survival', 'best_score'],
        maxPlayers: 2,
        hasDifficulty: false,
        modeDescriptions: { survival: 'Last player alive wins', best_score: 'Highest score wins' },
      }}
      renderSinglePlayer={() => <SpaceInvadersSinglePlayer />}
      renderMultiplayer={(roomId, _players, _playerNames, _mode, roomConfig, onLeave) => (
        <SpaceInvadersRaceWrapper roomId={roomId} roomConfig={roomConfig} onLeave={onLeave} />
      )}
    />
  )
}
