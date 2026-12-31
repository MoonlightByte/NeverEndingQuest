// @vitest-environment jsdom
import { describe, expect, it, vi } from 'vitest'
import type { MapDataPayload } from '../../types/map'
import fixture from './__fixtures__/mapDataMidReveal.json'
import {
  clearingRadius,
  fullyExplored,
  mapGeometry,
  landmark,
  trailheads,
  unexploredExits,
  frameDiscoveries,
  mapSites,
  screenSites,
  trails,
  terrain,
} from './atlasGeometry'
import { FULL_VB, structuralKey, wirePanZoom } from './useMapPanZoom'

function chart() {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
  svg.setAttribute('viewBox', '0 0 1200 900')
  svg.innerHTML =
    '<g data-room="A01" data-anchor="610,410"/><g data-room="A02" data-anchor="875,430"/><g data-room="A03" data-anchor="620,700"/><g data-room="A04" data-anchor="720,380"/>'
  return svg
}

describe('shared illustrated map', () => {
  it('keeps a clearing short of the nearest unrevealed anchor even on an irregular grid', () => {
    const [store, square] = mapSites(fixture, chart())
    expect(store.radius).toBeGreaterThan(0)
    expect(store.radius).toBeLessThan(Math.hypot(720 - store.x, 380 - store.y))
    expect(square.radius).toBeLessThan(Math.hypot(720 - square.x, 380 - square.y))
    expect(clearingRadius({ ...fixture.map.grid, cols: 18 })).toBeLessThan(store.radius)
    expect(clearingRadius(undefined)).toBeGreaterThan(0)
  })
  it('requires every room and no outstanding discoveries before lifting the last fog', () => {
    const revealed = fixture.map.rooms.map((room) => room.id)
    expect(fullyExplored({ ...fixture, revealed })).toBe(false)
    expect(fullyExplored({ ...fixture, undiscoveredCount: 0 })).toBe(false)
    expect(fullyExplored({ ...fixture, revealed, undiscoveredCount: 0 })).toBe(true)
    expect(fullyExplored({ ...fixture, revealed, undiscoveredCount: undefined })).toBe(true)
  })
  it('requires explicit discovery even when a stale name and an anchor remain', () => {
    const svg = chart()
    const data: MapDataPayload = { ...fixture, revealed: ['A01', 'A03'] }
    const pins = mapSites(data, svg)
    expect(pins.map((p) => p.room.id)).toEqual(['A01', 'A03'])
    expect(trails(pins)).toHaveLength(1)
    expect(trails(mapSites({ ...data, revealed: [] }, svg))).toEqual([])
  })
  it('counts distinct exits per origin, without naming a destination or following it further', () => {
    const data = structuredClone(fixture)
    data.map.rooms[0].connections.push('A04', 'absent')
    data.map.rooms[3].connections.push('A06')
    expect([...unexploredExits(data)]).toEqual([
      ['A01', ['A04', 'A05']],
      ['A03', ['A05', 'A06']],
    ])
    const svg = chart()
    const bearings = () =>
      trailheads(mapGeometry(data, svg), mapSites(data, svg), FULL_VB, 1200, 900, 42, 'A01')
    expect(bearings()).toHaveLength(1)
    expect(bearings()[0].x).toBeGreaterThan(610)
    expect(bearings()[0].x).toBeLessThan(720)
    expect(bearings()[0].y).toBeLessThan(410)
    data.revealed.push('A04')
    expect(bearings()).toHaveLength(0)
    data.revealed = []
    expect(unexploredExits(data).size).toBe(0)
  })
  it('keeps a short sand trail visible without drawing the hidden room', () => {
    const svg = chart()
    const frontier = mapGeometry(fixture, svg)
    const pins = screenSites(frontier.sites, FULL_VB, 320, 330)
    const stubs = trailheads(frontier, pins, FULL_VB, 320, 330, 48, 'A02', true)
    expect(stubs.map(s => s.from)).toEqual(['A01'])
    expect(stubs[0].x).toBeGreaterThan(610 * 320 / 1200)
    expect(stubs[0].x).toBeLessThan(720 * 320 / 1200)
    expect(pins.map(p => p.room.id)).not.toContain('A04')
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
  it.each([
    ['town', 'urban streets and buildings', 'town'],
    ['city', 'dirt streets', 'earth'],
    ['settlement', 'unpaved lanes', 'earth'],
    ['hamlet', 'packed earth', 'earth'],
    ['village', 'cobbled market square', 'town'],
    ['rural settlement', 'open fields', 'earth'],
    ['forest', 'dirt trails', 'wood'],
    ['underground', 'city sewers', 'dungeon'],
    ['dungeon', 'underground stone passages, cells, and chambers', 'dungeon'],
    ['crypt', 'catacombs beneath the town', 'dungeon'],
    ['cave', 'limestone and clay', 'cavern'],
    ['dungeon', 'natural caverns', 'cavern'],
    ['underground', 'packed earth and shale', 'cavern'],
    ['cavern', 'paved flagstones', 'dungeon'],
    ['wilderness', 'bare rock and dirt trails', 'wood'],
  ])('selects the ground for %s with %s', (areaType, terrainText, expected) => {
    expect(terrain({ areaType, terrain: terrainText })).toBe(expected)
  })
  it('chooses built-in landmark art by type when a generated place has no custom name match', () => {
    const place = (type: string) =>
      landmark({ id: 'R', name: 'Bracken', type, coordinates: 'X1Y1', connections: [] })
    expect(['tower', 'shop', 'cavern', 'shrine', 'unknown'].map(place)).toEqual([10, 6, 8, 11, 3])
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
