// @vitest-environment jsdom
import { describe, expect, it, vi } from 'vitest'
import { throwPath } from './crystal'
import { rollDie } from '../log/DiceStrip'

describe('Table throws', () => {
  it('banks, returns and comes to rest regardless of throw style', () => {
    for (const style of [0, .28, .56, .99]) {
      for (const side of [120, 1080]) {
        const throwAt = (t: number) => throwPath(t, 1200 - side, 600, side, style)
        expect(throwAt(.38 + .18 * style).x).toBeCloseTo(side)
        expect(throwAt(1).x).toBeCloseTo(600)
        expect(throwAt(1).lift).toBeCloseTo(0)
        expect(throwAt(1).spin).toBeCloseTo(0)
        for (let i = 0; i <= 100; ++i) {
          const { x, lift } = throwAt(i / 100)
          expect(x).toBeGreaterThanOrEqual(120 - 1e-6)
          expect(x).toBeLessThanOrEqual(1080 + 1e-6)
          expect(lift).toBeGreaterThanOrEqual(0)
        }
      }
    }
  })
  it('rejects the biased tail then maps equal-sized groups onto every face, including d100', () => {
    const mock = vi.spyOn(crypto, 'getRandomValues')
    let value = 0
    mock.mockImplementation(array => {
      (array as Uint32Array)[0] = value++
      return array
    })
    try {
      for (const sides of [4, 6, 8, 10, 12, 20, 100]) {
        value = 0
        const counts = Array<number>(sides).fill(0)
        for (let i = 0; i < sides * 10; i++) counts[rollDie(sides) - 1]++
        expect(counts).toEqual(Array(sides).fill(10))
      }
      value = 0xffffffff
      expect(rollDie(20)).toEqual(1)
      expect(value).toEqual(0x100000001)
    } finally {
      mock.mockRestore()
    }
  })
})
