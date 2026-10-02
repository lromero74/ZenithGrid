export type Rgb = readonly [number, number, number]

export const FIRE: readonly Rgb[] = [
  [6, 40, 20], [10, 61, 28], [20, 83, 45], [21, 128, 61], [34, 197, 94],
  [74, 222, 128], [163, 230, 53], [217, 249, 157], [247, 254, 231],
]
export const ICE: readonly Rgb[] = [
  [6, 16, 40], [11, 34, 72], [26, 66, 118], [52, 112, 172],
  [96, 176, 222], [150, 213, 244], [205, 238, 252], [244, 251, 255],
]
/** Tailwind red-500: today's loss colour, the base the ice cross-fades from. */
export const RED: Rgb = [239, 68, 68]
/** FIRE[4] is green-500, today's profit fill. */
export const GREEN: Rgb = FIRE[4]

export const BAYER: readonly number[] = [0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5]

export function mixColor(a: Rgb, b: Rgb, t: number): Rgb {
  return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t]
}

/** Pick a palette step for value v, nudged by a Bayer-dither threshold. */
export function pick(pal: readonly Rgb[], v: number, th: number): Rgb {
  const i = Math.floor((v + th) * (pal.length - 1) + 0.5)
  return pal[i < 0 ? 0 : i > pal.length - 1 ? pal.length - 1 : i]
}

export function bayerThreshold(x: number, y: number, amp: number): number {
  return (BAYER[(y & 3) * 4 + (x & 3)] / 16 - 0.5) * amp
}
