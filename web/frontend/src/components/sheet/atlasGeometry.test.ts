// @vitest-environment jsdom
import { describe, expect, it, vi } from 'vitest'
import type { MapDataPayload } from '../../types/map'
import fixture from './__fixtures__/mapDataMidReveal.json'
import { frameDiscoveries, mapSites, screenSites, trails, terrain } from './atlasGeometry'
import { FULL_VB, structuralKey, wirePanZoom } from './useMapPanZoom'

function chart() {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
  svg.setAttribute('viewBox', '0 0 1200 900')
  svg.innerHTML =
    '<g data-room="A01" data-anchor="610,410"/><g data-room="A02" data-anchor="875,430"/><g data-room="A03" data-anchor="620,700"/><g data-room="A04" data-anchor="720,380"/>'
  return svg
}

describe('shared illustrated map', () => {
  it('requires explicit discovery even when a stale name and an anchor remain', () => {
    const svg = chart()
    const data: MapDataPayload = { ...fixture, revealed: ['A01', 'A03'] }
    const pins = mapSites(data, svg)
    expect(pins.map((p) => p.room.id)).toEqual(['A01', 'A03'])
    expect(trails(pins)).toHaveLength(1)
    expect(trails(mapSites({ ...data, revealed: [] }, svg))).toEqual([])
  })
  it('keeps the chart frame and centers discovered places on different aspect ratios', () => {
    const svg = chart()
    expect(frameDiscoveries(fixture, svg, FULL_VB, true)).toBe(FULL_VB)
    const view = frameDiscoveries(fixture, svg, FULL_VB, false)
    for (const [w, h] of [
      [320, 330],
      [530, 270],
      [960, 620],
    ]) {
      const sites = screenSites(mapSites(fixture, svg), view, w, h)
      expect(sites.every((p) => p.x > 30 && p.x < w - 30 && p.y > 30 && p.y < h - 30)).toBe(true)
    }
  })
  it('rebuilds for a coordinate or grid correction and omits rooms without an anchor', () => {
    const data = structuredClone(fixture)
    data.map.rooms[0].coordinates = 'X3Y1'
    expect(structuralKey(data)).not.toBe(structuralKey(fixture))
    data.map.rooms[0].coordinates = fixture.map.rooms[0].coordinates
    data.map.grid.rows += 1
    expect(structuralKey(data)).not.toBe(structuralKey(fixture))
    expect(mapSites({ ...fixture, revealed: ['A05', 'A06'] }, chart())).toEqual([])
  })
  it('uses projected area metadata for terrain', () => {
    expect(['forest', 'dungeon', 'town', 'ruins', 'bog'].map((areaType) => terrain({ areaType }))).toEqual([
      'wood',
      'dungeon',
      'town',
      'ruins',
      'marsh',
    ])
  })
  it('pinches around the midpoint and stops after cancellation', () => {
    const stage = document.createElement('div'),
      svg = chart()
    Object.defineProperty(svg, 'clientWidth', { value: 600 })
    const onChange = vi.fn()
    const off = wirePanZoom(stage, () => svg, onChange)
    const point = (type: string, pointerId: number, clientX: number) =>
      stage.dispatchEvent(new PointerEvent(type, { pointerId, clientX, clientY: 225 }))
    point('pointerdown', 1, 250)
    point('pointerdown', 2, 350)
    point('pointermove', 1, 200)
    point('pointermove', 2, 400)
    expect(onChange).toHaveBeenLastCalledWith({ x: 300, y: 225, w: 600, h: 450 })
    point('pointercancel', 1, 200)
    point('pointerup', 2, 400)
    point('pointermove', 1, 30)
    expect(onChange).toHaveBeenCalledTimes(2)
    off()
  })
})
