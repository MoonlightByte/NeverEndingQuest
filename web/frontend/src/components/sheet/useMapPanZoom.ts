/**
 * Pure + DOM helpers backing MapTab (plan Task 7). Kept out of MapTab.tsx so
 * the structural-diffing logic is unit-testable without mounting React or a
 * real SVG layout engine. Auto-fit bbox math, viewBox clamping, and the
 * wheel-zoom/drag-pan handlers are ported from demo/neq-rail.js, the proven
 * mockup implementation referenced by the task brief.
 */
import type { MapDataPayload } from '../../types/map'

export interface ViewBox {
  x: number
  y: number
  w: number
  h: number
}

/** The full 1200x900 map canvas, in mapper-lib's fixed coordinate space. */
export const FULL_VB: ViewBox = { x: 0, y: 0, w: 1200, h: 900 }

// A projected grid intentionally omits coordinates beyond the frontier.
// With no discoveries the mapper would try to anchor scenery to a missing
// room. Keep the surface fully fogged until there is a place to draw.
export function hasDiscoveries(data: MapDataPayload) {
  const seen = new Set(data.revealed)
  return data.map.rooms.some((room) =>
    seen.has(room.id) && (!data.map.grid || /^X\d+Y\d+$/.test(room.coordinates ?? '')),
  )
}

/**
 * Fix round 1 (F3): survives MapTab unmount/remount -- e.g. switching away
 * from the Map tab and back -- so a remount can `setRevealed()` the fresh
 * handle straight to where the party had already explored (and restore the
 * last view, fix round 2 N1), instead of replaying the whole reveal
 * animation from an empty map at the default viewBox. This is a client
 * *display* cache only; the server's `mapData.revealed` remains the sole
 * source of truth for what's actually revealed (see MapTab.tsx's module
 * doc). Reset on a genuine area change or when mapData goes null, never
 * merely on unmount. Lives here rather than in MapTab.tsx (fix round 2 N3)
 * so MapTab.tsx exports only the component, keeping React Fast Refresh happy.
 */
export interface MapTabCache {
  key: string
  revealed: string[]
  viewBox: ViewBox
  userTouched: boolean
  location: string | null
  sand: boolean
  chart: boolean
}
export const mapTabCache: MapTabCache = {
  location: null,
  sand: true,
  chart: false,
  key: '',
  revealed: [],
  viewBox: FULL_VB,
  userTouched: false,
}

/** Test-only: `mapTabCache` is a module singleton, so tests must reset it between cases to stay isolated. */
export function resetMapTabCacheForTests(): void {
  mapTabCache.location = null
  mapTabCache.sand = true
  mapTabCache.chart = false
  mapTabCache.key = ''
  mapTabCache.revealed = []
  mapTabCache.viewBox = FULL_VB
  mapTabCache.userTouched = false
}

/**
 * A key that changes exactly when the map's rendered structure needs to be
 * rebuilt: a different area, a different room set, or a room whose
 * id/name/type/connections changed (including a redacted room gaining its
 * name+type on first reveal). Connections are sorted so their storage order
 * never affects the key. Rooms are likewise sorted by id so reordering the
 * server's room array alone never triggers a rebuild.
 */
export function structuralKey(payload: MapDataPayload): string {
  const rooms = payload.map.rooms
    .map(
      (r) => `${r.id}|${r.coordinates}|${r.name ?? ''}|${r.type ?? ''}|${[...r.connections].sort().join(',')}`,
    )
    .sort()
    .join(';')
  return `${payload.areaId}:${rooms}|${JSON.stringify([payload.map.grid, payload.area, payload.map.mapId])}`
}

/** Ids present in `next` but not in `prev`, in `next`'s order. Additions only -- the caller is responsible for reveal state never shrinking within an area. */
export function diffReveals(prev: string[], next: string[]): string[] {
  const seen = new Set(prev)
  return next.filter((id) => !seen.has(id))
}

function cssEscape(id: string): string {
  return typeof CSS !== 'undefined' && CSS.escape ? CSS.escape(id) : id.replace(/[^a-zA-Z0-9_-]/g, '\\$&')
}

/** Reads the renderer's `data-anchor="x,y"` from the first room group that carries it. */
export function readAnchor(groups: Iterable<Element>): { x: number; y: number } | null {
  for (const g of groups) {
    const raw = g.getAttribute('data-anchor')
    if (!raw) continue
    const [xs, ys] = raw.split(',')
    const x = Number(xs)
    const y = Number(ys)
    if (Number.isFinite(x) && Number.isFinite(y)) return { x, y }
  }
  return null
}

/**
 * Bounding box of the given revealed room ids' anchors (queried from the
 * rendered [data-room] groups' `data-anchor="x,y"`), padded, aspect-locked
 * to 4:3, and clamped to a sane minimum so a single room isn't absurdly
 * zoomed in. Ported from demo/neq-rail.js::computeAutoFitViewBox.
 */
export function computeAutoFitViewBox(svg: SVGSVGElement, revealedIds: string[]): ViewBox {
  let minX = Infinity
  let minY = Infinity
  let maxX = -Infinity
  let maxY = -Infinity
  for (const id of revealedIds) {
    const groups = svg.querySelectorAll<SVGGraphicsElement>(`[data-room="${cssEscape(id)}"]`)
    const anchor = readAnchor(groups)
    if (!anchor) continue
    minX = Math.min(minX, anchor.x)
    minY = Math.min(minY, anchor.y)
    maxX = Math.max(maxX, anchor.x)
    maxY = Math.max(maxY, anchor.y)
  }
  if (!isFinite(minX)) return { ...FULL_VB }

  // 280 (was 170): the renderer places room labels outside the glyph, and a
  // long name on a border room was being clipped by the stage edge. The pad is
  // in viewBox units, so it must cover a wrapped two-line label plus its
  // leader tick on every side.
  const PAD = 280
  minX -= PAD
  minY -= PAD
  maxX += PAD
  maxY += PAD
  let w = maxX - minX
  let h = maxY - minY

  const ASPECT = 4 / 3
  if (w / h > ASPECT) h = w / ASPECT
  else w = h * ASPECT

  // MIN_W is a defensive floor, not a reachable clamp with the fixed
  // PAD=280 above: the smallest possible post-pad, post-aspect-lock box (a
  // single zero-size room) is 560x560 padding-only, which aspect-locks to
  // 560*4/3 ≈ 747 -- already well above 400 -- so this branch cannot fire
  // today. Kept in case PAD is ever tuned down; verified unreachable in
  // useMapPanZoom.test.ts.
  const MIN_W = 400
  const MAX_W = 1200
  if (w < MIN_W) {
    w = MIN_W
    h = w / ASPECT
  }
  if (w > MAX_W) {
    w = MAX_W
    h = w / ASPECT
  }

  const cx = (minX + maxX) / 2
  const cy = (minY + maxY) / 2
  let x = cx - w / 2
  let y = cy - h / 2
  x = Math.min(FULL_VB.w - w, Math.max(0, x))
  y = Math.min(FULL_VB.h - h, Math.max(0, y))
  return { x, y, w, h }
}

export function setViewBox(svg: SVGSVGElement, vb: ViewBox): void {
  svg.setAttribute('viewBox', `${vb.x} ${vb.y} ${vb.w} ${vb.h}`)
}

export function zoomPercent(vb: ViewBox): number {
  return Math.round((FULL_VB.w / vb.w) * 100)
}

/**
 * Marks the current-location room group(s) with `.neq-map-here` (interior
 * mode renders two [data-room] groups per room -- walls and floor -- fog.js
 * treats them as a pair, so this does too) and drops a pulsing ring/dot
 * marker at the room's `data-anchor`. Ported from
 * demo/neq-rail.js::markCurrentRoom, generalized to not assume the
 * overland-mode glyph transform (interior mode has no such transform).
 */
export function applyCurrentMarker(svg: SVGSVGElement, currentLocationId: string | null): void {
  for (const el of svg.querySelectorAll('.neq-map-here')) el.classList.remove('neq-map-here')
  svg.querySelector('.neq-map-here-marker')?.remove()
  if (!currentLocationId) return

  const groups = svg.querySelectorAll<SVGGraphicsElement>(`[data-room="${cssEscape(currentLocationId)}"]`)
  if (groups.length === 0) return
  for (const g of groups) g.classList.add('neq-map-here')

  const anchor = readAnchor(groups)
  if (!anchor) return

  const cx = anchor.x
  const cy = anchor.y
  const ns = 'http://www.w3.org/2000/svg'
  const marker = document.createElementNS(ns, 'g')
  marker.setAttribute('class', 'neq-map-here-marker')
  const ring = document.createElementNS(ns, 'circle')
  ring.setAttribute('class', 'neq-map-here-ring')
  ring.setAttribute('cx', String(cx))
  ring.setAttribute('cy', String(cy))
  ring.setAttribute('r', '15')
  const dot = document.createElementNS(ns, 'circle')
  dot.setAttribute('class', 'neq-map-here-dot')
  dot.setAttribute('cx', String(cx))
  dot.setAttribute('cy', String(cy))
  dot.setAttribute('r', '9')
  marker.append(ring, dot)
  svg.append(marker)
}

/**
 * Explorer's Notes row click -> tight pan/zoom to a single room. Ported from
 * demo/neq-notes.js::panToRoom, but centers on the room's `data-anchor` (the
 * same anchor used by the current-room marker) rather than the mockup's own
 * `getRoomCenter` glyph-transform lookup -- one anchor read, two callers,
 * always agreeing on where a room's "center" is.
 */
const FOCUS_PAD = 175
const FOCUS_MIN_W = 300

export function focusRoom(svg: SVGSVGElement, roomId: string, onChange?: (vb: ViewBox) => void): void {
  const groups = svg.querySelectorAll<SVGGraphicsElement>(`[data-room="${cssEscape(roomId)}"]`)
  if (groups.length === 0) return
  const anchor = readAnchor(groups)
  if (!anchor) return

  const cx = anchor.x
  const cy = anchor.y

  const ASPECT = 4 / 3
  let w = FOCUS_PAD * 2
  let h = FOCUS_PAD * 2
  if (w / h > ASPECT) h = w / ASPECT
  else w = h * ASPECT

  if (w < FOCUS_MIN_W) {
    w = FOCUS_MIN_W
    h = w / ASPECT
  }
  if (w > FULL_VB.w) {
    w = FULL_VB.w
    h = w / ASPECT
  }

  // Painted terrain extends beyond the chart. A location near a paper
  // edge can still be centered precisely when inspecting it on a phone.
  const vb = clampViewBox({ x: cx - w / 2, y: cy - h / 2, w, h }, !!svg.closest('[data-chart="false"]'))
  setViewBox(svg, vb)
  onChange?.(vb)
}

const PAN_MIN_W = 240
const PAN_MAX_W = 1200

/** A pointer move shorter than this never counts as a drag -- avoids the view jumping on a click that jiggles a couple of pixels. */
const DRAG_THRESHOLD_PX = 4

/** Clamps a candidate pan/zoom viewBox to the pan-zoom width band with extra room for the painted terrain beyond the edges of the chart. Exported for unit testing; also used internally by wirePanZoom. */
export function clampViewBox(vb: ViewBox, illustrated = false): ViewBox {
  const w = Math.min(PAN_MAX_W, Math.max(PAN_MIN_W, vb.w))
  const h = w * (FULL_VB.h / FULL_VB.w)
  const pad = illustrated ? 0.4 : 0
  const x = Math.min(FULL_VB.w * (1 + pad) - w, Math.max(0 - pad * FULL_VB.w, vb.x))
  const y = Math.min(FULL_VB.h * (1 + pad) - h, Math.max(0 - pad * FULL_VB.h, vb.y))
  return { x, y, w, h }
}

/**
 * Wheel and pinch zoom plus drag pan on `stage`, mutating the current SVG's viewBox
 * and reporting the resulting camera to both renderers. Ported from
 * demo/neq-rail.js::wirePanZoom. Returns a cleanup function that removes all
 * listeners; safe to call multiple times.
 */
export function wirePanZoom(
  stage: HTMLElement,
  getSvg: () => SVGSVGElement | null,
  onChange: (vb: ViewBox) => void,
): () => void {
  type Point = { x: number; y: number }
  const pointers = new Map<number, Point>()
  let start: { vb: ViewBox; center: Point; distance: number } | null = null
  let moved = false

  function getViewBox(): ViewBox | null {
    const svg = getSvg()
    if (!svg) return null
    const baseVal = svg.viewBox?.baseVal
    if (baseVal) return { x: baseVal.x, y: baseVal.y, w: baseVal.width, h: baseVal.height }
    // jsdom doesn't implement SVGAnimatedRect -- fall back to parsing the attribute.
    const raw = svg.getAttribute('viewBox')
    if (!raw) return null
    const [x, y, w, h] = raw.trim().split(/\s+/).map(Number)
    if (![x, y, w, h].every(Number.isFinite)) return null
    return { x, y, w, h }
  }

  function geometry(svg: SVGSVGElement, vb: ViewBox) {
    const rect = (stage.querySelector('.interior-camera') ?? stage).getBoundingClientRect()
    const w = rect.width || svg.clientWidth || 1
    const h = rect.height || svg.clientHeight || w * 0.75
    // The original chart is letterboxed. The painted map fills its pane.
    if (stage.closest('[data-chart="true"]')) {
      const scale = Math.min(w / vb.w, h / vb.h)
      return {
        left: rect.left + (w - vb.w * scale) / 2,
        top: rect.top + (h - vb.h * scale) / 2,
        sx: 1 / scale,
        sy: 1 / scale,
      }
    }
    return { left: rect.left, top: rect.top, sx: vb.w / w, sy: vb.h / h }
  }
  function move(vb: ViewBox, from: Point, to: Point, factor: number) {
    const svg = getSvg()
    if (!svg) return
    const { left, top, sx, sy } = geometry(svg, vb)
    const w = Math.min(PAN_MAX_W, Math.max(PAN_MIN_W, vb.w * factor))
    const ratio = w / vb.w
    const next = clampViewBox(
      {
        x: vb.x + (from.x - left - (to.x - left) * ratio) * sx,
        y: vb.y + (from.y - top - (to.y - top) * ratio) * sy,
        w,
        h: 0,
      },
      !!stage.closest('[data-chart="false"]'),
    )
    setViewBox(svg, next)
    onChange(next)
  }
  const onWheel = (e: WheelEvent) => {
    const vb = getViewBox()
    if (!vb) return
    e.preventDefault()
    const point = { x: e.clientX, y: e.clientY }
    move(vb, point, point, Math.exp(e.deltaY * 0.0015))
  }
  function sample() {
    const [a, b] = pointers.values()
    return b
      ? {
          center: { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 },
          distance: Math.max(1, Math.hypot(a.x - b.x, a.y - b.y)),
        }
      : { center: a, distance: 0 }
  }
  const onPointerDown = (e: PointerEvent) => {
    const vb = getViewBox()
    if (!vb || pointers.size >= 2 || (e.target as Element).closest('.atlas-controls') || e.button > 0) return
    if (!pointers.size) moved = false
    else moved = true
    pointers.set(e.pointerId, { x: e.clientX, y: e.clientY })
    start = { vb, ...sample() }
    const pin = (e.target as Element).closest('button')
    if (pin) pin.setPointerCapture?.(e.pointerId)
    else stage.setPointerCapture?.(e.pointerId)
  }
  const onPointerMove = (e: PointerEvent) => {
    if (!start || !pointers.has(e.pointerId)) return
    pointers.set(e.pointerId, { x: e.clientX, y: e.clientY })
    const now = sample()
    if (!moved && Math.hypot(now.center.x - start.center.x, now.center.y - start.center.y) < DRAG_THRESHOLD_PX)
      return
    moved = true
    move(start.vb, start.center, now.center, now.distance ? start.distance / now.distance : 1)
  }
  const onPointerUp = (e: PointerEvent) => {
    if (!pointers.delete(e.pointerId)) return
    const vb = getViewBox()
    start = pointers.size && vb ? { vb, ...sample() } : null
    if (stage.hasPointerCapture?.(e.pointerId)) stage.releasePointerCapture(e.pointerId)
  }
  const suppressDragClick = (e: MouseEvent) => {
    if (moved && e.detail > 0 && !(e.target as Element).closest('.atlas-controls')) e.stopPropagation()
  }
  stage.addEventListener('click', suppressDragClick, true)
  stage.addEventListener('wheel', onWheel, { passive: false })
  stage.addEventListener('pointerdown', onPointerDown)
  stage.addEventListener('pointermove', onPointerMove)
  stage.addEventListener('pointerup', onPointerUp)
  stage.addEventListener('pointercancel', onPointerUp)
  stage.addEventListener('lostpointercapture', onPointerUp)

  return () => {
    stage.removeEventListener('click', suppressDragClick, true)
    stage.removeEventListener('wheel', onWheel)
    stage.removeEventListener('pointerdown', onPointerDown)
    stage.removeEventListener('pointermove', onPointerMove)
    stage.removeEventListener('pointerup', onPointerUp)
    stage.removeEventListener('pointercancel', onPointerUp)
    stage.removeEventListener('lostpointercapture', onPointerUp)
  }
}
