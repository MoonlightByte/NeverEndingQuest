import { interiorView } from './interiorPlan'
import type { MapDataPayload, MapRoom } from '../../types/map'
import { readAnchor, type ViewBox } from './useMapPanZoom'

// The sprite sheet is shared by the notes and both sizes of the map.
// Only call this for discovered rooms. Names here are display metadata,
// never prompts, player commands or hints about unrevealed ids.
export function landmark(room: MapRoom) {
  const name = room.name?.toLowerCase() ?? ''
  const kind = room.type?.trim().toLowerCase() ?? ''
  if (name === 'ambush site') return 2
  if (/stronghold|garrison|outpost|watchtower|command post|encampment/.test(name)) return 1
  if (/bridge|causeway/.test(name)) return 12
  if (/camp/.test(name)) return 0
  if (/shrine|chapel|temple/.test(name)) return 11
  if (/storage|supply depot/.test(name)) return 14
  if (/ritual|standing stones|ward circle|nexus/.test(name)) return 13
  if (/tower|keep entrance/.test(name)) return 10
  if (/cave|tunnel|barrow/.test(name)) return 8
  switch (kind) {
    case 'campsite':
    case 'camp':
    case 'encampment':
    case 'clearing':
      return 0
    case 'fortress':
    case 'stronghold':
    case 'barracks':
    case 'fort':
    case 'outpost':
    case 'garrison':
      return 1
    case 'inn':
    case 'tavern':
    case 'cottage':
    case 'village':
    case 'hamlet':
    case 'house':
      return 4
    case 'gate':
    case 'gatehouse':
      return 5
    case 'shop':
    case 'market':
      return 6
    case 'square':
    case 'fountain':
      return 7
    case 'cavern':
    case 'mine':
    case 'cave':
    case 'tunnel':
    case 'entrance':
      return 8
    case 'courtyard':
    case 'ruin':
    case 'ruins':
      return 9
    case 'tower':
    case 'castle':
      return 10
    case 'temple':
    case 'shrine':
    case 'chapel':
      return 11
    case 'bridge':
    case 'river':
    case 'riverside':
      return 12
    case 'ritual':
    case 'altar':
      return 13
    case 'treasure':
    case 'storage':
      return 14
    case 'passage':
    case 'study':
    case 'crypt':
    case 'tomb':
    case 'prison':
    case 'hall':
    case 'chamber':
    case 'room':
      return 15
    default:
      return 3
  }
}

export function terrain(area: MapDataPayload['area']) {
  const key = [area.areaType, area.terrain].join(' ').toLowerCase()
  if (/\b(crypts?|catacombs?|sewers?)\b/.test(key)) return 'dungeon'
  if (/\b(dungeons?|underground|caves?|caverns?|interior|subterranean)\b/.test(key)) {
    if (/\b(flagstones?|masonry|paved|tiled|stonework)\b/.test(key)) return 'dungeon'
    return /\b(caves?|caverns?|earthen|dirt|packed[- ]earth|shale|bare rock)\b/.test(key) ? 'cavern' : 'dungeon'
  }
  // Use one surface for the whole area. Visiting another building must not
  // move or repaint the streets beneath the player's route.
  if (/\b(town|township|settlement|village|hamlet|city|urban|cobblestones?|cobbled)\b/.test(key)) {
    if (/\b(unpaved|dirt|earthen|muddy|packed[- ](?:earth|soil)|gravel)\b/.test(key)) return 'earth'
    if (/\b(cobblestones?|cobbled|paved|paving|flagstones?)\b/.test(key)) return 'town'
    return /\b(village|hamlet|rural)\b/.test(key) ? 'earth' : 'town'
  }
  if (/ruin|fortress|castle/.test(key)) return 'ruins'
  if (/moor|bog|swamp|blight|marsh|wetland/.test(key)) return 'marsh'
  return 'wood'
}

export type Site = { room: MapRoom; x: number; y: number }

// The mapper lays out the grid in a 1040 × 640 region. Keep exploration
// distance fixed in that space, independent of zoom or the number of pins.
export function clearingRadius(grid: MapDataPayload['map']['grid']) {
  if (!grid || !(grid.cols > 0 && grid.rows > 0)) return 176
  return Math.min(235, (1040 / grid.cols) * 0.86, (640 / grid.rows) * 0.86)
}

export function fullyExplored(data: MapDataPayload) {
  if (!data.map.rooms.length || (data.undiscoveredCount ?? 0) > 0) return false
  const seen = new Set(data.revealed)
  return data.map.rooms.every((r) => seen.has(r.id))
}

// Only look one hop out from named, revealed origins. Two roads that
// converge in the fog are still two different choices for the player.
export function unexploredExits(data: MapDataPayload) {
  const known = new Set(data.revealed)
  const rooms = new Set(data.map.rooms.map((room) => room.id))
  const exits = new Map<string, string[]>()
  for (const room of data.map.rooms) {
    if (!known.has(room.id) || !room.name) continue
    const ids = [...new Set(room.connections)].filter((id) => rooms.has(id) && !known.has(id))
    if (ids.length) exits.set(room.id, ids)
  }
  return exits
}

export function mapGeometry(data: MapDataPayload, svg: SVGSVGElement) {
  const exits = unexploredExits(data)
  const anchors = new Map<string, { x: number; y: number }>()
  const placed = new Set([
    ...data.revealed,
    ...data.map.rooms.filter((room) => room.coordinates).map((room) => room.id),
  ])
  for (const group of svg.querySelectorAll('[data-room][data-anchor]')) {
    const id = group.getAttribute('data-room')
    if (!id || !placed.has(id)) continue
    const anchor = readAnchor([group])
    if (anchor) anchors.set(id, anchor)
  }
  const revealed = new Set(data.revealed)
  const hidden = [...anchors].filter(([id]) => !revealed.has(id)).map(([, p]) => p)
  const reach = clearingRadius(data.map.grid)
  const sites = data.map.rooms.flatMap((room) => {
    const anchor = anchors.get(room.id)
    if (!anchor || !revealed.has(room.id) || !room.name) return []
    // The mapper offsets landmarks within their grid cells. Keep the
    // feathered edge short of even the closest offset frontier landmark.
    let radius = reach
    for (const p of hidden) {
      radius = Math.min(radius, Math.hypot(anchor.x - p.x, anchor.y - p.y) * 0.86)
    }
    return [{ room, ...anchor, radius }]
  })
  return { exits, anchors, sites, hidden }
}

// Project just the bearing. A question mark is a trailhead, never a
// selectable destination. Stop well short of the hidden neighbour.
export function trailheads(
  frontier: ReturnType<typeof mapGeometry>,
  pins: Site[],
  view: ViewBox,
  w: number,
  h: number,
  radius: number,
  current: string | null,
  sand = false,
) {
  const paths = []
  for (const { room, x, y } of pins) {
    const start = frontier.anchors.get(room.id)
    if (!start) continue
    for (const id of frontier.exits.get(room.id) ?? []) {
      const end = frontier.anchors.get(id)
      if (!end) continue
      const dx = ((end.x - start.x) * w) / view.w
      const dy = ((end.y - start.y) * h) / view.h
      const distance = Math.hypot(dx, dy)
      // In the compass every site has a model, including the current one.
      // A fixed inset can consume the entire stub on a densely packed grid.
      const inset = sand ? Math.min(radius * 0.65, distance * 0.26) : room.id === current ? 13 : radius * 0.65
      if (!distance) continue
      const u = dx / distance,
        v = dy / distance
      const edgeX = u === 0 ? Infinity : ((u > 0 ? w - 14 : 14) - x) / u
      const edgeY = v === 0 ? Infinity : ((v > 0 ? h - 18 : 14) - y) / v
      const length = Math.min(
        edgeX,
        edgeY,
        distance * (sand ? 0.76 : 0.68),
        inset + (Math.min(w, h) < 350 ? 45 : w < 560 ? 60 : 79),
      )
      if (length < inset + (sand ? 5 : 15)) continue
      paths.push({
        from: room.id,
        key: JSON.stringify([room.id, id]),
        span: length - inset,
        x: x + length * u,
        y: y + length * v,
        startX: x + inset * u,
        startY: y + inset * v,
      })
    }
  }
  return paths
}

export function mapSites(data: MapDataPayload, svg: SVGSVGElement) {
  return mapGeometry(data, svg).sites
}

// Use the exact same room anchors and camera as the original chart. Keep
// the icon art and labels in CSS pixels as the aspect ratio changes.
export function screenSites(sites: Site[], view: ViewBox, width: number, height: number) {
  return sites.map(({ room, x, y }) => ({
    room,
    x: ((x - view.x) * width) / view.w,
    y: ((y - view.y) * height) / view.h,
  }))
}

export function trails(sites: Site[]) {
  const points = new Map(sites.map((site) => [site.room.id, site]))
  const seen = new Set<string>()
  const paths: { key: string; line: string }[] = []
  for (const start of sites) {
    for (const id of start.room.connections) {
      const end = points.get(id)
      if (!end || end === start) continue
      const key = JSON.stringify([start.room.id, id].sort())
      if (seen.has(key)) continue
      seen.add(key)
      const dx = end.x - start.x,
        dy = end.y - start.y
      const bend = Math.min(0.16, 32 / Math.max(1, Math.hypot(dx, dy)))
      const line =
        'M ' +
        start.x +
        ' ' +
        start.y +
        ' c ' +
        [
          dx * 0.36 + dy * bend,
          dy * 0.36 - dx * bend,
          dx * 0.65 - dy * bend,
          dy * 0.65 + dx * bend,
          dx,
          dy,
        ].join(' ')
      paths.push({ key, line })
    }
  }
  return paths
}

// A chart must stay inside its paper. Terrain can continue past the chart
// edges, so the explored part can stay centered even near a boundary.
export function frameDiscoveries(data: MapDataPayload, svg: SVGSVGElement, base: ViewBox, chart: boolean, sand = false) {
  if (chart) return base
  const floor = !sand && interiorView(data)
  if (floor) return floor
  const pins = mapSites(data, svg)
  if (!pins.length) return base
  const xs = pins.map((p) => p.x),
    ys = pins.map((p) => p.y)
  const x = Math.min(...xs),
    y = Math.min(...ys)
  const dx = Math.max(...xs) - x,
    dy = Math.max(...ys) - y
  if (sand) {
    // Leave a rim around the discovered group. Use the very same camera
    // for the pins, route geometry, fog and pointer hit targets.
    const w = Math.min(1200, Math.max(600, dx / 0.55, dy / 0.35))
    return { x: x + dx / 2 - w * 0.51, y: y + dy / 2 - w * 0.35, w, h: w * 0.75 }
  }
  const w = Math.min(1200, Math.max(685, dx / 0.54, dy / 0.4))
  const h = w * 0.75
  return { x: x + dx / 2 - w * 0.47, y: y + dy / 2 - h * 0.465, w, h }
}
