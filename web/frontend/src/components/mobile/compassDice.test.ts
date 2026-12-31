// @vitest-environment jsdom
import { describe, expect, it, vi } from 'vitest'
import { tableThrow } from './tableRoll'
import { rollDie } from '../log/DiceStrip'

describe('Table throws', () => {
  it('rolls over both axes, banks and stops on the chosen face in the middle', () => {
    for (const style of [0, .28, .56, .99]) {
      const pose = tableThrow([{ sides: 20, face: 17 }], 1260, 780, false, style)
      const path = Array.from({ length: 241 }, (_, i) => pose(i / 240)[0])
      const xs = path.map(p => p.x)
      const ys = path.map(p => p.y)
      expect(Math.max(...xs) - Math.min(...xs)).toBeGreaterThan(600)
      expect(Math.max(...ys) - Math.min(...ys)).toBeGreaterThan(220)
      expect(path.some(p => Math.min(p.x, 1260 - p.x) < 1.05 * p.radius)).toBe(true)
      expect(path.every(p => p.face === 17)).toBe(true)
      expect(pose(1)[0]).toMatchObject({ x: 630, lift: 0, rotation: [0, 0, 0, 1] })
      expect(pose(.12)[0].lift).toBeGreaterThan(0)
      expect(pose(.62)[0].lift).toBe(0)
      // Angular travel follows the distance rolled along the felt.
      const a = path[134], b = path[135]
      const dot = a.rotation.reduce((sum, value, i) => sum + value * b.rotation[i], 0)
      const angle = 2 * Math.acos(dot)
      expect(angle * a.radius * .85).toBeCloseTo(Math.hypot(b.x - a.x, b.y - a.y), 5)
    }
  })

  it('keeps separate dice on the table throughout crowded throws and story checks', () => {
    for (const [count, check] of [[2, true], [1, true], [2, false], [6, false], [12, false]] as const) {
      const w = check ? 1200 : 1260, h = check ? 282 : 780
      const dice = Array.from({ length: count }, (_, i) => ({ sides: check ? 20 : 6, face: i % 6 + 1 }))
      for (const style of [.02, .48, .86]) {
        const pose = tableThrow(dice, w, h, check, style)
        let closest = Infinity, edge = Infinity
        for (let j = 0; j <= 240; j++) {
          const all = pose(j / 240)
          for (const [i, a] of all.entries()) {
            edge = Math.min(edge, Math.min(a.x, w - a.x, a.y, h - a.y) / a.radius)
            for (const b of all.slice(i + 1)) closest = Math.min(closest, Math.hypot(a.x - b.x, a.y - b.y) / a.radius)
          }
        }
        expect(edge).toBeGreaterThan(1)
        expect(closest).toBeGreaterThanOrEqual(2)
        expect(pose(1)).toEqual(tableThrow(dice, w, h, check, 0, false)(0))
      }
    }
  })

  it('shows the same percentile pair with motion on or off', () => {
    for (const [face, tens, units] of [[100, '00', 0], [7, '00', 7], [90, '90', 0]] as const) {
      const dice = [{ sides: 100, face }]
      const instant = tableThrow(dice, 1260, 780, false, 0, false)(0)
      expect(instant.map(d => d.face)).toEqual([tens, units])
      expect(tableThrow(dice, 1260, 780, false, .6)(1)).toEqual(instant)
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
