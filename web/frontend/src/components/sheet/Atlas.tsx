import { interiorPlan } from './interiorPlan'
import { createPortal } from 'react-dom'
import { useLayoutEffect, useMemo, useRef, useState, type RefObject } from 'react'
import type { MapDataPayload, MapRoom } from '../../types/map'
import { useSettings, type MapTheme } from '../../stores'
import {
  clearingRadius,
  fullyExplored,
  landmark,
  mapGeometry,
  screenSites,
  terrain,
  trailheads,
  trails,
} from './atlasGeometry'
import { ExplorationFog } from './ExplorationFog'
import { clampViewBox, FULL_VB, zoomPercent, type ViewBox } from './useMapPanZoom'
import { shippedSite, shippedTerrain } from './shippedArt'
import './MapTab.css'
import { SandPlace, SandWind } from './SandPlace'
import { InteriorMap } from './InteriorMap'

function MapArt({ file, bundled }: { file?: string; bundled?: string }) {
  const [ready, show] = useState<string | null>(null)
  const [failed, fail] = useState<string | null>(null)
  const generated = file && /^[0-9a-f]{64}\.webp$/.test(file) ? '/media/atlas/' + file : undefined
  const src = generated && generated !== failed ? generated : bundled
  if (!src) return null
  return (
    <img
      key={src}
      alt=""
      draggable={false}
      className="atlas-custom"
      data-ready={ready === src}
      data-bundled={src === bundled}
      src={src}
      onLoad={() => show(src)}
      onError={() => {
        show(null)
        if (src === generated) fail(src)
      }}
    />
  )
}

export function Landmark({ room, area }: { room: MapRoom; area: MapDataPayload }) {
  const index = landmark(room)
  return (
    <span
      aria-hidden="true"
      className="atlas-landmark"
      style={{ backgroundPosition: ((index % 4) * 100) / 3 + '% ' + (Math.floor(index / 4) * 100) / 3 + '%' }}
    >
      <MapArt file={room.art} bundled={shippedSite(area, room)} />
    </span>
  )
}

const icons = {
  more: 'M12 4h.1M12 12h.1M12 20h.1',
  chart: 'M2 5L8 3L16 6L22 4V19L16 21L8 18L2 20Z M8 3V18 M16 6V21',
  art: 'M3 19L10 6L15 15L18 10L23 19Z M8 10L10 12L12 10 M17 5a2 2 0 1 0 4 0a2 2 0 1 0 -4 0',
  reset: 'M21 12A9 9 0 1 1 12 3Q18 3 21 8M21 3V8H16',
  whole: 'M3 9V3H9 M15 3H21V9 M21 15V21H15 M9 21H3V15 M7 7H17V17H7Z',
  big: 'M14 3H21V10 M21 3L14 10 M3 14V21H10 M3 21L10 14',
  close: 'M5 5L19 19M19 5L5 19',
  night: 'M21 14A9 9 0 1 1 10 3A9 9 0 0 0 21 14Z',
  day: 'M18 12A6 6 0 1 1 6 12A6 6 0 1 1 18 12M12 1V3M12 21V23M1 12H3M21 12H23M4 4L5 5M19 19L20 20M20 4L19 5M4 20L5 19',
  plus: 'M3 12H21M12 3V21',
  minus: 'M3 12H21',
  locate:
    'M20 12A8 8 0 1 1 4 12A8 8 0 1 1 20 12M12 1V6M12 18V23M1 12H6M18 12H23M13 12A1 1 0 1 1 11 12A1 1 0 1 1 13 12',
}

export function MapIcon({ icon }: { icon: keyof typeof icons }) {
  return (
    <svg
      viewBox="0 0 24 24"
      width="21"
      height="21"
      fill="none"
      stroke="currentColor"
      strokeWidth={icon === 'more' ? 4 : '1.65'}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d={icons[icon]} />
    </svg>
  )
}

function Compass() {
  return (
    <svg
      className="atlas-compass"
      width="46"
      height="61"
      viewBox="-25 -40 50 65"
      fill="#ffda87"
      aria-hidden="true"
    >
      <text x="0" y="-27" textAnchor="middle" fontSize="13">
        N
      </text>
      <circle r="16" fill="#03131b66" stroke="currentColor" />
      {[0, 90, 180, 270].map((angle) => (
        <g key={angle} transform={'rotate(' + angle + ')'}>
          <path d="M0 -24L4 -4L0 0L-4 -4Z" />
          <path fill="#684b28" d="M0 -22V0L-3 -4Z" />
          <path d="M5 -3L12 -12L3 -5Z" />
        </g>
      ))}
    </svg>
  )
}

type SurfaceProps = {
  data: MapDataPayload | null
  stage: RefObject<HTMLDivElement | null>
  svg: SVGSVGElement | null
  view: ViewBox
  onView: (v: ViewBox) => void
  onFit: () => void
  onWhole: () => void
  onToggle: () => void
  onSelect: (id: string) => void
  focused: string | null
  warning?: string | null
  theme: MapTheme
  expanded?: boolean
  chart: boolean
  onChart: (show: boolean) => void
  sand: boolean
  onSand: (show: boolean) => void
}

function PaintedWorld({
  sand,
  data,
  svg,
  view,
  onSelect,
  focused,
}: {
  sand: boolean
  data: MapDataPayload
  svg: SVGSVGElement
  view: ViewBox
  onSelect: (id: string) => void
  focused: string | null
}) {
  const el = useRef<HTMLDivElement>(null)
  const [{ w, h, overlay }, size] = useState({ w: 0, h: 0, overlay: false })
  useLayoutEffect(() => {
    const node = el.current
    if (!node) return
    // Landscape phones put the controls in the header. That space on
    // the map is then available for labels above a known path.
    const controls = node.parentElement?.querySelector<HTMLElement>('.atlas-controls')
    const update = () => size({ w: node.clientWidth, h: node.clientHeight, overlay: !!controls?.offsetWidth })
    update()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(update)
    observer.observe(node)
    if (controls) observer.observe(controls)
    return () => observer.disconnect()
  }, [])
  const frontier = useMemo(() => mapGeometry(data, svg), [data, svg])
  const { sites } = frontier
  const pins = screenSites(sites, view, w, h)
  const roads = trails(sites)
  const compact = h < 330 || w < 340
  const across = h < 400 || w < 340 || sites.length > 3
  const visible = pins.filter(({ x, y }) => x >= 0 && x <= w && y >= 0 && y <= h)
  const scale = Math.min(1.45, Math.sqrt(FULL_VB.w / view.w))
  const radius = sand ? Math.max(23, Math.min(118, Math.min(h, w) * (sites.length > 3 ? 0.118 : 0.15) * scale)) : Math.max(
    22,
    Math.min(sites.length > 3 ? 53 : 78, Math.min(h, w) * (sites.length > 3 ? 0.088 : 0.108) * scale),
  )
  const party = visible.find((s) => s.room.id === data.currentLocationId)
  const labels = new Map<string, { left: number; top: number; width: number; above: boolean }>()
  const bounds = visible.map(({ x, y }) => ({ x, y, w: radius * 1.55, h: radius * 1.48 }))
  const branches = trailheads(frontier, visible, view, w, h, radius, data.currentLocationId, sand)
  for (const { x, y, startX, startY } of branches) {
    bounds.push({ x, y, w: 25, h: 25 })
    bounds.push({ x: (x + startX) / 2, y: (y + startY) / 2, w: 12, h: 12 })
  }
  const lowerTools = across && branches.some((b) => b.x > w - 165 && b.y < 68)
  const tools = across
    ? { x: w - 79, y: lowerTools ? h - 35 : 29, w: 158, h: 62 }
    : { x: w - 30, y: h - 84, w: 60, h: 168 }
  if (overlay) bounds.push(tools)
  // Protect the current and selected names first. Dense encounters keep
  // full, operable names in Notes even where a caption won't fit.
  const priority = (id: string) => (id === focused ? 2 : id === data.currentLocationId ? 1 : 0)
  for (const { x, y, room } of [...visible].sort((a, b) => priority(b.room.id) - priority(a.room.id))) {
    if (sand) break
    const current = room.id === data.currentLocationId
    const preferredWidth = Math.min(
      w * 0.54,
      Math.max(
        current ? (w > 530 ? 134 : 102) : 75,
        Math.min(260, (room.name?.length ?? 0) * (compact ? 7.6 : w > 530 ? 11.6 : 9) + 19),
      ),
    )
    const wraps = (room.name?.length ?? 0) * (compact ? 8 : w > 530 ? 11.6 : 10) > preferredWidth - 12
    const height =
      (current ? (compact ? 46 : 59) : compact ? 21 : 28) +
      (wraps ? (compact ? 17 : 24) : 0) +
      (current && wraps && w <= 340 ? 17 : 0)
    const centered = Math.max(
      3,
      Math.min(w - preferredWidth - (!overlay || across || y < h - 220 ? 4 : 64), x - preferredWidth / 2),
    )
    const gap = current ? 22 : radius * 0.86
    const vertical = current && y < h * 0.6 ? [y - gap - height, y + gap] : [y + gap, y - gap - height]
    const choices = vertical.map((top) => ({ top, left: centered, width: preferredWidth }))
    if (current && (branches.length || wraps) && w > 530) {
      // Leave the route down the screen visible, even if the last word
      // needs to wrap near the edge of a landscape phone.
      const width = Math.min(preferredWidth, w - x - 28)
      if (width >= preferredWidth * 0.8) choices.unshift({ left: x + 24, top: y - height / 2, width })
      choices.push({ left: x - preferredWidth - 24, top: y - height / 2, width: preferredWidth })
    }
    // With several frontier markers close together, try a narrower caption
    // beside the beacon before looking just beyond the question marks.
    if (current) {
      const narrow = Math.min(preferredWidth, Math.max(106, Math.min(200, w * 0.36)))
      const middle = Math.max(3, Math.min(h - height - 4, y - height / 2))
      const right = w - (!overlay || across || middle + height < h - 168 ? 4 : 64)
      for (const offset of [0, 26, 54, 84]) {
        for (const top of [y - gap - height - offset, y + gap + offset]) {
          if (offset) choices.push({ top, left: centered, width: preferredWidth })
          choices.push({ top, left: Math.min(w - narrow - 4, x - 18), width: narrow })
          choices.push({ top, left: Math.max(4, x + 18 - narrow), width: narrow })
        }
        const east = x + gap + offset
        const west = x - gap - offset
        const minWidth = compact ? 84 : 100
        const eastWidth = Math.min(preferredWidth, right - east)
        const westWidth = Math.min(preferredWidth, west - 4)
        if (eastWidth >= minWidth) choices.push({ top: middle, left: east, width: eastWidth })
        if (westWidth >= minWidth) choices.push({ top: middle, left: west - westWidth, width: westWidth })
      }
    }
    const pos = choices.find(
      ({ left, top, width }) =>
        left >= 2 &&
        left + width <= w - 2 &&
        top >= 2 &&
        top + height < h - 3 &&
        !bounds.some(
          (b) =>
            Math.abs(left + width / 2 - b.x) < (width + b.w) / 2 &&
            Math.abs(top + height / 2 - b.y) < (height + b.h) / 2 &&
            !(b.x === x && b.y === y),
        ),
    )
    if (pos === undefined && priority(room.id) === 0) continue
    const { top, left, width } = pos ?? {
      top: y > h / 2 ? y - gap - height : y + gap,
      left: centered,
      width: preferredWidth,
    }
    // Anchor the bottom edge of a label above a pin, so a wrapped name
    // can never extend down over the party beacon.
    const above = top + height <= y - gap + 0.5
    labels.set(room.id, { top: above ? top + height : top, left, width, above })
    bounds.push({ x: left + width / 2, y: top + height / 2, w: width, h: height })
  }
  const moveCompass = bounds.some((b) => b.x - b.w / 2 < 64 && b.y - b.h / 2 < 77)
  const surface = terrain(data.area)
  // Lock terrain to its openings while exploring. Stretching or clamping the
  // backdrop on overscroll would slide new land under a discovered pin.
  const complete = fullyExplored(data)
  const framed = ['town', 'earth', 'dungeon', 'cavern'].includes(surface)
  const scene = framed && complete ? clampViewBox(view) : view
  const paddingX = framed ? 0 : complete ? Math.max(120, -view.x, view.x + view.w - FULL_VB.w) : 120
  const paddingY = framed ? 0 : complete ? Math.max(90, -view.y, view.y + view.h - FULL_VB.h) : 90
  return (
    <div
      ref={el}
      className="atlas-paint"
      data-sand={sand}
      data-terrain={surface}
      data-framed={framed}
      data-across={across}
      data-move-compass={moveCompass}
      data-lower-tools={lowerTools}
    >
      {sand ? <div className="sand-case"><SandWind /></div> : <div
        className="atlas-ground"
        style={{
          width: (100 * (FULL_VB.w + 2 * paddingX)) / view.w + '%',
          height: (100 * (FULL_VB.h + 2 * paddingY)) / view.h + '%',
          left: (-100 * (scene.x + paddingX)) / view.w + '%',
          top: (-100 * (scene.y + paddingY)) / view.h + '%',
        }}
      >
        <MapArt file={data.area.art} bundled={shippedTerrain(data, surface)} />
      </div>}
      {!complete && (
        <ExplorationFog
          sites={sites}
          roads={roads}
          hidden={frontier.hidden}
          radius={clearingRadius(data.map.grid)}
          view={view}
        />
      )}
      <div className="atlas-mist" />
      <svg className="atlas-trails" width="100%" height="100%" aria-hidden="true">
        <g transform={`scale(${w / view.w} ${h / view.h}) translate(${-view.x} ${-view.y})`}>
          {roads.map(({ key, line: path }) => (
            <g key={key}>
              <path className="atlas-under" d={path} />
              <path className="atlas-track" d={path} />
            </g>
          ))}
        </g>
        {branches.map(({ key, x, y, startX, startY, span }) => (
          <g key={key} className="atlas-frontier">
            {Array.from({ length: Math.max(1, Math.round((span - 10) / 8)) }, (_, i) => {
              const t = Math.min(0.85, ((i + 0.5) * 8) / span)
              return (
                <circle
                  key={i}
                  cx={startX + (x - startX) * t}
                  cy={startY + (y - startY) * t}
                  r={2.6 - t}
                  opacity={1 - 0.45 * t}
                />
              )
            })}
            {sand ? (
              <path transform={`translate(${x} ${y})`} style={{ fill: '#fff9c5' }}
                d="M0 -11L2 -2L10 0L2 2L0 11L-2 2L-10 0L-2 -2Z" />
            ) : (
              <>
                <circle cx={x} cy={y} r="10" fill="#061922" stroke="#f8cf7c" strokeWidth="1.25" />
                <text x={x} y={y + 5} textAnchor="middle">?</text>
              </>
            )}
          </g>
        ))}
      </svg>
      {visible.map((site) => {
        const { room, x, y } = site
        const current = site === party
        // Constrain the caption independently of its pin. In a narrow
        // sidebar a centered label can extend past the edge of the case.
        const labelInset = Math.min(w * .21, 105) + 6
        const labelOffset = Math.max(labelInset, Math.min(x, w - labelInset)) - x
        const caption = !sand && labels.get(room.id)
        const nearest = visible.reduce(
          (d, n) => (n === site ? d : Math.min(d, Math.hypot(x - n.x, y - n.y))),
          Infinity,
        )
        // Leave room for short exit stubs and the raised lower lip of the case.
        const exitSpace = sand ? Math.min(...branches.filter(b => b.from === room.id)
          .map(b => Math.hypot(b.x - x, b.y - y))) : Infinity
        const span = sand
          ? Math.max(44, Math.min(radius * 2, nearest * 0.85, exitSpace * 1.42,
              2.15 * Math.max(0, Math.min(y - h * 0.08, h * 0.828 - y))))
          : Math.max(44, Math.min(radius * 2, nearest * 0.78))
        return (
          <button
            type="button"
            key={room.id}
            className="atlas-pin"
            aria-label={'Focus ' + room.name}
            title={room.name}
            aria-current={current ? 'location' : undefined}
            data-focused={focused === room.id}
            style={{ left: x - span / 2, top: y - span / 2, width: span, height: span }}
            onClick={() => onSelect(room.id)}
          >
            {sand ? <SandPlace room={room} /> : !current && <Landmark room={room} area={data} />}
            {current && <span className="atlas-beacon" />}
            {sand && (
              <span className="sand-name" data-above={y > h * .6}
                style={{ left: span / 2 + labelOffset }}>{room.name}</span>
            )}
            {caption && (
              <span
                className="atlas-caption"
                style={{
                  left: caption.left - x + span / 2,
                  top: caption.top - y + span / 2,
                  width: caption.width,
                  transform: caption.above ? 'translateY(-100%)' : undefined,
                }}
              >
                <span>{room.name}</span>
                {current && <em>You are here</em>}
              </span>
            )}
          </button>
        )
      })}
      {!sand && <Compass />}
    </div>
  )
}

export function MapSurface({
  data,
  stage,
  svg,
  view,
  onView,
  onFit,
  onWhole,
  onToggle,
  onSelect,
  focused,
  warning,
  theme,
  expanded,
  chart,
  onChart,
  sand,
  onSand,
}: SurfaceProps) {
  const floor = useMemo(() => (data && !chart && !sand ? interiorPlan(data) : null), [data, chart, sand])
  const chartMap = useMemo(() => (chart && data && svg ? mapGeometry(data, svg) : null), [chart, data, svg])
  const setTheme = useSettings((s) => s.setMapTheme)
  const [header, setHeader] = useState<HTMLElement | null>(null)
  const [options, showOptions] = useState(false)
  useLayoutEffect(() => {
    if (!expanded) setHeader(document.getElementById('mq-map-actions'))
  }, [expanded])
  const current = data?.currentLocationId
  const here = !!svg && !!current && data.revealed.includes(current)
  const zoom = (factor: number) => {
    const width = Math.max(240, Math.min(1200, view.w * factor))
    onView(
      clampViewBox(
        {
          x: view.x + (view.w - width) / 2,
          y: view.y + (view.h - width * 0.75) / 2,
          w: width,
          h: 0,
        },
        !chart,
      ),
    )
  }
  const toggle = theme === 'night' ? '☾ night' : '☀ day'

  const light = (
    <button
      className="neq-map-btn"
      title={theme === 'night' ? 'Switch to day' : 'Switch to night'}
      aria-pressed={theme === 'night'}
      onClick={() => setTheme(theme === 'night' ? 'day' : 'night')}
    >
      <MapIcon icon={theme} />
      <span className="atlas-sr">{toggle}</span>
    </button>
  )
  const reset = (
    <button className="neq-map-btn" title="Fit discoveries" disabled={!svg} onClick={onFit}>
      <MapIcon icon="reset" />
      <span className="atlas-sr">⊙ fit</span>
    </button>
  )
  const controls = (
    <div className="atlas-controls">
      <button aria-label="Zoom in" disabled={view.w <= 240} onClick={() => zoom(0.76)}>
        <MapIcon icon="plus" />
      </button>
      <button aria-label="Zoom out" disabled={view.w >= 1200} onClick={() => zoom(1 / 0.76)}>
        <MapIcon icon="minus" />
      </button>
      <button aria-label="Center on party" disabled={!here} onClick={() => current && onSelect(current)}>
        <MapIcon icon="locate" />
      </button>
    </div>
  )
  return (
    <div className="atlas-surface" data-chart={chart}>
      {header &&
        createPortal(
          <>
            {light}
            {svg && controls}
            {reset}
            <button aria-label="Map options" aria-expanded={options} onClick={() => showOptions(!options)}>
              <MapIcon icon="more" />
            </button>
          </>,
          header,
        )}
      {(!header || options) && (
        <div className="atlas-tools">
          {!header && light}
          <button
            title={chart ? 'Show illustrated map' : 'Show original chart'}
            aria-pressed={chart}
            onClick={() => {
              onChart(!chart)
              showOptions(false)
            }}
          >
            <MapIcon icon={chart ? 'art' : 'chart'} />
            {chart ? 'Illustrated' : 'Chart'}
          </button>
          {!chart && <button
            title={sand ? 'Show landscape and floor plans' : 'Show sand compass'}
            aria-label={sand ? 'Show landscape and floor plans' : 'Show sand compass'}
            aria-pressed={sand}
            onClick={() => { onSand(!sand); showOptions(false) }}
          >
            <MapIcon icon={sand ? 'art' : 'locate'} />
          </button>}
          <span className="atlas-zoom">{zoomPercent(view)}%</span>
          {!header && reset}
          <button
            className="neq-map-btn"
            title="Whole area"
            disabled={!svg}
            onClick={() => {
              onWhole()
              showOptions(false)
            }}
          >
            <MapIcon icon="whole" />
            <span className="atlas-sr">▭ whole</span>
          </button>
          {!header && (
            <button
              className="neq-map-btn"
              title={expanded ? 'Close map' : 'Expand map'}
              disabled={!data}
              onClick={(event) => {
                // WebKit doesn't focus a clicked button. Give the dialog a
                // reliable place to return keyboard focus when it closes.
                if (!expanded) event.currentTarget.focus({ preventScroll: true })
                onToggle()
              }}
            >
              <MapIcon icon={expanded ? 'close' : 'big'} />
              <span className="atlas-sr">{expanded ? '✕ close' : '⤢ expand'}</span>
            </button>
          )}
        </div>
      )}
      {warning && (
        <div className="atlas-warning">
          <span className="neq-map-warn" role="img" aria-label={warning} title={warning}>
            ⚠
          </span>{' '}
          {warning}
        </div>
      )}
      <div className="atlas-window">
        {chartMap && data && !fullyExplored(data) && (
          <ExplorationFog
            key={data.areaId}
            sites={chartMap.sites}
            roads={trails(chartMap.sites)}
            hidden={chartMap.hidden}
            radius={clearingRadius(data.map.grid)}
            view={view}
            contain
          />
        )}
        <div ref={stage} className="neq-map-stage" aria-hidden={!chart} />
        {!data ? (
          <div className="neq-map-placeholder">The map is blank&hellip;</div>
        ) : !svg ? (
          <ExplorationFog sites={[]} radius={0} view={view} />
        ) : (
          <>
            {!chart &&
              (floor ? (
                <InteriorMap
                  key={data.areaId}
                  plan={floor}
                  terrain={terrain(data.area)}
                  onArtError={() => onChart(true)}
                  view={view}
                  current={data.currentLocationId}
                  focused={focused}
                  onSelect={onSelect}
                  backdrop={data.area.art && <MapArt file={data.area.art} />}
                />
              ) : (
                <PaintedWorld
                  sand={sand}
                  key={data.areaId}
                  data={data}
                  svg={svg}
                  view={view}
                  onSelect={onSelect}
                  focused={focused}
                />
              ))}
            {chart && here && (
              <span className="neq-map-here-pill">
                <i aria-hidden="true" />
                You are here
              </span>
            )}
            {controls}
          </>
        )}
      </div>
    </div>
  )
}
