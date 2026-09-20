import { describe, test, expect } from 'vitest'
import { sortHand, type Card } from './cardUtils'

function card(rank: number, suit: Card['suit']): Card {
  return { rank, suit, faceUp: true }
}

describe('sortHand', () => {
  test('sorts by suit (clubs, diamonds, hearts, spades) then rank, ace low', () => {
    const hand = [
      card(13, 'spades'),
      card(1, 'hearts'),
      card(5, 'clubs'),
      card(10, 'diamonds'),
    ]
    const sorted = sortHand(hand)
    expect(sorted.map(c => [c.suit, c.rank])).toEqual([
      ['clubs', 5],
      ['diamonds', 10],
      ['hearts', 1],
      ['spades', 13],
    ])
  })

  test('aceHigh puts aces above kings within a suit', () => {
    const hand = [card(1, 'spades'), card(13, 'spades'), card(2, 'spades')]
    expect(sortHand(hand, true).map(c => c.rank)).toEqual([2, 13, 1])
    expect(sortHand(hand).map(c => c.rank)).toEqual([1, 2, 13])
  })

  test('does not mutate the input hand', () => {
    const hand = [card(13, 'spades'), card(2, 'clubs')]
    sortHand(hand, true)
    expect(hand.map(c => c.rank)).toEqual([13, 2])
  })
})
