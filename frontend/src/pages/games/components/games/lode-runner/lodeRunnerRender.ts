/**
 * Lode Runner canvas rendering: palette, C64-style bricks, tiles, gold,
 * pixel-art sprites, HUD, and the full-frame renderer used by the
 * single-player loop and the spectator view.
 */
import {
  GAME_WIDTH, GAME_HEIGHT, CELL, COLS, ROWS,
  Tile, BRICK_FILL_TIME,
  type AnimState, type GameState, type Player, type Guard,
} from 'shared-games/engines/lode-runner'

// ---------------------------------------------------------------------------
// Colors
// ---------------------------------------------------------------------------

const C_BG = '#0a0a1a'
const C_SOLID = '#4a4a5a'
const C_SOLID_EDGE = '#3a3a4a'
const C_LADDER = '#c89632'
const C_BAR = '#9ca3af'
const C_GOLD = '#fbbf24'
const C_GOLD_SHINE = '#fde68a'
const C_PLAYER_HUD = '#d4a017'
const C_HIDDEN = '#22c55e'
const C_HUD = '#ffffff'

// C64-style brick palette
const C_MORTAR = '#3d2517'
const C_BRICK_A = '#9b6840'
const C_BRICK_B = '#8b5830'
const C_BRICK_HI = '#b07848'
const C_BRICK_FILL_A = '#8b5e3c'
const C_BRICK_FILL_B = '#9b6840'

const DIG_BLAST_DURATION = 0.25

// ---------------------------------------------------------------------------
// C64-style brick rendering
// ---------------------------------------------------------------------------

/** Draw a C64-style offset brick pattern (3 rows of alternating bricks) */
function drawBrickPattern(ctx: CanvasRenderingContext2D, x: number, y: number): void {
  const bh = 8 // brick row height (3 × 8 = 24px cell)
  // Fill mortar base
  ctx.fillStyle = C_MORTAR
  ctx.fillRect(x, y, CELL, CELL)
  // Rows 0 and 2: two bricks side by side
  for (const ri of [0, 2]) {
    const by = y + ri * bh
    ctx.fillStyle = C_BRICK_A
    ctx.fillRect(x + 1, by + 1, CELL / 2 - 2, bh - 1)
    ctx.fillStyle = C_BRICK_HI
    ctx.fillRect(x + 1, by + 1, CELL / 2 - 2, 1)
    ctx.fillStyle = C_BRICK_B
    ctx.fillRect(x + CELL / 2 + 1, by + 1, CELL / 2 - 2, bh - 1)
    ctx.fillStyle = C_BRICK_HI
    ctx.fillRect(x + CELL / 2 + 1, by + 1, CELL / 2 - 2, 1)
  }
  // Row 1: offset — half brick, full brick, half brick
  const by = y + bh
  ctx.fillStyle = C_BRICK_B
  ctx.fillRect(x + 1, by + 1, CELL / 4 - 1, bh - 1)
  ctx.fillStyle = C_BRICK_HI
  ctx.fillRect(x + 1, by + 1, CELL / 4 - 1, 1)
  ctx.fillStyle = C_BRICK_A
  ctx.fillRect(x + CELL / 4 + 1, by + 1, CELL / 2 - 2, bh - 1)
  ctx.fillStyle = C_BRICK_HI
  ctx.fillRect(x + CELL / 4 + 1, by + 1, CELL / 2 - 2, 1)
  ctx.fillStyle = C_BRICK_B
  ctx.fillRect(x + 3 * CELL / 4 + 1, by + 1, CELL / 4 - 2, bh - 1)
  ctx.fillStyle = C_BRICK_HI
  ctx.fillRect(x + 3 * CELL / 4 + 1, by + 1, CELL / 4 - 2, 1)
}

/** Render dig blast effect — C64-style zap/spark at the brick being dug */
function drawDigBlast(ctx: CanvasRenderingContext2D, x: number, y: number, progress: number): void {
  const cx = x + CELL / 2
  const cy = y + CELL / 2
  const alpha = 1 - progress * progress
  ctx.save()
  ctx.globalAlpha = alpha
  // Central flash
  ctx.fillStyle = '#ffff66'
  const r = 4 + progress * 6
  ctx.beginPath()
  ctx.arc(cx, cy, r, 0, Math.PI * 2)
  ctx.fill()
  // Pixel sparks
  ctx.fillStyle = '#ffa500'
  for (let i = 0; i < 8; i++) {
    const angle = (i / 8) * Math.PI * 2
    const dist = 3 + progress * CELL * 0.5
    ctx.fillRect(cx + Math.cos(angle) * dist - 1, cy + Math.sin(angle) * dist - 1, 2, 2)
  }
  // White-hot center
  ctx.fillStyle = '#ffffff'
  ctx.globalAlpha = alpha * 0.8
  ctx.beginPath()
  ctx.arc(cx, cy, 2 + progress * 2, 0, Math.PI * 2)
  ctx.fill()
  ctx.restore()
}

/** Render C64-style V-shaped stepped brick refill animation */
function drawBrickRefill(ctx: CanvasRenderingContext2D, x: number, y: number, frac: number): void {
  if (frac <= 0) return
  const px = 2
  const gw = Math.floor(CELL / px)
  const gh = Math.floor(CELL / px)
  const mid = (gw - 1) / 2
  for (let r = 0; r < gh; r++) {
    const distFromBottom = 1 - r / (gh - 1) // 1 at top, 0 at bottom
    for (let c = 0; c < gw; c++) {
      const distFromEdge = 1 - Math.abs(c - mid) / mid // 1 at center, 0 at edges
      // V-shape: bottom fills first, center-top fills last
      const threshold = distFromBottom * 0.5 + distFromEdge * distFromBottom * 0.5
      if (frac > threshold) {
        ctx.fillStyle = ((r + c) & 1) ? C_BRICK_FILL_A : C_BRICK_FILL_B
        ctx.fillRect(x + c * px, y + r * px, px, px)
      }
    }
  }
}

// ---------------------------------------------------------------------------
// Drawing helpers
// ---------------------------------------------------------------------------

export function drawBackground(ctx: CanvasRenderingContext2D): void {
  ctx.fillStyle = C_BG
  ctx.fillRect(0, 0, GAME_WIDTH, GAME_HEIGHT)
}

export function drawTiles(ctx: CanvasRenderingContext2D, gs: GameState): void {
  // Index dug bricks once per frame: the per-tile `.find` below used to make
  // this loop O(tiles × dug) every frame.
  const dugByCell = new Map(gs.dugBricks.map(db => [db.row * COLS + db.col, db]))
  for (let r = 0; r < ROWS; r++) {
    for (let c = 0; c < COLS; c++) {
      const tile = gs.grid[r][c]
      const x = c * CELL
      const y = r * CELL

      switch (tile) {
        case Tile.Brick: {
          const dug = dugByCell.get(r * COLS + c)
          if (dug) {
            if (dug.phase === 'digging') {
              // A12: Brick partially dissolving from top to bottom
              const progress = 1 - dug.timer / DIG_BLAST_DURATION
              // Draw remaining brick (top portion erases as progress increases)
              const eraseRows = Math.floor(progress * CELL)
              if (eraseRows < CELL) {
                ctx.save()
                ctx.beginPath()
                ctx.rect(x, y + eraseRows, CELL, CELL - eraseRows)
                ctx.clip()
                drawBrickPattern(ctx, x, y)
                ctx.restore()
              }
              // Dig blast effect overlay
              drawDigBlast(ctx, x, y, progress)
            } else if (dug.phase === 'open') {
              // Empty — brick is open, nothing to draw
            } else if (dug.phase === 'filling') {
              // C64 V-shaped stepped refill
              drawBrickRefill(ctx, x, y, 1 - dug.timer / BRICK_FILL_TIME)
            }
          } else {
            // C64-style brick pattern
            drawBrickPattern(ctx, x, y)
          }
          break
        }
        case Tile.Solid:
          ctx.fillStyle = C_SOLID
          ctx.fillRect(x, y, CELL, CELL)
          ctx.strokeStyle = C_SOLID_EDGE
          ctx.lineWidth = 1
          ctx.strokeRect(x + 0.5, y + 0.5, CELL - 1, CELL - 1)
          // Cross pattern
          ctx.beginPath()
          ctx.moveTo(x, y)
          ctx.lineTo(x + CELL, y + CELL)
          ctx.moveTo(x + CELL, y)
          ctx.lineTo(x, y + CELL)
          ctx.stroke()
          break
        case Tile.Ladder:
          ctx.strokeStyle = C_LADDER
          ctx.lineWidth = 2
          // Sides
          ctx.beginPath()
          ctx.moveTo(x + 4, y)
          ctx.lineTo(x + 4, y + CELL)
          ctx.moveTo(x + CELL - 4, y)
          ctx.lineTo(x + CELL - 4, y + CELL)
          ctx.stroke()
          // Rungs
          ctx.lineWidth = 1.5
          for (let ry = 4; ry < CELL; ry += 6) {
            ctx.beginPath()
            ctx.moveTo(x + 4, y + ry)
            ctx.lineTo(x + CELL - 4, y + ry)
            ctx.stroke()
          }
          break
        case Tile.Bar:
          ctx.strokeStyle = C_BAR
          ctx.lineWidth = 2
          ctx.beginPath()
          ctx.moveTo(x, y + 2)
          ctx.lineTo(x + CELL, y + 2)
          ctx.stroke()
          // Grip dots
          ctx.fillStyle = C_BAR
          ctx.beginPath()
          ctx.arc(x + CELL / 2, y + 2, 2, 0, Math.PI * 2)
          ctx.fill()
          break
        case Tile.Trap:
          // Looks identical to brick — player/guards fall through
          drawBrickPattern(ctx, x, y)
          break
        case Tile.Hidden:
          if (gs.escapeRevealed) {
            // Flashing green ladder
            const alpha = 0.6 + 0.4 * Math.sin(gs.animTime * 6)
            ctx.strokeStyle = C_HIDDEN
            ctx.globalAlpha = alpha
            ctx.lineWidth = 2
            ctx.beginPath()
            ctx.moveTo(x + 4, y)
            ctx.lineTo(x + 4, y + CELL)
            ctx.moveTo(x + CELL - 4, y)
            ctx.lineTo(x + CELL - 4, y + CELL)
            ctx.stroke()
            ctx.lineWidth = 1.5
            for (let ry = 4; ry < CELL; ry += 6) {
              ctx.beginPath()
              ctx.moveTo(x + 4, y + ry)
              ctx.lineTo(x + CELL - 4, y + ry)
              ctx.stroke()
            }
            ctx.globalAlpha = 1
          }
          break
      }
    }
  }
}

export function drawGold(ctx: CanvasRenderingContext2D, gs: GameState): void {
  for (let r = 0; r < ROWS; r++) {
    for (let c = 0; c < COLS; c++) {
      if (!gs.goldMap[r][c]) continue
      const cx = c * CELL + CELL / 2
      const cy = r * CELL + CELL / 2
      const sz = CELL / 2 - 2
      // Gold nugget
      ctx.fillStyle = C_GOLD
      ctx.beginPath()
      ctx.moveTo(cx, cy - sz)
      ctx.lineTo(cx + sz, cy)
      ctx.lineTo(cx, cy + sz)
      ctx.lineTo(cx - sz, cy)
      ctx.closePath()
      ctx.fill()
      // Shine
      ctx.fillStyle = C_GOLD_SHINE
      ctx.beginPath()
      ctx.arc(cx - 2, cy - 2, 2, 0, Math.PI * 2)
      ctx.fill()
    }
  }
}

// ---------------------------------------------------------------------------
// C64-style pixel-art sprite system
// ---------------------------------------------------------------------------

// Sprite frame: 8 cols x 12 rows, drawn at 2x = 16x24 within 24px cell
// Values: 0=transparent, 1=primary, 2=secondary, 3=detail
type Frame = number[][]

// Player palette (gold C64 runner)
const PLAYER_COLORS = ['#d4a017', '#f5d442', '#8b5e14']
// Guard palette (red C64 guard)
const GUARD_COLORS = ['#dc2626', '#fca5a5', '#fbbf24']

// --- Player frames ---
const P_STAND: Frame[] = [[
  [0,0,1,1,1,1,0,0],
  [0,0,1,2,2,1,0,0],
  [0,0,0,1,1,0,0,0],
  [0,1,1,1,1,1,1,0],
  [0,0,0,1,1,0,0,0],
  [0,0,0,1,1,0,0,0],
  [0,0,1,3,3,1,0,0],
  [0,0,0,1,1,0,0,0],
  [0,0,1,0,0,1,0,0],
  [0,0,1,0,0,1,0,0],
  [0,1,1,0,0,1,1,0],
  [0,0,0,0,0,0,0,0],
]]

const P_RUN: Frame[] = [
  [ // stride right — head/torso lean right
    [0,0,0,1,1,1,1,0],
    [0,0,0,1,2,2,1,0],
    [0,0,0,0,1,1,0,0],
    [0,0,1,1,1,1,1,0],
    [0,0,0,1,1,0,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,1,3,3,1,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,0,1,0,1,0,0],
    [0,0,1,0,0,0,1,0],
    [0,1,1,0,0,0,1,0],
    [0,0,0,0,0,0,0,0],
  ],
  [ // legs together — centered head
    [0,0,1,1,1,1,0,0],
    [0,0,1,2,2,1,0,0],
    [0,0,0,1,1,0,0,0],
    [0,1,1,1,1,1,1,0],
    [0,0,0,1,1,0,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,1,3,3,1,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,1,0,0,1,0,0],
    [0,0,1,0,0,1,0,0],
    [0,0,1,0,0,1,0,0],
    [0,0,0,0,0,0,0,0],
  ],
  [ // stride left — head/torso lean left
    [0,1,1,1,1,0,0,0],
    [0,1,2,2,1,0,0,0],
    [0,0,1,1,0,0,0,0],
    [0,1,1,1,1,1,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,1,3,3,1,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,1,0,0,0,1,0],
    [0,1,0,0,0,1,0,0],
    [0,1,0,0,1,1,0,0],
    [0,0,0,0,0,0,0,0],
  ],
]

const P_CLIMB: Frame[] = [
  [ // right hand up
    [0,0,1,1,1,1,0,0],
    [0,0,1,2,2,1,0,0],
    [0,0,0,1,1,1,0,0],
    [0,0,1,1,1,0,1,0],
    [0,0,0,1,1,0,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,1,3,3,1,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,1,0,1,0,0,0],
    [0,0,0,0,0,1,0,0],
    [0,0,1,0,0,1,0,0],
    [0,0,0,0,0,0,0,0],
  ],
  [ // left hand up
    [0,0,1,1,1,1,0,0],
    [0,0,1,2,2,1,0,0],
    [0,0,1,1,0,0,0,0],
    [0,1,0,1,1,1,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,1,3,3,1,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,0,1,0,1,0,0],
    [0,0,1,0,0,0,0,0],
    [0,0,1,0,0,1,0,0],
    [0,0,0,0,0,0,0,0],
  ],
]

const P_HANG: Frame[] = [
  [ // right hand forward
    [0,0,1,1,1,1,1,0],
    [0,0,1,2,2,1,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,1,3,3,1,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,1,0,0,1,0,0],
    [0,0,1,0,0,1,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,0,0,0,0,0,0],
    [0,0,0,0,0,0,0,0],
  ],
  [ // left hand forward
    [0,1,1,1,1,1,0,0],
    [0,0,1,2,2,1,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,1,3,3,1,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,1,0,0,1,0,0],
    [0,0,1,0,0,1,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,0,0,0,0,0,0],
    [0,0,0,0,0,0,0,0],
  ],
]

const P_FALL: Frame[] = [[
  [0,1,0,0,0,0,1,0],
  [0,0,1,0,0,1,0,0],
  [0,0,1,1,1,1,0,0],
  [0,0,1,2,2,1,0,0],
  [0,0,0,1,1,0,0,0],
  [0,0,0,1,1,0,0,0],
  [0,0,1,3,3,1,0,0],
  [0,0,0,1,1,0,0,0],
  [0,0,0,1,1,0,0,0],
  [0,0,0,1,1,0,0,0],
  [0,0,0,1,1,0,0,0],
  [0,0,0,0,0,0,0,0],
]]

const P_DIG: Frame[] = [[
  [0,0,1,1,1,1,0,0],
  [0,0,1,2,2,1,0,0],
  [0,0,0,1,1,0,0,0],
  [0,0,0,1,1,1,1,1],
  [0,0,0,1,1,0,0,0],
  [0,0,0,1,1,0,0,0],
  [0,0,1,3,3,1,0,0],
  [0,0,0,1,1,0,0,0],
  [0,0,1,0,0,1,0,0],
  [0,0,1,0,0,1,0,0],
  [0,1,1,0,0,1,1,0],
  [0,0,0,0,0,0,0,0],
]]

// --- Guard frames (same structure, hat on top row) ---
const G_STAND: Frame[] = [[
  [0,3,3,3,3,3,3,0],
  [0,0,1,2,2,1,0,0],
  [0,0,0,1,1,0,0,0],
  [0,1,1,1,1,1,1,0],
  [0,0,0,1,1,0,0,0],
  [0,0,0,1,1,0,0,0],
  [0,0,1,3,3,1,0,0],
  [0,0,0,1,1,0,0,0],
  [0,0,1,0,0,1,0,0],
  [0,0,1,0,0,1,0,0],
  [0,1,1,0,0,1,1,0],
  [0,0,0,0,0,0,0,0],
]]

const G_RUN: Frame[] = [
  [ // stride right — hat/head/neck lean right
    [0,0,3,3,3,3,3,0],
    [0,0,0,1,2,2,1,0],
    [0,0,0,0,1,1,0,0],
    [0,0,1,1,1,1,1,0],
    [0,0,0,1,1,0,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,1,3,3,1,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,0,1,0,1,0,0],
    [0,0,1,0,0,0,1,0],
    [0,1,1,0,0,0,1,0],
    [0,0,0,0,0,0,0,0],
  ],
  [ // legs together — centered
    [0,3,3,3,3,3,3,0],
    [0,0,1,2,2,1,0,0],
    [0,0,0,1,1,0,0,0],
    [0,1,1,1,1,1,1,0],
    [0,0,0,1,1,0,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,1,3,3,1,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,1,0,0,1,0,0],
    [0,0,1,0,0,1,0,0],
    [0,0,1,0,0,1,0,0],
    [0,0,0,0,0,0,0,0],
  ],
  [ // stride left — hat/head/neck lean left
    [0,3,3,3,3,3,0,0],
    [0,1,2,2,1,0,0,0],
    [0,0,1,1,0,0,0,0],
    [0,1,1,1,1,1,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,1,3,3,1,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,1,0,0,0,1,0],
    [0,1,0,0,0,1,0,0],
    [0,1,0,0,1,1,0,0],
    [0,0,0,0,0,0,0,0],
  ],
]

const G_CLIMB: Frame[] = [
  [
    [0,3,3,3,3,3,3,0],
    [0,0,1,2,2,1,0,0],
    [0,0,0,1,1,1,0,0],
    [0,0,1,1,1,0,1,0],
    [0,0,0,1,1,0,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,1,3,3,1,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,1,0,1,0,0,0],
    [0,0,0,0,0,1,0,0],
    [0,0,1,0,0,1,0,0],
    [0,0,0,0,0,0,0,0],
  ],
  [
    [0,3,3,3,3,3,3,0],
    [0,0,1,2,2,1,0,0],
    [0,0,1,1,0,0,0,0],
    [0,1,0,1,1,1,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,1,3,3,1,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,0,1,0,1,0,0],
    [0,0,1,0,0,0,0,0],
    [0,0,1,0,0,1,0,0],
    [0,0,0,0,0,0,0,0],
  ],
]

const G_HANG: Frame[] = [
  [
    [0,3,3,3,3,3,3,0],
    [0,0,1,1,1,1,1,0],
    [0,0,1,2,2,1,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,1,3,3,1,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,1,0,0,1,0,0],
    [0,0,1,0,0,1,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,0,0,0,0,0,0],
    [0,0,0,0,0,0,0,0],
  ],
  [
    [0,3,3,3,3,3,3,0],
    [0,1,1,1,1,1,0,0],
    [0,0,1,2,2,1,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,1,3,3,1,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,1,0,0,1,0,0],
    [0,0,1,0,0,1,0,0],
    [0,0,0,1,1,0,0,0],
    [0,0,0,0,0,0,0,0],
    [0,0,0,0,0,0,0,0],
  ],
]

const G_FALL: Frame[] = [[
  [0,1,0,0,0,0,1,0],
  [0,0,1,0,0,1,0,0],
  [0,3,1,1,1,1,3,0],
  [0,0,1,2,2,1,0,0],
  [0,0,0,1,1,0,0,0],
  [0,0,0,1,1,0,0,0],
  [0,0,1,3,3,1,0,0],
  [0,0,0,1,1,0,0,0],
  [0,0,0,1,1,0,0,0],
  [0,0,0,1,1,0,0,0],
  [0,0,0,1,1,0,0,0],
  [0,0,0,0,0,0,0,0],
]]

const PLAYER_SPRITES: Record<AnimState, Frame[]> = {
  standing: P_STAND, running: P_RUN, climbing: P_CLIMB,
  hanging: P_HANG, falling: P_FALL, digging: P_DIG,
}
const GUARD_SPRITES: Record<AnimState, Frame[]> = {
  standing: G_STAND, running: G_RUN, climbing: G_CLIMB,
  hanging: G_HANG, falling: G_FALL, digging: G_STAND,
}

/** Render a pixel-art sprite frame centered at (x, y) */
function drawSprite(
  ctx: CanvasRenderingContext2D,
  frame: Frame, x: number, y: number,
  colors: string[], facingLeft: boolean,
): void {
  const rows = frame.length
  const cols = frame[0].length
  const px = 2 // pixel scale
  const w = cols * px
  const h = rows * px
  const sx = Math.floor(x - w / 2)
  let sy = Math.floor(y - h / 2)
  sy += 1 // A9: shift all sprites down 1px so feet touch ground
  for (let r = 0; r < rows; r++) {
    for (let c = 0; c < cols; c++) {
      const val = frame[r][facingLeft ? (cols - 1 - c) : c]
      if (val === 0) continue
      ctx.fillStyle = colors[val - 1]
      ctx.fillRect(sx + c * px, sy + r * px, px, px)
    }
  }
}

/** Get the current animation frame cycling at ~0.18s intervals */
function getAnimFrame(frames: Frame[], animTime: number, moving: boolean = true): Frame {
  if (!moving) return frames[0]
  const idx = Math.floor(animTime / 0.18) % frames.length
  return frames[idx] ?? frames[0]
}

export function drawPlayer(ctx: CanvasRenderingContext2D, p: Player, animTime: number): void {
  if (!p.alive) return
  // Blink during invincibility (visible 75% of the time)
  if (p.invincible > 0 && Math.floor(animTime * 8) % 4 === 0) return
  const frames = PLAYER_SPRITES[p.animState] || P_STAND
  const frame = getAnimFrame(frames, animTime, p.moving)
  drawSprite(ctx, frame, p.x, p.y, PLAYER_COLORS, p.facingLeft)
}

export function drawGuard(ctx: CanvasRenderingContext2D, g: Guard, animTime: number): void {
  if (g.state === 'dead') return
  ctx.save()
  if (g.state === 'trapped') {
    ctx.globalAlpha = 0.5 + 0.3 * Math.sin(animTime * 8)
  }
  const frames = GUARD_SPRITES[g.animState] || G_STAND
  const frame = getAnimFrame(frames, animTime, g.moving)
  drawSprite(ctx, frame, g.x, g.y, GUARD_COLORS, g.facingLeft)
  // Gold indicator
  if (g.carriesGold) {
    ctx.globalAlpha = 1
    ctx.fillStyle = C_GOLD
    ctx.beginPath()
    ctx.arc(g.x, g.y + CELL / 2, 3, 0, Math.PI * 2)
    ctx.fill()
  }
  ctx.restore()
}

export function drawHUD(ctx: CanvasRenderingContext2D, gs: GameState): void {
  ctx.fillStyle = C_HUD
  ctx.font = 'bold 11px monospace'
  ctx.textBaseline = 'top'

  // Score
  ctx.textAlign = 'left'
  ctx.fillText(`SCORE ${gs.score}`, 4, 2)

  // Level
  ctx.textAlign = 'center'
  ctx.fillText(`LVL ${gs.level}`, GAME_WIDTH / 2, 2)

  // Gold remaining
  ctx.textAlign = 'right'
  ctx.fillStyle = C_GOLD
  ctx.fillText(`${'*'.repeat(Math.min(gs.goldRemaining, 10))}`, GAME_WIDTH - 40, 2)

  // Lives
  ctx.fillStyle = C_PLAYER_HUD
  ctx.fillText(`${'@'.repeat(gs.lives)}`, GAME_WIDTH - 4, 2)
}


// ── Spectator rendering helper ────────────────────────────────────────

export function renderLodeRunnerState(ctx: CanvasRenderingContext2D, gs: GameState) {
  drawBackground(ctx)
  drawTiles(ctx, gs)
  drawGold(ctx, gs)
  for (const g of gs.guards) drawGuard(ctx, g, gs.animTime)
  drawPlayer(ctx, gs.player, gs.animTime)
  for (const dp of gs.digProjectiles) {
    const alpha = dp.timer / 0.25
    ctx.save()
    ctx.globalAlpha = alpha
    ctx.strokeStyle = '#fbbf24'
    ctx.lineWidth = 2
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
  drawHUD(ctx, gs)
}
