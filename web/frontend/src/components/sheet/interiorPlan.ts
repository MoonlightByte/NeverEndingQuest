import type { MapDataPayload, MapRoom } from '../../types/map'
import { paintings, SIZE } from './interiorArt'
import { shippedInterior, shippedSite } from './shippedArt'
import { clampViewBox, FULL_VB } from './useMapPanZoom'

type Point = { x: number; y: number }
type Chamber = Point & { room: MapRoom; labelY: number; outline?: string }
type Door = Point & { from: string; to?: string; vertical: boolean }
export interface InteriorPlan {
  art?: string
  rooms: Chamber[]
  doors: Door[]
  step: number
  complete: boolean
}

// These are area and room metadata from the projection, never player input.
function isInterior(type: string) {
  const words = type.replace(/[_-]/g, ' ')
  return (
    /\b(dungeons?|ruins?|keep|castles?|fortress|interior|indoors?|building|temple|crypt|catacombs?|caverns?|caves?|tomb|tower|manor|palace|stronghold|prison|underground|sewer|mines?|monastery|abbey|fort|lair|cathedral|sanctum|hideout|vault|subterranean)\b/i.test(
      words,
    ) && !/\b(town|city|village|forest|wilderness|outdoors?|exterior|countryside|region)\b/i.test(words)
  )
}

// Floor decorations have no baked-in exits. Unknown room types get a neutral floor.
const tiles = [
  /\b(hall|dining|banquet|throne)\b/,
  /\b(library|study|archive|archives)\b/,
  /\b(chapel|shrine|sanctuary|temple)\b/,
  /\b(courtyard|garden)\b/,
  /\b(storage|storeroom|warehouse|vaults?)\b/,
  /\b(guard|garrison|guardroom|armory|gatehouse)\b/,
  /\b(barracks|bedroom|quarters|dormitory)\b/,
  /\b(cell|cells|gaol|jail|prison)\b/,
  /\b(crypt|ossuary|tomb|mausoleum)\b/,
  /\b(ritual|relic|altar|arcane)\b/,
  /\b(stairs|stairwell|entrance)\b/,
  /\btower\b/,
  /\b(cave|cavern|grotto|mine)\b/,
  /\b(alchemy|alchemist|laboratory|workshop)\b/,
  /\b(ruins?|rubble|collapsed)\b/,
]
export function floorTile(room: MapRoom) {
  const type = (room.type ?? '').toLowerCase().replace(/[_-]/g, ' ')
  const index = tiles.findIndex((re) => re.test(type))
  return index < 0 ? 15 : index
}

function matchingPainting(data: MapDataPayload, seen: Set<string>) {
  const registration = paintings.get(data.areaId)
  if (!registration || data.area.art || data.map.rooms.length !== Object.keys(registration.rooms).length) return
  const art = shippedInterior(data)
  if (!art) return
  for (const room of data.map.rooms) {
    const position = registration.rooms[room.id]
    if (!Array.isArray(position) || (room.coordinates != null && room.coordinates !== position[0])) return
    if (!seen.has(room.id)) continue
    const exits = registration.doors.filter(([a, b]) => a === room.id || b === room.id)
    if (
      !shippedSite(data, room) ||
      exits.length !== room.connections.length ||
      !exits.every(([a, b]) => room.connections.includes(a === room.id ? b : a))
    )
      return
  }
  return { ...registration, art }
}

// Always start with the server's fog-filtered graph. A missing or unsupported
// placement leaves the existing atlas and chart available without guessing.
export function interiorPlan(data: MapDataPayload): InteriorPlan | null {
  const { grid, rooms } = data.map
  if (!isInterior(data.area.areaType ?? '') || !grid) return null
  const { cols, rows, originX, originY } = grid
  if (![cols, rows, originX, originY].every(Number.isSafeInteger) || cols < 1 || rows < 1) return null
  const byId = new Map(rooms.map((room) => [room.id, room]))
  const seen = new Set(data.revealed)
  if (!seen.size || byId.size !== rooms.length || data.revealed.some((id) => !byId.has(id))) return null
  const positions = new Map<string, Point>()
  const occupied = new Set<string>()
  for (const r of rooms) {
    if (!r.id || !Array.isArray(r.connections) || new Set(r.connections).size !== r.connections.length)
      return null
    if (!seen.has(r.id)) {
      if (r.connections.some((id) => seen.has(id) && !byId.get(id)?.connections.includes(r.id))) return null
      if (!r.coordinates) continue
    }
    const match = /^X(-?\d+)Y(-?\d+)$/.exec(r.coordinates ?? '')
    if (!match) return null
    const x = Number(match[1]) - originX,
      y = Number(match[2]) - originY
    const cell = x + ',' + y
    if (x < 0 || x >= cols || y < 0 || y >= rows || occupied.has(cell)) return null
    occupied.add(cell)
    positions.set(r.id, { x, y })
  }

  const template = matchingPainting(data, seen)
  const step = SIZE / Math.max(cols, rows, 2)
  const center = ({ x, y }: Point): Point => ({
    x: SIZE / 2 + (x - (cols - 1) / 2) * step,
    y: SIZE / 2 + (y - (rows - 1) / 2) * step,
  })
  const chambers: Chamber[] = []
  const doors: Door[] = []
  for (const room of rooms) {
    if (!seen.has(room.id)) continue
    const p = positions.get(room.id)!
    if (template) {
      const [, x, y, labelY, outline] = template.rooms[room.id]
      chambers.push({ room, x, y, labelY, outline })
    } else {
      const { x, y } = center(p)
      chambers.push({ room, x, y, labelY: y + step * 0.13 })
    }
    for (const id of room.connections) {
      const q = positions.get(id)
      if (!q || id === room.id || !byId.get(id)?.connections.includes(room.id)) return null
      if (seen.has(id) && room.id > id) continue
      const doorway = template?.doors.find(
        ([a, b]) => (a === room.id && b === id) || (a === id && b === room.id),
      )
      if (!doorway && Math.abs(q.x - p.x) + Math.abs(q.y - p.y) !== 1) return null
      const xy = doorway ? { x: doorway[2], y: doorway[3] } : center({ x: (p.x + q.x) / 2, y: (p.y + q.y) / 2 })
      // An unexplored exit intentionally carries neither a name nor a destination id.
      doors.push({ ...xy, vertical: p.y !== q.y, from: room.id, to: seen.has(id) ? id : undefined })
    }
  }
  const complete = seen.size === rooms.length && !data.undiscoveredCount
  return { art: template?.art, rooms: chambers, doors, step, complete }
}

export function interiorView(data: MapDataPayload, id?: string) {
  const plan = interiorPlan(data)
  if (!plan) return
  if (!id && plan.complete) return FULL_VB
  const points = id ? plan.rooms.filter((p) => p.room.id === id) : [...plan.rooms, ...plan.doors]
  if (!points.length) return
  const xs = points.map((p) => p.x),
    ys = points.map((p) => p.y)
  const left = Math.min(...xs),
    top = Math.min(...ys),
    right = Math.max(...xs),
    bottom = Math.max(...ys)
  const span = Math.max(right - left, bottom - top) + plan.step * (id ? 1.85 : 1.12)
  const scale = Math.min(1, Math.max(0.2, span / SIZE))
  if (scale === 1 && !id) return FULL_VB
  const w = FULL_VB.w * scale,
    h = FULL_VB.h * scale
  return clampViewBox(
    {
      x: ((left + right) * FULL_VB.w) / (2 * SIZE) - w / 2,
      y: ((top + bottom) * FULL_VB.h) / (2 * SIZE) - h / 2,
      w,
      h,
    },
    true,
  )
}
