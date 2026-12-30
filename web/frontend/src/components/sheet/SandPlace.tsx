import type { MapRoom } from '../../types/map'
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
  barracks: 'guard', outpost: 'lookout',
}

function sandSymbol({ name = '', type = '' }: MapRoom): SymbolName | 'waypoint' {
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
  return Object.hasOwn(kinds, key) ? kinds[key] : 'waypoint'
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
