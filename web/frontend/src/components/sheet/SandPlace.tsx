import type { MapRoom } from '../../types/map'
import { floorTile } from './interiorPlan'
import './sand.css'

// The index is a cell in one of two 4 x 3 sheets. This affects only the
// appearance of revealed landmarks, never travel, positioning or discovery.
const symbols = [
  'tent', 'lookout', 'market', 'dock', 'ruin', 'tower', 'forest', 'cave',
  'village', 'castle', 'bridge', 'shrine', 'wagon', 'marsh', 'cottage', 'gate',
  'stones', 'stairs', 'cell', 'hall', 'vault', 'crypt', 'study', 'guard',
] as const
type SymbolName = typeof symbols[number]
const kinds: Record<string, SymbolName> = {
  trail: 'forest', path: 'forest', clearing: 'forest', wilderness: 'forest', woods: 'forest',
  camp: 'tent', campsite: 'tent', encampment: 'tent', tower: 'tower', watchtower: 'lookout',
  market: 'market', shop: 'market', riverside: 'dock', dock: 'dock', river: 'bridge',
  ruin: 'ruin', ruins: 'ruin', courtyard: 'ruin', forest: 'forest', grove: 'forest',
  cave: 'cave', cavern: 'cave', mine: 'cave', tunnel: 'cave',
  village: 'village', hamlet: 'village', square: 'village', town: 'village', city: 'village',
  fortress: 'castle', stronghold: 'castle', castle: 'castle', fort: 'castle',
  bridge: 'bridge', shrine: 'shrine', temple: 'shrine', chapel: 'shrine', altar: 'shrine',
  marsh: 'marsh', bog: 'marsh', swamp: 'marsh', cottage: 'cottage', home: 'cottage',
  inn: 'cottage', house: 'cottage', tavern: 'cottage', gate: 'gate', gatehouse: 'gate',
  ritual: 'stones', entrance: 'stairs', passage: 'stairs', prison: 'cell',
  chamber: 'hall', hall: 'hall', room: 'hall', storage: 'vault', treasure: 'vault',
  crypt: 'crypt', tomb: 'crypt', study: 'study', library: 'study', garrison: 'guard',
  barracks: 'guard', outpost: 'lookout', keep: 'castle', palace: 'castle', citadel: 'castle',
  vault: 'vault', treasury: 'vault', kitchen: 'hall', apartments: 'hall', corridor: 'stairs',
  cellar: 'vault', dungeon: 'stairs', bedroom: 'hall', banquet: 'hall', throne: 'hall',
}

// Use the same room vocabulary as the floor view for compound custom room
// types (great_hall, guest-quarters, etc.). Its last tile is the unknown floor.
const interiorSymbols: SymbolName[] = [
  'hall', 'study', 'shrine', 'ruin', 'vault', 'guard', 'hall', 'cell',
  'crypt', 'stones', 'stairs', 'tower', 'cave', 'study', 'ruin',
]

function sandSymbol(room: MapRoom): SymbolName | 'waypoint' {
  const { name = '', type = '' } = room
  // A few landmarks have a terrain type rather than a building type.
  if (/command post|camp\b/i.test(name)) return 'tent'
  if (/ambush site|wrecked wagon/i.test(name)) return 'wagon'
  if (/trader|market/i.test(name)) return 'market'
  if (/ruins|broken tower|waystation/i.test(name)) return 'ruin'
  if (/watchtower|scout.s watch/i.test(name)) return 'lookout'
  if (/\btower\b/i.test(name)) return 'tower'
  if (/causeway|bridge/i.test(name)) return 'bridge'
  if (/keep entrance/i.test(name)) return 'gate'
  if (/nexus|ward circle|standing stones/i.test(name)) return 'stones'
  if (/\bcave\b/i.test(name)) return 'cave'
  const key = type.trim().toLowerCase()
  if (Object.hasOwn(kinds, key)) return kinds[key]
  return interiorSymbols[floorTile(room)] ?? 'waypoint'
}

// Decorative grains are independent of the exploration data. Drift only
// over the sand, underneath fog, trails and interactive markers.
const wisps = [
  [19, 31, -13, 10, -3], [60, 19, 8, 13, -9], [41, 51, -8, 12, -5],
  [16, 68, 9, 11, -7], [62, 65, -16, 14, -1], [45, 78, 4, 12, -10],
]
const glints = [
  [27, 23], [43, 34], [72, 27], [85, 38], [57, 18], [22, 55], [66, 47],
  [37, 64], [76, 71], [48, 80], [82, 56], [33, 45], [53, 59], [59, 73],
]
const sandWind = (
  <div className="sand-wind" aria-hidden="true">
    {wisps.map(([x, y, angle, period, delay], i) => (
      <svg key={i} viewBox="0 0 180 32" style={{ left: x + '%', top: y + '%', rotate: angle + 'deg',
        animationDuration: period + 's', animationDelay: delay + 's' }}>
        <path d="M0 23 Q55 0 106 15 T180 8 Q144 34 88 14 T0 23" fill="#ffdd8c" opacity=".11" />
        <path d={Array.from({ length: 65 }, (_, j) => {
          const u = (j * 73 + i * 29) % 179
          const v = 16 - 5 * Math.sin(u / 29) + ((j * 47 + i * 13) % 17 - 8) * Math.sin(u / 57)
          return 'M' + u + ' ' + Math.round(v) + 'h.2'
        }).join('')} fill="none" stroke="#ffe197" strokeLinecap="round" strokeWidth="1.6" />
      </svg>
    ))}
    {glints.map(([x, y], i) => (
      <i key={i} style={{ left: x + '%', top: y + '%', animationDuration: (7 + i % 6) + 's',
        animationDelay: -(i * 2.73) + 's' }} />
    ))}
  </div>
)

export function SandWind() {
  return sandWind
}

export function SandPlace({ room }: { room: MapRoom }) {
  const symbol = sandSymbol(room)
  // An unfamiliar custom location should not imply a particular building.
  if (symbol === 'waypoint') return <svg aria-hidden="true" className="sand-waypoint" viewBox="0 0 64 64">
    <ellipse cx="32" cy="49" rx="24" ry="9" fill="#592d15" stroke="#e7a041"/>
    <ellipse cx="32" cy="46" rx="22" ry="8" fill="#cf8733" stroke="#ffe093"/>
    <path d="M32 4L48 24L32 48L16 24Z" fill="#ad501a" stroke="#ffecae"/>
    <path d="M32 4V48L16 24Z" fill="#ffbe54"/>
    <path d="M32 4L48 24L32 19L16 24Z" fill="#ffedb3"/>
  </svg>
  const cell = symbols.indexOf(symbol)
  return <span aria-hidden="true" data-symbol={symbol} className="sand-place" data-rooms={cell >= 12}
    style={{ backgroundPosition: ((cell % 4) * 100 / 3) + '% ' + (Math.floor((cell % 12) / 4) * 50) + '%' }} />
}
