/**
 * Canasta VS engine: teams, melds, and AI for 2-humans + 2-AI partnership play.
 *
 * Extracted verbatim from CanastaMultiplayer.tsx (only imports/exports changed).
 * The mechanics intentionally mirror CanastaEngine with a 0+1 vs 2+3 team
 * mapping; unifying the two engines is future work, not done here.
 */

import type { Card } from '../../../utils/cardUtils'

import { createDoubleDeck, shuffleDeck } from '../../../utils/cardUtils'

import {
  isWild,
  WINNING_SCORE,
  isRed3,
  isBlack3,
  cardPoints,
  getInitialMeldReq,
  isValidNewMeld,
  GOING_OUT_BONUS,
  NATURAL_CANASTA_BONUS,
  MIXED_CANASTA_BONUS,
  RED_3_BONUS,
  ALL_RED_3S_BONUS,
} from './CanastaEngine'

// ── Types ────────────────────────────────────────────────────────────

/** VS state wraps the engine state with multiplayer player mapping.
 *  Engine players: 0=host, 1=guest, 2=AI-East, 3=AI-West.
 *  Engine teams: 0 (players 0,2) vs 1 (players 1,3) — but in VS mode
 *  we want humans on the same team, so we remap:
 *    Host(0) + Guest(1) = Team 0 (humans)
 *    AI-East(2) + AI-West(3) = Team 1 (AI)
 *
 *  However the engine uses teamOf(player) = player % 2, meaning
 *  0+2 = team 0 and 1+3 = team 1. To put both humans on the same team,
 *  we embed the engine logic directly with a modified team mapping.
 */

export type Phase = 'draw' | 'meld' | 'discard' | 'roundOver' | 'gameOver'

export interface CanastaVsMeld {
  cards: Card[]
  rank: number
  team: number
  isCanasta: boolean
  isNatural: boolean
}

export interface CanastaVsState {
  hands: Card[][]
  teamMelds: CanastaVsMeld[]
  stock: Card[]
  discardPile: Card[]
  currentPlayer: number
  phase: Phase
  teamScores: number[]
  redThrees: Card[][]
  message: string
  hasDrawn: boolean
  selectedCards: number[][]  // per-player selected cards (for humans)
  teamHasInitialMeld: boolean[]
  pileFrozen: boolean
  roundNumber: number
}

// ── Constants ────────────────────────────────────────────────────────

export const AI_DELAY = 800
export const SEAT_NAMES = ['South', 'North', 'East', 'West']
export const VS_TEAM_NAMES = ['Humans', 'AI Team']

export function vsTeamOf(player: number): number {
  // 0,1 = team 0 (humans); 2,3 = team 1 (AI)
  return player < 2 ? 0 : 1
}

export function nextPlayer(current: number): number {
  return (current + 1) % 4
}

// ── JokerCard ────────────────────────────────────────────────────────


// ── Engine helpers (adapted for VS team mapping) ─────────────────────

/**
 * We re-use the CanastaEngine functions but post-process the state
 * to use our VS team mapping. The engine internally uses player%2 teams,
 * but we want 0+1 vs 2+3. So we use the engine as-is for the core game
 * mechanics (draw, meld, discard, etc.) but override team assignments.
 *
 * Actually, since the engine's teamOf() is baked into meldCards/pickupDiscardPile/etc,
 * we need to inline the logic with our own team mapping. Let's use the engine
 * functions but remap state before/after calls.
 *
 * Simpler approach: Use the engine directly. The engine has player%2 teams.
 * In the engine, host(0) is team 0 with player 2, and guest(1) is team 1 with player 3.
 * For VS mode we want host+guest together. Since modifying the engine would break
 * single player, this module embeds the game logic with vsTeamOf().
 */

export function sortHand(hand: Card[]): Card[] {
  return [...hand].sort((a, b) => {
    if (a.rank !== b.rank) return a.rank - b.rank
    if (a.suit < b.suit) return -1
    if (a.suit > b.suit) return 1
    return 0
  })
}

export function naturalRank(cards: Card[]): number {
  for (const card of cards) {
    if (!isWild(card)) return card.rank
  }
  return -1
}

export function countWilds(cards: Card[]): number {
  return cards.filter(isWild).length
}

export function countNaturals(cards: Card[]): number {
  return cards.filter(c => !isWild(c)).length
}

export function totalPoints(cards: Card[]): number {
  return cards.reduce((sum, c) => sum + cardPoints(c), 0)
}

export function updateMeldStatus(meld: CanastaVsMeld): CanastaVsMeld {
  const isCan = meld.cards.length >= 7
  const isNat = isCan && countWilds(meld.cards) === 0
  return { ...meld, isCanasta: isCan, isNatural: isNat }
}

export function isValidMeldAddition(meld: CanastaVsMeld, newCards: Card[]): boolean {
  const allCards = [...meld.cards, ...newCards]
  const wilds = countWilds(allCards)
  const naturals = countNaturals(allCards)
  if (naturals <= wilds) return false
  if (wilds > 3) return false
  for (const card of newCards) {
    if (!isWild(card) && card.rank !== meld.rank) return false
  }
  return true
}

// ── VS Game creation ────────────────────────────────────────────────

export function createVsCanastaGame(prevScores?: number[]): CanastaVsState {
  const deck = shuffleDeck(createDoubleDeck())
  const hands: Card[][] = [[], [], [], []]
  let idx = 0

  for (let i = 0; i < 44; i++) {
    hands[i % 4].push({ ...deck[idx++], faceUp: true })
  }

  const stock = deck.slice(idx + 1).map(c => ({ ...c, faceUp: true }))
  const discardPile = [{ ...deck[idx], faceUp: true }]

  const redThrees: Card[][] = [[], [], [], []]
  for (let p = 0; p < 4; p++) {
    let found = true
    while (found) {
      found = false
      const red3Idx = hands[p].findIndex(c => isRed3(c))
      if (red3Idx >= 0) {
        redThrees[p].push(hands[p][red3Idx])
        hands[p].splice(red3Idx, 1)
        // Draw replacements until we get a non-red-3 card
        while (stock.length > 0) {
          const replacement = stock.pop()!
          if (isRed3(replacement)) {
            redThrees[p].push(replacement)
          } else {
            hands[p].push(replacement)
            break
          }
        }
        found = true
      }
    }
    hands[p] = sortHand(hands[p])
  }

  const topCard = discardPile[0]
  const pileFrozen = isWild(topCard) || isRed3(topCard)

  return {
    hands,
    teamMelds: [],
    stock,
    discardPile,
    currentPlayer: 0,
    phase: 'draw',
    teamScores: prevScores ? [...prevScores] : [0, 0],
    redThrees,
    message: `${SEAT_NAMES[0]}'s turn — draw or pick up pile`,
    hasDrawn: false,
    selectedCards: [[], [], [], []],
    teamHasInitialMeld: [false, false],
    pileFrozen,
    roundNumber: 0,
  }
}

// ── Drawing ─────────────────────────────────────────────────────────

export function vsDrawFromStock(state: CanastaVsState): CanastaVsState {
  if (state.phase !== 'draw' || state.hasDrawn) return state
  if (state.stock.length === 0) {
    return { ...state, phase: 'roundOver', message: 'Stock exhausted — round over!' }
  }

  const newStock = [...state.stock]
  const newHands = state.hands.map(h => [...h])
  const newRedThrees = state.redThrees.map(r => [...r])
  const player = state.currentPlayer

  // Draw 2 cards, handling red 3s (auto-play and draw replacements)
  let cardsDrawn = 0
  while (cardsDrawn < 2 && newStock.length > 0) {
    const card = newStock.pop()!
    if (isRed3(card)) {
      newRedThrees[player].push(card)
      // Keep drawing — red 3s don't count toward the 2 draws
    } else {
      newHands[player].push(card)
      cardsDrawn++
    }
  }

  newHands[player] = sortHand(newHands[player])
  const roundOver = newStock.length === 0
  const nextPhase: Phase = roundOver && newHands[player].length === 0 ? 'roundOver' : 'meld'

  return {
    ...state,
    hands: newHands,
    stock: newStock,
    redThrees: newRedThrees,
    phase: nextPhase,
    hasDrawn: true,
    message: `${SEAT_NAMES[player]} drew 2 cards`,
  }
}

// ── Picking up discard pile ─────────────────────────────────────────

export function vsPickupDiscardPile(state: CanastaVsState, player: number, meldCardIndices: number[]): CanastaVsState {
  if (state.phase !== 'draw' || state.hasDrawn) return state
  if (state.currentPlayer !== player) return state
  if (state.discardPile.length === 0) return state

  const topCard = state.discardPile[state.discardPile.length - 1]
  if (isBlack3(topCard)) return state

  const team = vsTeamOf(player)
  const hand = state.hands[player]
  const meldCards2 = meldCardIndices.map(i => hand[i]).filter(Boolean)

  const needNaturalPair = state.pileFrozen || !state.teamHasInitialMeld[team]
  if (needNaturalPair) {
    const naturalMatches = meldCards2.filter(c => !isWild(c) && c.rank === topCard.rank)
    if (naturalMatches.length < 2) return state
  } else {
    const combined = [...meldCards2, topCard]
    if (combined.length < 3) return state
    if (!isValidNewMeld(combined)) return state
  }

  if (!state.teamHasInitialMeld[team]) {
    const combined = [...meldCards2, topCard]
    const meldPts = totalPoints(combined)
    const req = getInitialMeldReq(state.teamScores[team])
    if (meldPts < req) return state
  }

  const newHands = state.hands.map(h => [...h])
  const indicesToRemove = new Set(meldCardIndices)
  newHands[player] = newHands[player].filter((_, i) => !indicesToRemove.has(i))
  const restOfPile = state.discardPile.slice(0, -1)
  newHands[player].push(...restOfPile)
  newHands[player] = sortHand(newHands[player])

  const newMeldCards = [...meldCards2, topCard]
  const rank = naturalRank(newMeldCards)
  const newMeld = updateMeldStatus({
    cards: newMeldCards,
    rank,
    team,
    isCanasta: false,
    isNatural: false,
  })

  const existingIdx = state.teamMelds.findIndex(m => m.team === team && m.rank === rank)
  let newTeamMelds: CanastaVsMeld[]
  if (existingIdx >= 0) {
    newTeamMelds = state.teamMelds.map((m, i) => {
      if (i !== existingIdx) return m
      return updateMeldStatus({ ...m, cards: [...m.cards, ...newMeldCards] })
    })
  } else {
    newTeamMelds = [...state.teamMelds, newMeld]
  }

  const newInitialMeld = [...state.teamHasInitialMeld]
  newInitialMeld[team] = true

  return {
    ...state,
    hands: newHands,
    discardPile: [],
    teamMelds: newTeamMelds,
    phase: 'meld',
    hasDrawn: true,
    pileFrozen: false,
    teamHasInitialMeld: newInitialMeld,
    message: `${SEAT_NAMES[player]} picked up the pile`,
    selectedCards: state.selectedCards.map(() => []),
  }
}

// ── Melding ─────────────────────────────────────────────────────────

export function vsMeldCards(state: CanastaVsState, player: number, cardIndices: number[], targetMeldIdx?: number): CanastaVsState {
  if (state.phase !== 'meld' || !state.hasDrawn) return state
  if (state.currentPlayer !== player) return state

  const team = vsTeamOf(player)
  const hand = state.hands[player]
  const cards = cardIndices.map(i => hand[i]).filter(Boolean)
  if (cards.length === 0) return state

  let newTeamMelds: CanastaVsMeld[]
  const newInitialMeld = [...state.teamHasInitialMeld]

  if (targetMeldIdx !== undefined) {
    const meld = state.teamMelds[targetMeldIdx]
    if (!meld || meld.team !== team) return state
    if (!isValidMeldAddition(meld, cards)) return state

    newTeamMelds = state.teamMelds.map((m, i) => {
      if (i !== targetMeldIdx) return m
      return updateMeldStatus({ ...m, cards: [...m.cards, ...cards] })
    })
  } else {
    if (!isValidNewMeld(cards)) return state

    if (!state.teamHasInitialMeld[team]) {
      const req = getInitialMeldReq(state.teamScores[team])
      const meldPts = totalPoints(cards)
      if (meldPts < req) return state
      newInitialMeld[team] = true
    }

    const rank = naturalRank(cards)
    const existingIdx = state.teamMelds.findIndex(m => m.team === team && m.rank === rank)
    if (existingIdx >= 0) {
      if (!isValidMeldAddition(state.teamMelds[existingIdx], cards)) return state
      newTeamMelds = state.teamMelds.map((m, i) => {
        if (i !== existingIdx) return m
        return updateMeldStatus({ ...m, cards: [...m.cards, ...cards] })
      })
    } else {
      const newMeld = updateMeldStatus({ cards, rank, team, isCanasta: false, isNatural: false })
      newTeamMelds = [...state.teamMelds, newMeld]
    }
  }

  const newHands = state.hands.map(h => [...h])
  const indicesToRemove = new Set(cardIndices)
  newHands[player] = newHands[player].filter((_, i) => !indicesToRemove.has(i))

  return {
    ...state,
    hands: newHands,
    teamMelds: newTeamMelds,
    teamHasInitialMeld: newInitialMeld,
    message: `${SEAT_NAMES[player]} melded`,
    selectedCards: state.selectedCards.map(() => []),
  }
}

// ── Discarding ──────────────────────────────────────────────────────

export function vsDiscard(state: CanastaVsState, player: number, cardIndex: number): CanastaVsState {
  if (!state.hasDrawn) return state
  if (state.currentPlayer !== player) return state

  const hand = state.hands[player]
  const card = hand[cardIndex]
  if (!card) return state

  const newHands = state.hands.map(h => [...h])
  newHands[player].splice(cardIndex, 1)
  const newDiscardPile = [...state.discardPile, card]
  const newPileFrozen = state.pileFrozen || isWild(card)
  const next = nextPlayer(player)

  // Check going out
  if (newHands[player].length === 0) {
    const team = vsTeamOf(player)
    const hasCanasta = state.teamMelds.some(m => m.team === team && m.isCanasta)
    if (hasCanasta) {
      return vsResolveRound({
        ...state, hands: newHands, discardPile: newDiscardPile, pileFrozen: newPileFrozen,
      }, player)
    }
  }

  if (state.stock.length === 0 && newHands[player].length === 0) {
    return vsResolveRound({
      ...state, hands: newHands, discardPile: newDiscardPile, pileFrozen: newPileFrozen,
    }, player)
  }

  return {
    ...state,
    hands: newHands,
    discardPile: newDiscardPile,
    pileFrozen: newPileFrozen,
    currentPlayer: next,
    phase: 'draw',
    hasDrawn: false,
    selectedCards: state.selectedCards.map(() => []),
    message: `${SEAT_NAMES[next]}'s turn`,
  }
}

// ── Going out ───────────────────────────────────────────────────────

export function vsGoOut(state: CanastaVsState, player: number): CanastaVsState {
  if (state.phase !== 'meld' || !state.hasDrawn) return state
  if (state.currentPlayer !== player) return state

  const team = vsTeamOf(player)
  const hasCanasta = state.teamMelds.some(m => m.team === team && m.isCanasta)
  if (!hasCanasta) return state
  if (state.hands[player].length > 0) return state

  return vsResolveRound(state, player)
}

// ── Round resolution ────────────────────────────────────────────────

export function vsScoreRound(state: CanastaVsState): number[] {
  const scores = [0, 0]

  for (const meld of state.teamMelds) {
    scores[meld.team] += totalPoints(meld.cards)
    if (meld.isCanasta) {
      scores[meld.team] += meld.isNatural ? NATURAL_CANASTA_BONUS : MIXED_CANASTA_BONUS
    }
  }

  // Red 3 bonuses
  for (let team = 0; team < 2; team++) {
    const teamPlayers = team === 0 ? [0, 1] : [2, 3]
    const teamRed3Count = teamPlayers.reduce((sum, p) => sum + state.redThrees[p].length, 0)

    if (teamRed3Count > 0) {
      const hasMelds = state.teamHasInitialMeld[team] || state.teamMelds.some(m => m.team === team)
      if (hasMelds) {
        scores[team] += teamRed3Count === 4 ? ALL_RED_3S_BONUS : teamRed3Count * RED_3_BONUS
      } else {
        scores[team] -= teamRed3Count === 4 ? ALL_RED_3S_BONUS : teamRed3Count * RED_3_BONUS
      }
    }
  }

  // Subtract unmelded hand cards
  for (let p = 0; p < 4; p++) {
    const team = vsTeamOf(p)
    scores[team] -= totalPoints(state.hands[p])
  }

  return scores
}

export function vsResolveRound(state: CanastaVsState, goingOutPlayer: number): CanastaVsState {
  const roundScores = vsScoreRound(state)
  const goingOutTeam = vsTeamOf(goingOutPlayer)
  roundScores[goingOutTeam] += GOING_OUT_BONUS

  const newScores = [
    state.teamScores[0] + roundScores[0],
    state.teamScores[1] + roundScores[1],
  ]

  const gameOver = newScores[0] >= WINNING_SCORE || newScores[1] >= WINNING_SCORE
  if (gameOver) {
    const winner = newScores[0] >= newScores[1] ? 0 : 1
    return {
      ...state,
      teamScores: newScores,
      phase: 'gameOver',
      message: winner === 0 ? 'Your team wins!' : 'AI team wins!',
    }
  }

  return {
    ...state,
    teamScores: newScores,
    phase: 'roundOver',
    message: `Round over! ${VS_TEAM_NAMES[0]}: ${newScores[0]} | ${VS_TEAM_NAMES[1]}: ${newScores[1]}`,
  }
}

// ── AI ──────────────────────────────────────────────────────────────

export function vsAiTurn(state: CanastaVsState): CanastaVsState {
  const player = state.currentPlayer
  if (player < 2) return state // not AI

  // Draw
  let current = vsDrawFromStock(state)
  if (current.phase === 'roundOver' || current.phase === 'gameOver') return current

  // Meld — try adding to existing team melds first
  current = vsAiAttemptMelds(current)

  // Try going out
  const team = vsTeamOf(player)
  const hasCanasta = current.teamMelds.some(m => m.team === team && m.isCanasta)
  if (hasCanasta && current.hands[player].length === 0) {
    return vsGoOut(current, player)
  }

  // Discard
  if (current.hands[player].length === 0) {
    if (hasCanasta) return vsGoOut(current, player)
    return {
      ...current,
      currentPlayer: nextPlayer(player),
      phase: 'draw',
      hasDrawn: false,
      message: `${SEAT_NAMES[nextPlayer(player)]}'s turn`,
    }
  }

  const discardIdx = vsAiChooseDiscard(current)
  return vsDiscard(current, player, discardIdx)
}

export function vsAiAttemptMelds(state: CanastaVsState): CanastaVsState {
  const player = state.currentPlayer
  const team = vsTeamOf(player)
  let current = state

  // Add to existing team melds
  let changed = true
  while (changed) {
    changed = false
    const hand = current.hands[player]
    for (const meld of current.teamMelds) {
      if (meld.team !== team) continue
      for (let i = hand.length - 1; i >= 0; i--) {
        const card = hand[i]
        if (!isWild(card) && card.rank === meld.rank) {
          const meldIdx = current.teamMelds.indexOf(meld)
          const next = vsMeldCards(current, player, [i], meldIdx)
          if (next !== current) {
            current = next
            changed = true
            break
          }
        }
      }
      if (changed) break
    }
  }

  // Try new melds
  changed = true
  while (changed) {
    changed = false
    const hand = current.hands[player]
    const rankGroups = new Map<number, number[]>()
    for (let i = 0; i < hand.length; i++) {
      const card = hand[i]
      if (isWild(card) || isRed3(card) || isBlack3(card)) continue
      const indices = rankGroups.get(card.rank) || []
      indices.push(i)
      rankGroups.set(card.rank, indices)
    }

    for (const [, indices] of rankGroups) {
      if (indices.length >= 3) {
        const existingMeldIdx = current.teamMelds.findIndex(
          m => m.team === team && m.rank === current.hands[player][indices[0]].rank
        )
        if (existingMeldIdx >= 0) {
          const next = vsMeldCards(current, player, indices, existingMeldIdx)
          if (next !== current) { current = next; changed = true; break }
        } else {
          const next = vsMeldCards(current, player, indices.slice(0, 3))
          if (next !== current) { current = next; changed = true; break }
        }
      }
    }
  }

  return current
}

export function vsAiChooseDiscard(state: CanastaVsState): number {
  const player = state.currentPlayer
  const hand = state.hands[player]
  if (hand.length === 0) return -1

  const rankCounts = new Map<number, number>()
  for (const card of hand) {
    if (!isWild(card)) {
      rankCounts.set(card.rank, (rankCounts.get(card.rank) || 0) + 1)
    }
  }

  let bestIdx = 0
  let bestScore = Infinity

  for (let i = 0; i < hand.length; i++) {
    const card = hand[i]
    if (isWild(card)) continue

    let score: number
    if (isBlack3(card)) {
      score = -100
    } else {
      const count = rankCounts.get(card.rank) || 0
      if (count === 1) score = cardPoints(card)
      else if (count === 2) score = cardPoints(card) * 20
      else score = cardPoints(card) * 50
    }

    if (score < bestScore) {
      bestScore = score
      bestIdx = i
    }
  }

  return bestIdx
}
