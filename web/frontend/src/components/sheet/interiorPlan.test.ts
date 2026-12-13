import { existsSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { expect, it } from 'vitest'
import type { MapDataPayload, MapRoom } from '../../types/map'
import { SIZE } from './interiorArt'
import { floorTile, interiorPlan, interiorView } from './interiorPlan'

function custom(): MapDataPayload {
  // The two upper rooms share a wall but no passage. Shift the grid origin
  // and scramble room order to guard against array-based placement.
  const rooms: MapRoom[] = [
    { id: 'C', name: 'Study', type: 'study', coordinates: 'X7Y3', connections: ['A', 'D'] },
    { id: 'B', name: 'Chapel', type: 'chapel', coordinates: 'X8Y2', connections: ['D'] },
    { id: 'A', name: 'Crypt', type: 'crypt', coordinates: 'X7Y2', connections: ['C'] },
    { id: 'D', name: 'Hall', type: 'hall', coordinates: 'X8Y3', connections: ['B', 'C'] },
  ]
  return {
    areaId: 'Z',
    areaName: 'West Abbey',
    area: { areaType: 'ruined monastery' },
    map: { mapId: 'Z', mapName: 'West Abbey', rooms, grid: { originX: 7, originY: 2, cols: 2, rows: 2 } },
    revealed: rooms.map((r) => r.id),
    currentLocationId: 'A',
  }
}

// Mirror the server projection. Outside the first unseen neighbor there is
// no location, coordinate or connection to plan against.
function project(data: MapDataPayload, revealed: string[]): MapDataPayload {
  const rooms = data.map.rooms.map((room) => {
    if (revealed.includes(room.id)) return room
    const connections = room.connections.filter((id) => revealed.includes(id))
    return { id: room.id, connections, coordinates: connections.length ? room.coordinates : null }
  })
  return { ...data, revealed, currentLocationId: revealed[0], map: { ...data.map, rooms } }
}

function checkReveals(data: MapDataPayload, painted: boolean) {
  const source = data.map.rooms
  for (let bits = 1; bits < 2 ** source.length; bits++) {
    const shown = source.filter((_, i) => bits & (1 << i))
    const ids = shown.map((r) => r.id)
    const payload = project(data, ids)
    const plan = interiorPlan(payload)!
    expect(!!plan.art).toBe(painted)
    expect(plan.rooms.map((r) => r.room.id)).toEqual(ids)
    expect(plan.complete).toBe(shown.length === source.length)
    const exits = shown.flatMap((room) =>
      room.connections.flatMap((id) =>
        !ids.includes(id) ? [room.id + '/?'] : room.id < id ? [room.id + '/' + id] : [],
      ),
    )
    expect(plan.doors.map((d) => d.from + '/' + (d.to ?? '?')).sort()).toEqual(exits.sort())
    expect(new Set(plan.doors.map((d) => d.x + ',' + d.y)).size).toBe(exits.length)
    const view = interiorView(payload)!
    for (const r of [...plan.rooms, ...plan.doors]) {
      expect(((r.x / SIZE) * 1200 - view.x) / view.w).toBeGreaterThanOrEqual(0)
      expect(((r.x / SIZE) * 1200 - view.x) / view.w).toBeLessThanOrEqual(1)
      expect(((r.y / SIZE) * 900 - view.y) / view.h).toBeGreaterThanOrEqual(0)
      expect(((r.y / SIZE) * 900 - view.y) / view.h).toBeLessThanOrEqual(1)
    }
  }
}

it('places only listed passages, keeps rooms fixed through discovery and uses type-based decor', () => {
  const data = custom()
  checkReveals(data, false)
  const plan = interiorPlan(data)!
  expect(plan.doors.map((d) => [d.from, d.to, d.vertical])).toEqual([
    ['C', 'D', false],
    ['B', 'D', true],
    ['A', 'C', true],
  ])
  const partial = interiorPlan(project(data, ['C']))!
  expect(partial.rooms[0]).toEqual(plan.rooms[0])
  expect(partial.doors).toEqual([
    expect.objectContaining({ to: undefined }),
    expect.objectContaining({ to: undefined }),
  ])
  expect(new Set(plan.rooms.map((r) => floorTile(r.room))).size).toBe(4)
  expect(floorTile({ ...data.map.rooms[0], type: 'novel' })).toBe(15)
  expect(interiorView(project(data, ['A']), 'D')).toBeUndefined()
  data.area.art = 'a'.repeat(64) + '.webp'
  expect(interiorPlan(data)).toEqual(plan)
})

it('defers to the existing map on outdoors, missing geometry, bad references and non-grid edges', () => {
  for (const change of [
    (d: MapDataPayload) => {
      d.area.areaType = 'wilderness'
    },
    (d: MapDataPayload) => {
      d.area.areaType = 'town'
    },
    (d: MapDataPayload) => {
      d.map.grid = undefined
    },
    (d: MapDataPayload) => {
      d.map.rooms[1].id = 'C'
    },
    (d: MapDataPayload) => {
      d.map.rooms[1].coordinates = 'X7Y3'
    },
    (d: MapDataPayload) => {
      d.map.rooms[1].coordinates = 'X10Y4'
    },
    (d: MapDataPayload) => {
      d.map.rooms[1].coordinates = null
    },
    (d: MapDataPayload) => {
      d.map.rooms[1].connections = []
    },
    (d: MapDataPayload) => {
      d.map.rooms[1].connections.push('B')
    },
    (d: MapDataPayload) => {
      d.map.rooms[1].connections.push('D')
    },
    (d: MapDataPayload) => {
      d.map.rooms[1].connections.push('missing')
    },
    (d: MapDataPayload) => {
      d.map.rooms[1].connections.push('C')
      d.map.rooms[0].connections.push('B')
    },
  ]) {
    const data = custom()
    change(data)
    expect(interiorPlan(data)).toBeNull()
  }
})

const base = join(process.cwd(), '../../modules/Keep_of_Doom/areas')
for (const areaId of ['SK001', 'TCD001']) {
  it.skipIf(!existsSync(base))(
    'matches all nonempty discovery sets of ' + areaId + ' and rejects altered paintings',
    () => {
      const file = JSON.parse(readFileSync(join(base, areaId + '_BU.json'), 'utf8'))
      const rooms: MapRoom[] = file.map.rooms.map((r: MapRoom) => ({
        ...r,
        name: file.locations.find((l: { locationId: string }) => l.locationId === r.id).name,
      }))
      const data: MapDataPayload = {
        areaId,
        areaName: file.areaName,
        area: { areaType: file.areaType },
        revealed: rooms.map((r) => r.id),
        currentLocationId: rooms[0].id,
        map: {
          ...file.map,
          rooms,
          grid: { originX: 1, originY: areaId === 'SK001' ? 0 : 1, cols: 3, rows: areaId === 'SK001' ? 4 : 3 },
        },
      }
      checkReveals(data, true)
      expect(interiorPlan({ ...data, areaName: 'Other keep' })?.art).toBeFalsy()
      expect(interiorPlan({ ...data, area: { ...data.area, art: 'custom.webp' } })?.art).toBeFalsy()
      const first = rooms[0],
        second = rooms[1]
      const original = first.name
      first.name = 'Renamed'
      expect(interiorPlan(data)?.art).toBeFalsy()
      first.name = original
      ;[first.coordinates, second.coordinates] = [second.coordinates, first.coordinates]
      expect(interiorPlan(data)?.art).toBeFalsy()
      ;[first.coordinates, second.coordinates] = [second.coordinates, first.coordinates]
      first.connections = first.connections.filter((id) => id !== second.id)
      second.connections = second.connections.filter((id) => id !== first.id)
      expect(interiorPlan(data)?.art).toBeFalsy()
      expect(interiorPlan(project(data, [first.id]))?.art).toBeFalsy()
    },
  )
}
