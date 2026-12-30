import { interiorView } from './interiorPlan'
import { frameDiscoveries } from './atlasGeometry'
import { MapSurface } from './Atlas'
/**
 * Full-screen map (plan Task 5): the rail's fog-of-war map and Explorer's
 * Notes, side by side at a size you can actually read.
 *
 * This renders a SECOND, independent mapper instance rather than moving the
 * rail's -- createMap owns its container's innerHTML, so one handle can't be
 * re-parented, and the two views want different label scales anyway. It
 * therefore keeps its own handle, pan/zoom wiring and zoom readout, and
 * deliberately does NOT touch `mapTabCache`: the modal is a transient look
 * around, not a change to the view the rail restores on remount.
 *
 * It portals to document.body so that marking the app root `inert` (to keep
 * the background out of the tab order while the dialog is open) can't
 * disable the dialog itself.
 */
import { useCallback, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { createMap, type MapperHandle } from 'mapper-lib'
import type { MapTheme } from '../../stores'
import type { MapDataPayload } from '../../types/map'
import { DialogShell } from '../dialogs/DialogShell'
import { ExplorerNotes } from './ExplorerNotes'
import {
  FULL_VB,
  applyCurrentMarker,
  computeAutoFitViewBox,
  focusRoom,
  hasDiscoveries,
  setViewBox,
  structuralKey,
  wirePanZoom,
  type ViewBox,
} from './useMapPanZoom'

export interface MapModalProps {
  mapData: MapDataPayload
  theme: MapTheme
  initialSand?: boolean
  initialChart?: boolean
  warning?: string | null
  onClose: () => void
}

export function MapModal({ mapData, theme, onClose, initialChart = false, initialSand = true, warning }: MapModalProps) {
  const stageRef = useRef<HTMLDivElement>(null)
  const handleRef = useRef<MapperHandle | null>(null)
  const keyRef = useRef('')
  const panZoomCleanupRef = useRef<(() => void) | null>(null)
  const [drawing, setDrawing] = useState<SVGSVGElement | null>(null)
  const [sand, setSand] = useState(initialSand)
  const [chart, setChart] = useState(initialChart)
  const locationRef = useRef(mapData.currentLocationId)
  const lastSand = useRef(sand)
  const lastChart = useRef(chart)
  const [camera, setCamera] = useState(FULL_VB)
  const [focusedRowId, setFocusedRowId] = useState<string | null>(null)

  // Same spoiler guard as the rail: never mark a room the payload hasn't
  // revealed, or the marker would leak the party's position through fog. The
  // legend pill below is gated on the same value, so it never explains a
  // marker that isn't drawn.
  const currentIsRevealed =
    mapData.currentLocationId !== null && mapData.revealed.includes(mapData.currentLocationId)

  const handleFit = useCallback(() => {
    setFocusedRowId(null)
    const svg = handleRef.current?.svg
    if (!svg) return
    const fit = frameDiscoveries(mapData, svg, computeAutoFitViewBox(svg, mapData.revealed), chart, sand)
    setViewBox(svg, fit)
    setCamera(fit)
  }, [mapData, chart, sand])

  // DialogShell owns nested inertness, focus and scroll locking.

  useLayoutEffect(() => {
    const el = stageRef.current
    if (!el) return
    if (!hasDiscoveries(mapData)) {
      handleRef.current?.destroy()
      handleRef.current = null
      keyRef.current = ''
      setDrawing(null)
      setFocusedRowId(null)
      setCamera(FULL_VB)
      return
    }

    // The palette is baked into the rendered SVG by createMap, so a theme
    // change is a rebuild trigger just like a structural one.
    const relocated = locationRef.current !== mapData.currentLocationId
    locationRef.current = mapData.currentLocationId
    if (relocated) setFocusedRowId(null)
    const key = structuralKey(mapData) + '|' + theme
    // Rebuild only when the map's structure or palette actually changed (or
    // there's no live handle to reuse). `mapData` is a fresh object on every
    // socket refresh, so keying off its identity would tear the map down and
    // snap back to auto-fit mid-look, throwing away the user's pan/zoom.
    if (key !== keyRef.current || !handleRef.current) {
      handleRef.current?.destroy()
      const handle = createMap(el, mapData.map, mapData.area, {
        uid: 'neqmapmodal',
        fontCss: false,
        quiet: true,
        labelScale: 1.4,
        palette: theme,
        // The modal opens onto an already-explored map: replay the reveal set
        // instantly rather than re-running the discovery animation.
        instant: true,
      })
      handleRef.current = handle
      setDrawing(handle.svg)
      if (!keyRef.current.startsWith(mapData.areaId + ':')) setFocusedRowId(null)
      keyRef.current = key
      // A fresh SVG starts at mapper-lib's full-map viewBox, so auto-fit is
      // the right view here (unlike the refresh path below, which must leave
      // whatever the user is looking at alone).
      handle.setRevealed(mapData.revealed)
      applyCurrentMarker(handle.svg, currentIsRevealed ? mapData.currentLocationId : null)
      handleFit()
    } else {
      // Same map, new payload: fold in the server's revealed set and move the
      // marker in place. The instance is `instant`, so setRevealed applies
      // without animation; the viewBox and zoom% are deliberately untouched.
      const handle = handleRef.current
      const lost = handle.revealed().some((id) => !mapData.revealed.includes(id))
      handle.setRevealed(mapData.revealed)
      applyCurrentMarker(handle.svg, currentIsRevealed ? mapData.currentLocationId : null)
      if (relocated || lost || lastChart.current !== chart || lastSand.current !== sand) handleFit()
    }
    lastSand.current = sand
    lastChart.current = chart

    // Wired once against a getter, so it survives the rebuilds above and is
    // torn down exactly once, by the unmount effect below.
    if (!panZoomCleanupRef.current) {
      panZoomCleanupRef.current = wirePanZoom(
        el.parentElement ?? el,
        () => handleRef.current?.svg ?? null,
        (vb: ViewBox) => setCamera(vb),
      )
    }
  }, [mapData, theme, chart, sand, currentIsRevealed, handleFit])

  // StrictMode-safe teardown: removes the pan/zoom listeners and destroys the
  // rendered SVG once, on unmount. The effect above then rebuilds on a
  // remount because `handleRef.current` is null.
  useLayoutEffect(
    () => () => {
      panZoomCleanupRef.current?.()
      panZoomCleanupRef.current = null
      handleRef.current?.destroy()
      handleRef.current = null
    },
    [],
  )

  function view(vb: ViewBox) {
    const svg = handleRef.current?.svg
    if (!svg) return
    setViewBox(svg, vb)
    setCamera(vb)
  }

  function handleRowClick(roomId: string) {
    setFocusedRowId(roomId)
    const svg = handleRef.current?.svg
    const floor = !sand && !chart && interiorView(mapData, roomId)
    if (floor) view(floor)
    else if (svg) focusRoom(svg, roomId, (vb) => setCamera(vb))
  }

  return createPortal(
    <DialogShell
      className="atlas-dialog"
      title={mapData.areaName}
      onClose={onClose}
      maxWidth="min(1400px, 96vw)"
    >
      <div className="neq-map-modal" data-map-theme={theme}>
        <MapSurface
          data={mapData}
          stage={stageRef}
          svg={drawing}
          view={camera}
          onView={view}
          onFit={handleFit}
          onWhole={() => {
            setFocusedRowId(null)
            view(FULL_VB)
          }}
          onToggle={onClose}
          onSelect={handleRowClick}
          focused={focusedRowId}
          theme={theme}
          chart={chart}
          onChart={setChart}
          sand={sand}
          onSand={setSand}
          warning={warning}
          expanded
        />
        <ExplorerNotes
          key={mapData.areaId}
          mapData={mapData}
          focusedRowId={focusedRowId}
          onRowClick={handleRowClick}
          variant="modal"
        />
      </div>
    </DialogShell>,
    document.body,
  )
}
