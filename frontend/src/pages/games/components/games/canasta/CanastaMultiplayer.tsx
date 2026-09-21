/**
 * Canasta VS Multiplayer — 2 humans + 2 AI in a 4-player partnership game.
 *
 * Host-authoritative: host runs the engine, broadcasts state.
 * Player 0 (host) = South, Player 1 (guest) = North.
 * Teams: Host(0) + Guest(1) vs AI-East(2) + AI-West(3).
 * Double deck with jokers. Melds of same rank, canastas of 7+.
 * First team to 5,000 wins.
 */

import { useState, useCallback, useEffect, useMemo, useRef } from 'react'
import { Wifi, ArrowLeft, HelpCircle } from 'lucide-react'
import { GameLayout } from '../../GameLayout'
import { GameOverModal } from '../../GameOverModal'
import { CardFace, CardBack, CARD_SIZE_COMPACT, CARD_SLOT_V, CARD_SLOT_H } from '../../PlayingCard'
import { useGameMusic } from '../../../audio/useGameMusic'
import { useGameSFX } from '../../../audio/useGameSFX'
import { getSongForGame } from '../../../audio/songRegistry'
import { MusicToggle } from '../../MusicToggle'
import { gameSocket } from '../../../../../services/gameSocket'
import { useAuth } from '../../../../../contexts/AuthContext'
import type { GameStatus } from '../../../types'
import { getRankDisplay, getSuitSymbol, getCardColor } from '../../../utils/cardUtils'
import type { Card } from '../../../utils/cardUtils'
import {
  isWild,
} from 'shared-games/engines/canasta'

import {
  AI_DELAY,
  VS_TEAM_NAMES,
  vsTeamOf,
  createVsCanastaGame,
  vsDrawFromStock,
  vsPickupDiscardPile,
  vsMeldCards,
  vsDiscard,
  vsGoOut,
  vsAiTurn,
  type CanastaVsMeld,
  type CanastaVsState,
} from 'shared-games/engines/canasta'
import { CanastaHelp } from './CanastaHelp'

function JokerCard() {
  return (
    <div className="w-full h-full rounded-md bg-slate-50 border border-slate-300 shadow-md flex flex-col items-center justify-center select-none">
      <span className="text-purple-600 font-bold text-xs">JKR</span>
      <span className="text-2xl">{'\uD83C\uDCCF'}</span>
    </div>
  )
}

// ── GameCard ─────────────────────────────────────────────────────────

function GameCard({ card, selected, onClick, disabled }: {
  card: Card
  selected?: boolean
  onClick?: () => void
  disabled?: boolean
}) {
  return (
    <div
      className={`${CARD_SIZE_COMPACT} transition-transform ${
        !disabled ? 'cursor-pointer hover:-translate-y-1' : 'opacity-40'
      } ${selected ? '-translate-y-2' : ''}`}
      onClick={disabled ? undefined : onClick}
    >
      {card.rank === 0 ? <JokerCard /> : (
        <CardFace card={card} selected={selected} />
      )}
    </div>
  )
}

// ── MeldDisplay ─────────────────────────────────────────────────────

function MeldDisplay({ meld }: { meld: CanastaVsMeld }) {
  const borderClass = meld.isCanasta
    ? meld.isNatural
      ? 'border-yellow-400 bg-yellow-400/10'
      : 'border-slate-400 bg-slate-400/10'
    : 'border-slate-600 bg-slate-800/50'

  return (
    <div className={`inline-flex items-center gap-0.5 p-1 rounded border ${borderClass}`}>
      {meld.cards.slice(0, 4).map((card, i) => (
        <div key={i} className="w-6 h-9 flex-shrink-0">
          {card.rank === 0 ? (
            <div className="w-full h-full rounded-sm bg-slate-50 border border-slate-300 flex items-center justify-center">
              <span className="text-[0.4rem] text-purple-600 font-bold">JKR</span>
            </div>
          ) : (
            <div className={`w-full h-full rounded-sm bg-slate-50 border border-slate-300 flex items-center justify-center text-[0.5rem] font-bold ${
              getCardColor(card) === 'red' ? 'text-red-500' : 'text-slate-900'
            }`}>
              {getRankDisplay(card.rank)}{getSuitSymbol(card.suit)}
            </div>
          )}
        </div>
      ))}
      {meld.cards.length > 4 && (
        <span className="text-[0.5rem] text-slate-400 px-0.5">+{meld.cards.length - 4}</span>
      )}
      {meld.isCanasta && (
        <span className={`text-[0.5rem] font-bold px-0.5 ${
          meld.isNatural ? 'text-yellow-400' : 'text-slate-300'
        }`}>
          {meld.isNatural ? 'NAT' : 'MIX'}
        </span>
      )}
    </div>
  )
}

// ── Engine helpers (adapted for VS team mapping) ─────────────────────
// ── Props ────────────────────────────────────────────────────────────

interface Props {
  roomId: string
  players: number[]
  playerNames: Record<number, string>
  onLeave?: () => void
}

// ── Component ────────────────────────────────────────────────────────

export function CanastaMultiplayer({ roomId, players, playerNames, onLeave }: Props) {
  const { user } = useAuth()
  const isHost = players[0] === user?.id
  const myPlayerIndex = isHost ? 0 : 1

  const song = useMemo(() => getSongForGame('canasta'), [])
  const music = useGameMusic(song)
  const sfx = useGameSFX('canasta')

  const [gameState, setGameState] = useState<CanastaVsState>(() => createVsCanastaGame())
  const stateRef = useRef(gameState)
  stateRef.current = gameState

  const [gameStatus, setGameStatus] = useState<GameStatus>('playing')
  const [selectedCards, setSelectedCards] = useState<number[]>([])
  const [showHelp, setShowHelp] = useState(false)

  const myName = playerNames[user?.id ?? 0] ?? 'You'
  const opponentName = playerNames[players[isHost ? 1 : 0]] ?? 'Opponent'
  const seatNames = [myName, opponentName, 'AI East', 'AI West']

  // ── Broadcast (host strips hidden info) ─────────────────────────

  const broadcastState = useCallback((state: CanastaVsState) => {
    if (!isHost) return
    const sanitized = {
      ...state,
      hands: state.hands.map((h, i) => i === 1 ? h : []),
    }
    gameSocket.sendAction(roomId, { type: 'state_sync', state: sanitized })
  }, [isHost, roomId])

  // Host: initialize and broadcast
  useEffect(() => {
    if (!isHost) return
    const state = createVsCanastaGame()
    setGameState(state)
    broadcastState(state)
  }, [isHost]) // eslint-disable-line react-hooks/exhaustive-deps

  // ── Host action processing ─────────────────────────────────────

  const hostApply = useCallback((fn: (s: CanastaVsState) => CanastaVsState) => {
    setGameState(prev => {
      const next = fn(prev)
      broadcastState(next)
      return next
    })
  }, [broadcastState])

  // ── WebSocket listener ─────────────────────────────────────────

  useEffect(() => {
    const unsub = gameSocket.on('game:action', (msg: { playerId?: number; action?: Record<string, unknown> }) => {
      if (msg.playerId === user?.id) return
      const action = msg.action
      if (!action) return

      if (action.type === 'state_sync' && !isHost) {
        const syncedState = action.state as CanastaVsState
        setGameState(prev => ({
          ...syncedState,
          hands: syncedState.hands.map((h, i) => {
            if (i === 1 && h.length > 0) return h
            if (i === 1) return prev.hands[1]
            return h
          }),
        }))
        return
      }

      // Host processes guest actions
      if (isHost) {
        if (action.type === 'draw') {
          hostApply(s => {
            if (s.currentPlayer !== 1) return s
            return vsDrawFromStock(s)
          })
        } else if (action.type === 'pickup_pile') {
          hostApply(s => {
            if (s.currentPlayer !== 1) return s
            return vsPickupDiscardPile(s, 1, action.cardIndices as number[])
          })
        } else if (action.type === 'meld') {
          hostApply(s => {
            if (s.currentPlayer !== 1) return s
            return vsMeldCards(s, 1, action.cardIndices as number[], action.targetMeldIdx as number | undefined)
          })
        } else if (action.type === 'discard') {
          hostApply(s => {
            if (s.currentPlayer !== 1) return s
            return vsDiscard(s, 1, action.cardIndex as number)
          })
        } else if (action.type === 'go_out') {
          hostApply(s => {
            if (s.currentPlayer !== 1) return s
            return vsGoOut(s, 1)
          })
        } else if (action.type === 'next_round') {
          hostApply(s => {
            if (s.phase !== 'roundOver') return s
            return createVsCanastaGame(s.teamScores)
          })
        }
      }
    })
    return unsub
  }, [roomId, isHost, user?.id, hostApply])

  // ── AI turns (host only) ───────────────────────────────────────

  useEffect(() => {
    if (!isHost) return
    if (gameState.phase === 'gameOver' || gameState.phase === 'roundOver') return
    const cp = gameState.currentPlayer
    if (cp !== 2 && cp !== 3) return

    const timer = setTimeout(() => {
      setGameState(prev => {
        if (prev.currentPlayer < 2) return prev
        if (prev.phase === 'gameOver' || prev.phase === 'roundOver') return prev

        let current = prev
        // Run all consecutive AI turns
        while (current.currentPlayer >= 2 &&
               current.phase !== 'gameOver' &&
               current.phase !== 'roundOver') {
          current = vsAiTurn(current)
        }
        broadcastState(current)
        return current
      })
    }, AI_DELAY)

    return () => clearTimeout(timer)
  }, [isHost, gameState.phase, gameState.currentPlayer, broadcastState])

  // ── Detect game over ──────────────────────────────────────────

  useEffect(() => {
    if (gameState.phase === 'gameOver') {
      const won = gameState.teamScores[0] > gameState.teamScores[1]
      if (won) sfx.play('gin')
      setGameStatus(won ? 'won' : 'lost')
    }
  }, [gameState.phase]) // eslint-disable-line react-hooks/exhaustive-deps

  // ── Handlers ──────────────────────────────────────────────────

  const handleDraw = useCallback(() => {
    music.init(); sfx.init(); music.start()
    if (isHost) {
      hostApply(s => {
        if (s.currentPlayer !== 0) return s
        return vsDrawFromStock(s)
      })
    } else {
      gameSocket.sendAction(roomId, { type: 'draw' })
    }
    setSelectedCards([])
  }, [isHost, roomId, hostApply, music, sfx])

  const handlePickupPile = useCallback(() => {
    if (selectedCards.length < 2) return
    sfx.play('meld')
    if (isHost) {
      hostApply(s => {
        if (s.currentPlayer !== 0) return s
        return vsPickupDiscardPile(s, 0, selectedCards)
      })
    } else {
      gameSocket.sendAction(roomId, { type: 'pickup_pile', cardIndices: selectedCards })
    }
    setSelectedCards([])
  }, [isHost, roomId, hostApply, sfx, selectedCards])

  const handleMeld = useCallback(() => {
    if (selectedCards.length === 0) return
    sfx.play('meld')

    const player = myPlayerIndex
    const team = vsTeamOf(player)
    const hand = gameState.hands[player]
    const cards = selectedCards.map(i => hand[i]).filter(Boolean)
    const naturalCard = cards.find(c => !isWild(c))
    const rank = naturalCard?.rank

    let targetMeldIdx: number | undefined
    if (rank !== undefined) {
      const existing = gameState.teamMelds.findIndex(m => m.team === team && m.rank === rank)
      if (existing >= 0) targetMeldIdx = existing
    }

    if (isHost) {
      hostApply(s => {
        if (s.currentPlayer !== 0) return s
        return vsMeldCards(s, 0, selectedCards, targetMeldIdx)
      })
    } else {
      gameSocket.sendAction(roomId, { type: 'meld', cardIndices: selectedCards, targetMeldIdx })
    }
    setSelectedCards([])
  }, [isHost, roomId, hostApply, sfx, selectedCards, myPlayerIndex, gameState])

  const handleDiscard = useCallback(() => {
    if (selectedCards.length !== 1) return
    sfx.play('place')
    if (isHost) {
      hostApply(s => {
        if (s.currentPlayer !== 0) return s
        return vsDiscard(s, 0, selectedCards[0])
      })
    } else {
      gameSocket.sendAction(roomId, { type: 'discard', cardIndex: selectedCards[0] })
    }
    setSelectedCards([])
  }, [isHost, roomId, hostApply, sfx, selectedCards])

  const handleGoOut = useCallback(() => {
    sfx.play('knock')
    if (isHost) {
      hostApply(s => {
        if (s.currentPlayer !== 0) return s
        return vsGoOut(s, 0)
      })
    } else {
      gameSocket.sendAction(roomId, { type: 'go_out' })
    }
  }, [isHost, roomId, hostApply, sfx])

  const handleNextRound = useCallback(() => {
    if (isHost) {
      hostApply(s => {
        if (s.phase !== 'roundOver') return s
        return createVsCanastaGame(s.teamScores)
      })
    } else {
      gameSocket.sendAction(roomId, { type: 'next_round' })
    }
    setSelectedCards([])
  }, [isHost, roomId, hostApply])

  const toggleCardSelection = useCallback((index: number) => {
    setSelectedCards(prev =>
      prev.includes(index) ? prev.filter(i => i !== index) : [...prev, index]
    )
  }, [])

  // ── Derived state ─────────────────────────────────────────────

  const myHand = gameState.hands[myPlayerIndex] ?? []
  const isMyTurn = gameState.currentPlayer === myPlayerIndex
  const canDraw = isMyTurn && gameState.phase === 'draw' && !gameState.hasDrawn
  const canMeld = isMyTurn && gameState.phase === 'meld' && gameState.hasDrawn
  const canDiscard = isMyTurn && gameState.hasDrawn && selectedCards.length === 1
  const canPickup = isMyTurn && gameState.phase === 'draw' && !gameState.hasDrawn
  const canGoOut = isMyTurn && gameState.phase === 'meld' && gameState.hasDrawn &&
    myHand.length === 0 &&
    gameState.teamMelds.some(m => m.team === vsTeamOf(myPlayerIndex) && m.isCanasta)

  const team0Melds = gameState.teamMelds.filter(m => m.team === 0)
  const team1Melds = gameState.teamMelds.filter(m => m.team === 1)

  // Other player indices for layout: opponent=1-myIdx, AI East=2, AI West=3
  const opponentIdx = myPlayerIndex === 0 ? 1 : 0

  // ── Render ────────────────────────────────────────────────────

  const controls = (
    <div className="flex items-center justify-between text-xs">
      <div className="flex gap-3">
        <span className="text-blue-400">{VS_TEAM_NAMES[0]}: {gameState.teamScores[0]}</span>
        <span className="text-red-400">{VS_TEAM_NAMES[1]}: {gameState.teamScores[1]}</span>
      </div>
      <div className="flex gap-2 text-slate-400">
        <span>Stock: {gameState.stock.length}</span>
        <span>Pile: {gameState.discardPile.length}</span>
        {gameState.pileFrozen && <span className="text-cyan-400">Frozen</span>}
      </div>
      <div className="flex items-center gap-2">
        <div className="flex items-center gap-1 text-emerald-400">
          <Wifi className="w-3 h-3" />
          <span className="text-[0.6rem]">VS</span>
        </div>
        {onLeave && (
          <button onClick={onLeave} className="p-1 rounded hover:bg-slate-700 text-slate-400 hover:text-white">
            <ArrowLeft className="w-4 h-4" />
          </button>
        )}
        <button onClick={() => setShowHelp(true)} className="p-1 rounded hover:bg-slate-700 transition-colors text-slate-400 hover:text-white" title="How to play">
          <HelpCircle className="w-4 h-4" />
        </button>
        <MusicToggle music={music} sfx={sfx} />
      </div>
    </div>
  )

  return (
    <GameLayout title="Canasta" controls={controls}>
      <div className="relative flex flex-col items-center w-full max-w-lg space-y-2">

        {/* Opponent (North) */}
        <div className="text-center">
          <span className="text-xs text-blue-400">
            {seatNames[opponentIdx]} (Partner) ({gameState.hands[opponentIdx].length})
          </span>
          <div className="flex gap-0.5 justify-center mt-0.5">
            {gameState.hands[opponentIdx].slice(0, 7).map((_, i) => (
              <div key={i} className={CARD_SLOT_V}><CardBack /></div>
            ))}
            {gameState.hands[opponentIdx].length > 7 && (
              <span className="text-[0.6rem] text-slate-500 self-center">+{gameState.hands[opponentIdx].length - 7}</span>
            )}
          </div>
          {gameState.redThrees[opponentIdx].length > 0 && (
            <div className="flex gap-0.5 justify-center mt-0.5">
              {gameState.redThrees[opponentIdx].map((card, i) => (
                <div key={i} className={CARD_SLOT_V}>
                  <CardFace card={card} />
                </div>
              ))}
            </div>
          )}
        </div>

        {/* AI West + Center + AI East */}
        <div className="flex w-full items-center gap-2">
          {/* AI West */}
          <div className="text-center w-16 flex-shrink-0">
            <span className="text-[0.6rem] text-red-400">AI West ({gameState.hands[3].length})</span>
            <div className="flex flex-col items-center gap-0.5 mt-0.5">
              {gameState.hands[3].slice(0, 5).map((_, i) => (
                <div key={i} className={CARD_SLOT_H}><CardBack /></div>
              ))}
            </div>
            {gameState.redThrees[3].length > 0 && (
              <div className="flex gap-0.5 justify-center mt-0.5">
                {gameState.redThrees[3].map((card, i) => (
                  <div key={i} className={CARD_SLOT_V}>
                    <CardFace card={card} />
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Center: Stock + Discard */}
          <div className="flex-1 flex items-center justify-center gap-3 h-36 sm:h-48">
            <div className="text-center">
              {gameState.stock.length > 0 ? (
                <div className={CARD_SIZE_COMPACT}><CardBack /></div>
              ) : (
                <div className={`${CARD_SIZE_COMPACT} border border-dashed border-slate-600 rounded-md flex items-center justify-center`}>
                  <span className="text-[0.6rem] text-slate-600">Empty</span>
                </div>
              )}
              <span className="text-[0.55rem] text-slate-500 mt-0.5">{gameState.stock.length}</span>
            </div>

            <div className="text-center">
              {gameState.discardPile.length > 0 ? (
                <div className={`${CARD_SIZE_COMPACT} ${gameState.pileFrozen ? 'ring-2 ring-cyan-400' : ''}`}>
                  {(() => {
                    const topCard = gameState.discardPile[gameState.discardPile.length - 1]
                    return topCard.rank === 0 ? <JokerCard /> : <CardFace card={topCard} />
                  })()}
                </div>
              ) : (
                <div className={`${CARD_SIZE_COMPACT} border border-dashed border-slate-600 rounded-md flex items-center justify-center`}>
                  <span className="text-[0.6rem] text-slate-600">Empty</span>
                </div>
              )}
              <span className="text-[0.55rem] text-slate-500 mt-0.5">
                {gameState.discardPile.length}
                {gameState.pileFrozen ? ' (frozen)' : ''}
              </span>
            </div>
          </div>

          {/* AI East */}
          <div className="text-center w-16 flex-shrink-0">
            <span className="text-[0.6rem] text-red-400">AI East ({gameState.hands[2].length})</span>
            <div className="flex flex-col items-center gap-0.5 mt-0.5">
              {gameState.hands[2].slice(0, 5).map((_, i) => (
                <div key={i} className={CARD_SLOT_H}><CardBack /></div>
              ))}
            </div>
            {gameState.redThrees[2].length > 0 && (
              <div className="flex gap-0.5 justify-center mt-0.5">
                {gameState.redThrees[2].map((card, i) => (
                  <div key={i} className={CARD_SLOT_V}>
                    <CardFace card={card} />
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>

        {/* Team melds */}
        {(team0Melds.length > 0 || team1Melds.length > 0) && (
          <div className="w-full space-y-1">
            {team0Melds.length > 0 && (
              <div>
                <span className="text-[0.6rem] text-blue-400">Your team's melds:</span>
                <div className="flex flex-wrap gap-1 mt-0.5">
                  {team0Melds.map((meld, i) => (
                    <MeldDisplay key={i} meld={meld} />
                  ))}
                </div>
              </div>
            )}
            {team1Melds.length > 0 && (
              <div>
                <span className="text-[0.6rem] text-red-400">AI team melds:</span>
                <div className="flex flex-wrap gap-1 mt-0.5">
                  {team1Melds.map((meld, i) => (
                    <MeldDisplay key={i} meld={meld} />
                  ))}
                </div>
              </div>
            )}
          </div>
        )}

        {/* Message + turn indicator */}
        <p className="text-sm text-white font-medium text-center">{gameState.message}</p>

        {/* Red 3s for current player */}
        {gameState.redThrees[myPlayerIndex].length > 0 && (
          <div className="flex gap-1 justify-center">
            <span className="text-[0.6rem] text-red-400 self-center mr-1">Red 3s:</span>
            {gameState.redThrees[myPlayerIndex].map((card, i) => (
              <div key={i} className="w-8 h-12">
                <CardFace card={card} />
              </div>
            ))}
          </div>
        )}

        {/* Action buttons */}
        {isMyTurn && gameState.phase !== 'roundOver' && gameState.phase !== 'gameOver' && (
          <div className="flex flex-wrap gap-2 justify-center">
            {canDraw && (
              <button
                onClick={handleDraw}
                className="px-3 py-1.5 bg-emerald-600 hover:bg-emerald-500 text-white rounded-lg text-xs font-medium transition-colors"
              >
                Draw 2
              </button>
            )}
            {canPickup && (
              <button
                onClick={handlePickupPile}
                disabled={selectedCards.length < 2}
                className={`px-3 py-1.5 rounded-lg text-xs font-medium transition-colors ${
                  selectedCards.length >= 2
                    ? 'bg-amber-600 hover:bg-amber-500 text-white'
                    : 'bg-slate-700 text-slate-500 cursor-not-allowed'
                }`}
              >
                Pick Up Pile
              </button>
            )}
            {canMeld && selectedCards.length >= 1 && (
              <button
                onClick={handleMeld}
                className="px-3 py-1.5 bg-blue-600 hover:bg-blue-500 text-white rounded-lg text-xs font-medium transition-colors"
              >
                Meld Selected
              </button>
            )}
            {canDiscard && (
              <button
                onClick={handleDiscard}
                className="px-3 py-1.5 bg-orange-600 hover:bg-orange-500 text-white rounded-lg text-xs font-medium transition-colors"
              >
                Discard
              </button>
            )}
            {canGoOut && (
              <button
                onClick={handleGoOut}
                className="px-3 py-1.5 bg-purple-600 hover:bg-purple-500 text-white rounded-lg text-xs font-medium transition-colors"
              >
                Go Out
              </button>
            )}
          </div>
        )}

        {/* Player hand */}
        <div className="flex flex-wrap gap-1 justify-center max-w-md">
          {myHand.map((card, i) => (
            <GameCard
              key={`${card.rank}-${card.suit}-${i}`}
              card={card}
              selected={selectedCards.includes(i)}
              onClick={() => toggleCardSelection(i)}
              disabled={!isMyTurn || gameState.phase === 'roundOver' || gameState.phase === 'gameOver'}
            />
          ))}
        </div>

        {/* Round over */}
        {gameState.phase === 'roundOver' && (
          <button
            onClick={handleNextRound}
            className="px-6 py-2 bg-blue-600 hover:bg-blue-500 text-white rounded-lg text-sm font-medium transition-colors"
          >
            Next Round
          </button>
        )}

        {/* Game over */}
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
      {showHelp && <CanastaHelp onClose={() => setShowHelp(false)} />}
    </GameLayout>
  )
}
