import type { CSSProperties } from 'react'
import type { terrain } from './atlasGeometry'
import type { MapDataPayload, MapRoom } from '../../types/map'

// Eagerly import URLs only. The browser fetches a landmark when it appears
// in a discovered row or on the map. Keep names and routes out of the index.
const art = import.meta.glob<string>('../../assets/atlas/shipped/*/*.webp', {
  eager: true,
  query: '?url',
  import: 'default',
})
const grounds = import.meta.glob<string>('../../assets/atlas/*.webp', {
  eager: true,
  query: '?url',
  import: 'default',
})

// Display identity, not an authorization check. Generated adventures can
// reuse short ids such as A01. Match the normalized display name as well.
function key(id: string, name: string) {
  const label = [id, name]
    .join('|')
    .toLowerCase()
    .replace(/['’]/g, '')
    .replace(/[_\s]+/g, ' ')
    .trim()
  let value = 2166136261
  for (let i = 0; i < label.length; i++) value = Math.imul(value ^ label.charCodeAt(i), 16777619)
  return (value >>> 0).toString(16).padStart(8, '0')
}

function directory(id: string, name: string) {
  return '../../assets/atlas/shipped/' + id + '-' + key(id, name) + '/'
}

type Area = Pick<MapDataPayload, 'areaId' | 'areaName'>

export function shippedSite(area: Area, room: MapRoom) {
  if (!room.name) return
  return art[directory(area.areaId, area.areaName) + key(room.id, room.name) + '.webp']
}

export function shippedInterior(area: Area) {
  return art[directory(area.areaId, area.areaName) + 'interior.webp']
}

export function shippedTerrain(area: Area, surface: ReturnType<typeof terrain>) {
  const path = directory(area.areaId, area.areaName)
  if (!art[path + 'story.webp']) return
  return art[path + 'terrain.webp'] ?? grounds['../../assets/atlas/' + surface + '.webp']
}

export function storyBackdrop(location?: { currentAreaId: string; currentArea: string } | null) {
  if (!location?.currentAreaId || !location.currentArea) return
  const src = art[directory(location.currentAreaId, location.currentArea) + 'story.webp']
  return src ? ({ '--area-scenery': 'url("' + src + '")' } as CSSProperties) : undefined
}
