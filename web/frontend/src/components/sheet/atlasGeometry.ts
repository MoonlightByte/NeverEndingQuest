import type { MapDataPayload, MapRoom } from '../../types/map'
import { readAnchor, type ViewBox } from './useMapPanZoom'

// The sprite sheet is shared by the notes and both sizes of the map.
// Only call this for discovered rooms. Names here are display metadata,
// never prompts, player commands or hints about unrevealed ids.
export function landmark(room: MapRoom) {
  const name = room.name?.toLowerCase() ?? ''
  const kind = room.type?.toLowerCase() ?? ''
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
    case 'cave':
    case 'tunnel':
    case 'entrance':
      return 8
    case 'courtyard':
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
  if (/dungeon|underground|cavern|interior/.test(key)) return 'dungeon'
  if (/town|settlement|village|city|urban/.test(key)) return 'town'
  if (/ruin|fortress|castle/.test(key)) return 'ruins'
  if (/moor|bog|swamp|blight/.test(key)) return 'marsh'
  return 'wood'
}

export type Site = { room: MapRoom; x: number; y: number }
export function mapSites(data: MapDataPayload, svg: SVGSVGElement) {
  const visible = new Set(data.revealed)
  const anchors = new Map<string, { x: number; y: number }>()
  for (const group of svg.querySelectorAll('[data-room][data-anchor]')) {
    const id = group.getAttribute('data-room')
    if (!id || !visible.has(id)) continue
    const anchor = readAnchor([group])
    if (anchor) anchors.set(id, anchor)
  }
  return data.map.rooms.flatMap((room) => {
    const anchor = anchors.get(room.id)
    return anchor && room.name ? [{ room, ...anchor }] : []
  })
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
export function frameDiscoveries(data: MapDataPayload, svg: SVGSVGElement, base: ViewBox, chart: boolean) {
  if (chart) return base
  const pins = mapSites(data, svg)
  if (!pins.length) return base
  const xs = pins.map((p) => p.x),
    ys = pins.map((p) => p.y)
  const x = Math.min(...xs),
    y = Math.min(...ys)
  const dx = Math.max(...xs) - x,
    dy = Math.max(...ys) - y
  const w = Math.min(1200, Math.max(685, dx / 0.54, dy / 0.4))
  const h = w * 0.75
  return { x: x + dx / 2 - w * 0.47, y: y + dy / 2 - h * 0.465, w, h }
}
