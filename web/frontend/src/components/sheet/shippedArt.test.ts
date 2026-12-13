import { readFileSync, readdirSync, existsSync } from 'node:fs'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'
import { terrain as surfaceFor } from './atlasGeometry'
import { shippedSite, shippedTerrain, storyBackdrop } from './shippedArt'
import type { MapRoom } from '../../types/map'

const modules = ['The_Thornwood_Watch', 'Keep_of_Doom']
const root = join(process.cwd(), '../../modules')
const read = (name: string) => JSON.parse(readFileSync(name, 'utf8'))
type Room = MapRoom & { coordinates: string }
const edges = (rooms: Room[]) =>
  new Set(rooms.flatMap((r) => r.connections.map((other) => [r.id, other].sort().join('/'))))

describe('shipped adventure art', () => {
  it('does not match an unrelated world by short id or reveal unnamed places', () => {
    const a = { areaId: 'HH001', areaName: "Harrow's Hollow" }
    const room = { id: 'A01', connections: [], coordinates: null, name: "Harrow's Hollow General Store" }
    expect(shippedSite(a, room)).toBeTruthy()
    expect(shippedSite(a, { ...room, name: undefined })).toBeUndefined()
    expect(shippedSite(a, { ...room, name: 'Different market' })).toBeUndefined()
    expect(shippedTerrain({ ...a, areaName: 'Another village' }, 'town')).toBeUndefined()
    expect(storyBackdrop({ currentArea: 'Harrow’s Hollow', currentAreaId: 'HH001' })).toBeTruthy()
    expect(storyBackdrop(null)).toBeUndefined()
  })

  it('keeps the shipped area scenes independent of the fallback terrain', () => {
    const town = { areaId: 'HH001', areaName: "Harrow's Hollow" }
    const keep = { areaId: 'TCD001', areaName: 'The Cursed Dungeons' }
    const meadow = shippedTerrain(town, 'town')
    const plateau = shippedTerrain(keep, 'dungeon')
    expect(meadow).toBeTruthy()
    expect(plateau).toBeTruthy()
    expect(meadow).not.toBe(plateau)
    expect(shippedTerrain(town, 'earth')).toBe(meadow)
    expect(shippedTerrain(keep, 'cavern')).toBe(plateau)
  })

  // A standalone frontend checkout may not include the engine's module fixtures.
  it.skipIf(!existsSync(join(root, modules[0], 'areas')))(
    'covers each shipped location, map and Story background',
    () => {
      const sites = new Set<string>()
      const skies = new Set<string>()
      const terrain = new Set<string>()
      for (const mod of modules) {
        const base = join(root, mod)
        for (const file of readdirSync(join(base, 'areas')).filter((n) => n.endsWith('_BU.json'))) {
          const area = read(join(base, 'areas', file))
          const { areaId, areaName } = area
          const ground = shippedTerrain(area, surfaceFor(area))
          const story = storyBackdrop({ currentArea: areaName, currentAreaId: areaId })
          expect(ground, areaName).toBeTruthy()
          // A missing area painting would change with the generic fallback.
          const alternate = surfaceFor(area) === 'town' ? 'dungeon' : 'town'
          expect(shippedTerrain(area, alternate), areaName).toBe(ground)
          expect(story, areaName).toBeTruthy()
          terrain.add(ground!)
          skies.add(JSON.stringify(story))
          const copy = read(join(base, 'map_' + file))
          const rooms: Room[] = area.map.rooms
          const locations = new Map<string, string>(
            area.locations.map((loc: { locationId: string; name: string }) => [loc.locationId, loc.name]),
          )
          expect(new Set(rooms.map((r) => r.id))).toEqual(new Set(locations.keys()))
          expect(edges(rooms)).toEqual(edges(copy.rooms))
          for (const map of [area.map, copy]) {
            expect(map.totalRooms).toBe(locations.size)
            expect(new Set(map.layout.flat().filter((x: string) => x.trim()))).toEqual(
              new Set(locations.keys()),
            )
            const coords = (rows: Room[]) => Object.fromEntries(rows.map((r) => [r.id, r.coordinates]))
            expect(coords(map.rooms)).toEqual(coords(rooms))
            const points = rooms.map((r) =>
              r.coordinates
                .match(/^X(\d+)Y(\d+)$/)!
                .slice(1)
                .map(Number),
            )
            const left = Math.min(...points.map((p) => p[0])),
              top = Math.min(...points.map((p) => p[1]))
            points.forEach(([x, y], i) => expect(map.layout[y - top][x - left], areaName).toBe(rooms[i].id))
          }
          for (const room of rooms) {
            const name = locations.get(room.id)
            const file = shippedSite(area, { ...room, name })
            expect(file, name).toBeTruthy()
            expect(sites.has(file!), name).toBe(false)
            sites.add(file!)
          }
        }
      }
      expect(terrain.size).toBe(8)
      expect(skies.size).toBe(8)
      expect(sites.size).toBe(53)
    },
  )
})
