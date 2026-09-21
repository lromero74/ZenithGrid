/**
 * Spades VS Multiplayer — 2 humans + 2 AI in a 4-player partnership game.
 *
 * Host-authoritative over the shared-games room engine: the host is the only
 * side that executes the engine (own seat directly, AI seats via
 * `HostRoom.runAiSeat`); the guest sends intents through gameSocket.
 * Player 0 (host) = South, Player 1 (guest) = North.
 * Teams: Host(0) + Guest(1) vs AI-East(2) + AI-West(3).
 * Spades are always trump.
 */

import { useState, useCallback, useEffect, useMemo, useRef } from 'react'
import { Wifi, ArrowLeft } from 'lucide-react'
import { GameLayout } from '../../GameLayout'
import { GameOverModal } from '../../GameOverModal'
import { CardFace, CardBack, CARD_SIZE_COMPACT, CARD_SLOT_V, CARD_SLOT_H } from '../../PlayingCard'
import { useGameMusic } from '../../../audio/useGameMusic'
import { useGameSFX } from '../../../audio/useGameSFX'
import { getSongForGame } from '../../../audio/songRegistry'
import { MusicToggle } from '../../MusicToggle'
import { useGameScores } from '../../../hooks/useGameScores'
import { gameSocket } from '../../../../../services/gameSocket'
import { useAuth } from '../../../../../contexts/AuthContext'
import type { GameStatus } from '../../../types'
import { createHostRoom, type HostRoom, type NetTransport, type RoomMessage, type SeatDecl } from 'shared-games/protocol'
import {
  applyRoomAction,
  buildRoomMatchResult,
  createRoomGame,
  getRoomValidPlays,
  nextRoomRound,
  playRoomCard,
  seatRef,
  spadesRoomEngine,
  submitRoomBid,
  type RoomSpadesAction,
  type RoomSpadesState,
} from 'shared-games/engines/spades'

const AI_DELAY = 800
const TEAM_NAMES = ['Humans', 'AI Team']

const ROOM_SEATS: SeatDecl[] = [
  { ref: seatRef(0), kind: 'human' },
  { ref: seatRef(1), kind: 'human' },
  { ref: seatRef(2), kind: 'ai', difficulty: 'default' },
  { ref: seatRef(3), kind: 'ai', difficulty: 'default' },
]

interface Props {
  roomId: string
  players: number[]
  playerNames: Record<number, string>
  onLeave?: () => void
}

// ── Component ────────────────────────────────────────────────────────────

export function SpadesMultiplayer({ roomId, players, playerNames, onLeave }: Props) {
  const { user } = useAuth()
  const isHost = players[0] === user?.id
  const mySeat = isHost ? 0 : 1

  const song = useMemo(() => getSongForGame('spades'), [])
  const music = useGameMusic(song)
  const sfx = useGameSFX('spades')
  const { saveScore } = useGameScores()

  // HostRoom owns the match state machine; React mirrors the latest snapshot.
  // The host drives its own seat directly (no socket round-trip, so host
  // moves never depend on the server echoing its own messages).
  const roomRef = useRef<HostRoom<RoomSpadesState> | null>(null)
  if (!roomRef.current) {
    const transport: NetTransport = {
      playerRef: seatRef(mySeat),
      isHost,
      send: msg => {
        gameSocket.sendAction(roomId, msg)
      },
      sendTo: (_ref, msg) => {
        gameSocket.sendAction(roomId, msg)
      },
      onMessage: cb => gameSocket.on('game:action', (msg: { playerId?: number; action?: unknown }) => {
        if (msg.playerId === user?.id) return
        const seat = msg.playerId === players[0] ? 0 : msg.playerId === players[1] ? 1 : null
        if (seat === null) return
        const body = msg.action
        if (!body || typeof body !== 'object') return
        const rec = body as Record<string, unknown>
        if (!('state' in rec) && !('gameId' in rec)) {
          // App-level message (not a HostRoom envelope) — handled below.
          if (isHost && rec.type === 'request_next_round') {
            const room = roomRef.current
            if (room && room.state.phase === 'roundOver') room.setState(nextRoomRound(room.state))
          } else if (isHost && rec.type === 'request_sync') {
            roomRef.current?.syncGuest(seatRef(1))
          }
          return
        }
        cb(seatRef(seat), rec as unknown as RoomMessage)
      }),
    }
    roomRef.current = createHostRoom(createRoomGame(), {
      engine: spadesRoomEngine,
      transport,
      seats: ROOM_SEATS,
      apply: (state, action, ref) => applyRoomAction(state, action as RoomSpadesAction, ref),
      onState: state => {
        setGameState(state)
      },
      onIllegalIntent: (ref, action) => {
        console.warn('[spades-vs] illegal intent rejected', ref, action)
      },
    })
  }
  const [gameState, setGameState] = useState<RoomSpadesState>(() => roomRef.current!.state)

  const [gameStatus, setGameStatus] = useState<GameStatus>('playing')
  const [selectedBid, setSelectedBid] = useState(3)
  const [blindNil, setBlindNil] = useState(false)

  const myName = playerNames[user?.id ?? 0] ?? 'You'
  const opponentName = playerNames[players[isHost ? 1 : 0]] ?? 'Partner'
  const seatNames = [myName, opponentName, 'AI East', 'AI West']

  // ── Room lifecycle ─────────────────────────────────────────────

  useEffect(() => {
    const room = roomRef.current!
    if (isHost) {
      // Seed (or repair, on rejoin) the guest view.
      room.syncGuest(seatRef(1))
    } else {
      gameSocket.sendAction(roomId, { type: 'request_sync' })
    }
    return () => {
      room.dispose()
      roomRef.current = null
    }
  }, [isHost, roomId])

  // ── Host AI driver ─────────────────────────────────────────────

  useEffect(() => {
    if (!isHost) return
    const room = roomRef.current
    if (!room) return
    const s = room.state
    if (s.phase === 'bidding') {
      // Instant AI bids (matches the old embedded behavior).
      if (s.bids[2] === null) room.runAiSeat(seatRef(2))
      if (room.state.bids[3] === null) room.runAiSeat(seatRef(3))
      return
    }
    if (s.phase !== 'playing') return
    const cp = s.currentPlayer
    if (cp !== 2 && cp !== 3) return

    const timer = setTimeout(() => {
      const r = roomRef.current
      if (!r) return
      let guard = 0
      while (
        (r.state.currentPlayer === 2 || r.state.currentPlayer === 3) &&
        r.state.phase === 'playing' &&
        guard++ < 8
      ) {
        if (!r.runAiSeat(seatRef(r.state.currentPlayer))) break
      }
    }, AI_DELAY)
    return () => clearTimeout(timer)
  }, [isHost, gameState])

  // ── Game over (Phase 4: host records the human team's MatchResult) ──

  const recordedRef = useRef(false)
  useEffect(() => {
    if (gameState.phase !== 'gameOver') return
    setGameStatus(gameState.teamScores[0] > gameState.teamScores[1] ? 'won' : 'lost')
    if (isHost && !recordedRef.current) {
      recordedRef.current = true
      const result = buildRoomMatchResult(gameState, 'zenith-grid', ROOM_SEATS)
      saveScore('spades-vs', result.seats[0].score)
    }
  }, [gameState, isHost, saveScore])

  // ── Handlers ───────────────────────────────────────────────────

  const hostSet = useCallback((fn: (s: RoomSpadesState) => RoomSpadesState) => {
    const room = roomRef.current
    if (room) room.setState(fn(room.state))
  }, [])

  const handleBid = useCallback(() => {
    music.init(); sfx.init(); music.start()
    sfx.play('deal')
    if (isHost) {
      hostSet(s => submitRoomBid(s, 0, selectedBid, blindNil))
    } else {
      roomRef.current?.sendIntent({
        type: 'bid',
        bid: selectedBid,
        ...(blindNil ? { blind: true } : {}),
      })
    }
    setBlindNil(false)
  }, [isHost, hostSet, selectedBid, blindNil, music, sfx])

  const handlePlayCard = useCallback((cardIndex: number) => {
    sfx.play('place')
    if (isHost) {
      hostSet(s => playRoomCard(s, 0, cardIndex))
    } else {
      roomRef.current?.sendIntent({ type: 'play', cardIndex })
    }
  }, [isHost, hostSet, sfx])

  const handleNextRound = useCallback(() => {
    sfx.play('deal')
    if (isHost) {
      hostSet(s => nextRoomRound(s))
    } else {
      gameSocket.sendAction(roomId, { type: 'request_next_round' })
    }
  }, [isHost, roomId, hostSet, sfx])

  // ── Derived ────────────────────────────────────────────────────

  const myHand = gameState.hands[mySeat]
  const isBidding = gameState.phase === 'bidding' && gameState.bids[mySeat] === null
  const isMyTurn = gameState.phase === 'playing' && gameState.currentPlayer === mySeat
  const validPlays = isMyTurn ? getRoomValidPlays(gameState, mySeat) : []

  const opponentIdx = mySeat === 0 ? 1 : 0

  // ── Render ─────────────────────────────────────────────────────

  const controls = (
    <div className="flex items-center justify-between">
      <div className="flex items-center gap-2">
        {onLeave && (
          <button onClick={onLeave} className="flex items-center gap-1 px-3 py-1.5 text-xs rounded bg-slate-700 text-slate-300 hover:bg-slate-600 transition-colors">
            <ArrowLeft className="w-3 h-3" /> Leave
          </button>
        )}
        <Wifi className="w-3.5 h-3.5 text-green-400" />
        <span className="text-xs text-slate-400">VS Mode</span>
      </div>
      <div className="flex items-center gap-3 text-xs">
        <span className="text-blue-400">{TEAM_NAMES[0]}: {gameState.teamScores[0]}</span>
        <span className="text-red-400">{TEAM_NAMES[1]}: {gameState.teamScores[1]}</span>
      </div>
      <MusicToggle music={music} sfx={sfx} />
    </div>
  )

  return (
    <GameLayout title="Spades -- VS" controls={controls}>
      <div className="relative flex flex-col items-center w-full max-w-lg space-y-3">
        {/* North (partner/opponent human) */}
        <div className="text-center">
          <span className="text-xs text-blue-400">{seatNames[opponentIdx]} (Partner) ({gameState.hands[opponentIdx].length})</span>
          <div className="flex gap-0.5 justify-center mt-0.5">
            {gameState.hands[opponentIdx].slice(0, 7).map((_, i) => (
              <div key={i} className={CARD_SLOT_V}><CardBack /></div>
            ))}
            {gameState.hands[opponentIdx].length > 7 && (
              <span className="text-[0.6rem] text-slate-500 self-center">+{gameState.hands[opponentIdx].length - 7}</span>
            )}
          </div>
        </div>

        {/* West + Trick + East */}
        <div className="flex w-full items-center gap-2">
          <div className="text-center w-16 flex-shrink-0">
            <span className="text-[0.6rem] text-red-400">AI West ({gameState.hands[3].length})</span>
            <div className="flex flex-col items-center gap-0.5 mt-0.5">
              {gameState.hands[3].slice(0, 5).map((_, i) => (
                <div key={i} className={CARD_SLOT_H}><CardBack /></div>
              ))}
            </div>
          </div>

          <div className="flex-1 relative h-36 sm:h-48">
            {gameState.currentTrick.map((play) => {
              const posMap: Record<number, string> = {
                [mySeat]: 'bottom-0 left-1/2 -translate-x-1/2',
                [opponentIdx]: 'top-0 left-1/2 -translate-x-1/2',
                2: 'right-0 top-1/2 -translate-y-1/2',
                3: 'left-0 top-1/2 -translate-y-1/2',
              }
              return (
                <div key={`${play.player}-${play.card.rank}-${play.card.suit}`}
                  className={`absolute ${posMap[play.player]} ${CARD_SIZE_COMPACT}`}
                >
                  <CardFace card={play.card} />
                </div>
              )
            })}

            {gameState.spadesBroken && gameState.currentTrick.length === 0 && (
              <span className="absolute top-1/2 left-1/2 -translate-x-1/2 -translate-y-1/2 text-[0.6rem] text-slate-500">
                Spades broken
              </span>
            )}
          </div>

          <div className="text-center w-16 flex-shrink-0">
            <span className="text-[0.6rem] text-red-400">AI East ({gameState.hands[2].length})</span>
            <div className="flex flex-col items-center gap-0.5 mt-0.5">
              {gameState.hands[2].slice(0, 5).map((_, i) => (
                <div key={i} className={CARD_SLOT_H}><CardBack /></div>
              ))}
            </div>
          </div>
        </div>

        <p className="text-sm text-white font-medium text-center">{gameState.message}</p>

        {/* Bid/tricks tracker */}
        {gameState.bids[0] !== null && (
          <div className="flex gap-2 text-xs text-slate-400">
            {seatNames.map((name, i) => (
              <span key={i}>
                {name}: {gameState.bids[i] ?? '?'}/{gameState.tricksTaken[i]}
              </span>
            ))}
          </div>
        )}

        {/* Bidding UI */}
        {isBidding && (
          <div className="flex flex-col items-center gap-2">
            <div className="flex gap-1 flex-wrap justify-center">
              {Array.from({ length: 14 }, (_, i) => (
                <button
                  key={i}
                  onClick={() => setSelectedBid(i)}
                  className={`w-8 h-8 text-xs rounded transition-colors ${
                    selectedBid === i ? 'bg-blue-600 text-white' : 'bg-slate-700 text-slate-300 hover:bg-slate-600'
                  }`}
                >
                  {i === 0 ? 'Nil' : i}
                </button>
              ))}
            </div>
            {selectedBid === 0 && (
              <label className="flex items-center gap-1.5 text-xs text-slate-300 cursor-pointer">
                <input
                  type="checkbox"
                  checked={blindNil}
                  onChange={e => setBlindNil(e.target.checked)}
                  className="rounded"
                />
                Blind Nil (+/-200 instead of +/-100)
              </label>
            )}
            <button
              onClick={handleBid}
              className="px-6 py-2 bg-emerald-600 hover:bg-emerald-500 text-white rounded-lg text-sm font-medium transition-colors"
            >
              Bid {selectedBid === 0 ? (blindNil ? 'Blind Nil' : 'Nil') : selectedBid}
            </button>
          </div>
        )}

        {gameState.phase === 'bidding' && gameState.bids[mySeat] !== null && (
          <p className="text-xs text-slate-400">Waiting for partner to bid...</p>
        )}

        {/* Player hand */}
        <div className="flex flex-wrap gap-1 justify-center max-w-md">
          {myHand.map((card, i) => {
            const isValid = validPlays.includes(i)
            return (
              <div
                key={`${card.rank}-${card.suit}-${i}`}
                className={`${CARD_SIZE_COMPACT} transition-transform ${
                  isMyTurn && isValid ? 'cursor-pointer hover:-translate-y-1' : 'opacity-40'
                }`}
                onClick={() => isMyTurn && isValid && handlePlayCard(i)}
              >
                <CardFace card={card} />
              </div>
            )
          })}
        </div>

        {gameState.phase === 'roundOver' && (
          <button onClick={handleNextRound} className="px-6 py-2 bg-blue-600 hover:bg-blue-500 text-white rounded-lg text-sm font-medium transition-colors">
            Next Round
          </button>
        )}

        {(gameStatus === 'won' || gameStatus === 'lost') && (
          <GameOverModal
            status={gameStatus}
            score={gameState.teamScores[0]}
            message={gameState.message}
            onPlayAgain={onLeave || (() => {})}
            playAgainText="Back to Lobby"
            music={music}
            sfx={sfx}
          />
        )}
      </div>
    </GameLayout>
  )
}
