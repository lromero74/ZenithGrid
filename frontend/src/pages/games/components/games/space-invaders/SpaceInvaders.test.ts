import { describe, expect, test } from 'vitest'
import {
  ALIEN_SPRITES,
  PLAYER_SPRITE,
  UFO_SPRITE,
} from './SpaceInvaders'

function frameSize(frame: number[][]): { width: number; height: number } {
  return { width: frame[0]?.length ?? 0, height: frame.length }
}

describe('Space Invaders sprite art', () => {
  test('alien sprites are compact pixel art frames', () => {
    for (const spriteSet of Object.values(ALIEN_SPRITES)) {
      expect(spriteSet).toHaveLength(2)
      for (const frame of spriteSet) {
        expect(frameSize(frame)).toEqual({ width: 10, height: 8 })
      }
    }
  })

  test('player sprite is a squat cannon with a centered turret', () => {
    expect(frameSize(PLAYER_SPRITE)).toEqual({ width: 10, height: 5 })
    expect(PLAYER_SPRITE[0][4]).toBe(1)
    expect(PLAYER_SPRITE[2][4]).toBe(1)
    expect(PLAYER_SPRITE[3][0]).toBe(1)
    expect(PLAYER_SPRITE[3][9]).toBe(1)
  })

  test('ufo sprite is flatter than it is tall', () => {
    expect(frameSize(UFO_SPRITE)).toEqual({ width: 12, height: 5 })
    expect(UFO_SPRITE[1][5]).toBe(2)
    expect(UFO_SPRITE[2][2]).toBe(1)
    expect(UFO_SPRITE[2][9]).toBe(1)
  })
})
