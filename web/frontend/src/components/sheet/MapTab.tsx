import { interiorView } from './interiorPlan'
import { frameDiscoveries } from './atlasGeometry'
import { MapSurface } from './Atlas'
/**
 * Map tab (plan Task 7): spoiler-safe fog-of-war map for the party's current
 * area, rendered by the vendored mapper library against the server's
 * MapDataPayload projection. Auto-fit/pan-zoom/current-room pulse are ported
 * from demo/neq-rail.html, the proven mockup referenced by the task brief.
 *
 * The server's visited-room set is the only source of truth for what's
 * revealed -- this component never invents reveal state of its own;
 * `mapData.revealed` is re-applied (grown OR shrunk) on every payload. A
 * shrink (e.g. a campaign reset re-fogging rooms) can't be expressed as an
 * animated delta, so it goes through `setRevealed` instead of `reveal()`.
 */
import { useLayoutEffect, useRef, useState } from 'react'
import { createMap, type MapperHandle } from 'mapper-lib'
import { useWorld } from '../../stores'
import { useSettings } from '../../stores/settings'
import { ExplorerNotes } from './ExplorerNotes'
import { MapModal } from './MapModal'
import {
  FULL_VB,
  applyCurrentMarker,
  computeAutoFitViewBox,
  diffReveals,
  focusRoom,
  hasDiscoveries,
  mapTabCache as cache,
  setViewBox,
  structuralKey,
  wirePanZoom,
  type ViewBox,
} from './useMapPanZoom'

export function MapTab({ desktop = false }: { desktop?: boolean } = {}) {
  const mapData = useWorld((s) => s.mapData)
  const mapDataError = useWorld((s) => s.mapDataError)
  const currentAreaId = useWorld((s) => s.location?.currentAreaId ?? null)
  const mapTheme = useSettings((s) => s.mapTheme)

  const stageRef = useRef<HTMLDivElement>(null)
  const handleRef = useRef<MapperHandle | null>(null)
  const keyRef = useRef(cache.key)
  const userTouchedRef = useRef(cache.userTouched)
  const panZoomCleanupRef = useRef<(() => void) | null>(null)
  // Which palette the live handle was built with, so the effect can tell a
  // theme-only rebuild (animate nothing, the rooms are already revealed)
  // apart from a structural one (animate the newly revealed rooms).
  const prevThemeRef = useRef(mapTheme)
  const [drawing, setDrawing] = useState<SVGSVGElement | null>(null)
  const [sand, setSand] = useState(cache.sand)
  const [chart, setChart] = useState(cache.chart)
  const [camera, setCamera] = useState(cache.viewBox)
  const [focusedRowId, setFocusedRowId] = useState<string | null>(null)
  const [expanded, setExpanded] = useState(false)

  // React#7 (defensive): only draw the "you are here" marker when the current
  // room is actually in the revealed set. The server projection guarantees
  // current in revealed, but if that invariant ever slipped, rendering the
  // marker on a fogged (opacity-0) room would leak the party's position -- so
  // guard it client-side too. Computed at render scope because the legend pill
  // is gated on exactly the same condition as the marker.
  const currentIsRevealed =
    !!mapData && mapData.currentLocationId !== null && mapData.revealed.includes(mapData.currentLocationId)

  // Toolbar warning glyph: a server-side map-data error takes precedence,
  // otherwise flag the "you have moved on but this map hasn't" case (the map
  // payload lags a cross-area move, or failed to refresh after one).
  const warning =
    mapDataError ??
    (mapData && currentAreaId && mapData.areaId !== currentAreaId
      ? `Map is showing ${mapData.areaId}; you are in ${currentAreaId}`
      : null)

  // Shared by wheel-zoom/drag-pan (wirePanZoom's onChange) and an Explorer's
  // Notes row click (focusRoom's onChange) -- both are "the user chose a
  // view", so both mark userTouched and persist the resulting viewBox the
  // same way the D1 full-map click already does.
  function markTouched(vb: ViewBox) {
    userTouchedRef.current = true
    cache.userTouched = true
    cache.viewBox = vb
    setCamera(vb)
  }

  // Apply a smaller reveal set before the browser can paint the old chart.
  useLayoutEffect(() => {
    const el = stageRef.current
    if (!el) return

    if (!mapData || !hasDiscoveries(mapData)) {
      // F5: nothing to show (no active area yet, or a campaign reset) --
      // tear down any previously rendered map rather than leaving a stale
      // one sitting under the placeholder overlay.
      if (handleRef.current) {
        panZoomCleanupRef.current?.()
        panZoomCleanupRef.current = null
        handleRef.current.destroy()
        handleRef.current = null
      }
      setDrawing(null)
      setFocusedRowId(null)
      setCamera(FULL_VB)
      keyRef.current = ''
      cache.location = null
      cache.key = ''
      cache.revealed = []
      // N14: the modal renders off `expanded && mapData`, so leaving
      // `expanded` true here would spring the full-screen view back open the
      // moment a new payload arrives. Closing the map closes the modal.
      if (!mapData) setExpanded(false)
      return
    }

    // The palette is baked into the rendered SVG by createMap, so a theme
    // change is a rebuild trigger just like a structural one -- hence its
    // presence in the key.
    const structural = structuralKey(mapData) + '|' + mapTheme
    // Rebuild when the structure actually changed, OR when this effect run
    // has no live handle to work with (first mount of a fresh component
    // instance, or the handle was torn down by an unmount/StrictMode
    // cleanup since the last run) -- `structural === keyRef.current` alone
    // isn't enough to prove a handle exists.
    if (structural !== keyRef.current || !handleRef.current) {
      const sameArea = keyRef.current.startsWith(mapData.areaId + ':')
      // Only an AREA change invalidates the row-focus highlight -- room ids
      // can recur across areas/modules, so a stale focusedRowId could light
      // up an unrelated row in the new map. A same-area structural change
      // (e.g. discovering a new room) leaves any already-focused row's id
      // still valid, so the highlight should survive it (F5).
      if (!sameArea) setFocusedRowId(null)
      // A rebuild that only swaps the palette re-reveals a set the user is
      // already looking at, so replay it instantly -- re-running the reveal
      // animation over an unchanged map would read as a glitch.
      const themeOnly =
        handleRef.current !== null &&
        keyRef.current.startsWith(structuralKey(mapData) + '|') &&
        prevThemeRef.current !== mapTheme
      const prevRevealed = sameArea ? (handleRef.current?.revealed() ?? cache.revealed) : []
      handleRef.current?.destroy()
      handleRef.current = createMap(el, mapData.map, mapData.area, {
        uid: 'neqmap',
        fontCss: false,
        quiet: true,
        labelScale: 1.6,
        palette: mapTheme,
        ...(themeOnly ? { instant: true } : {}),
      })
      prevThemeRef.current = mapTheme
      handleRef.current.setRevealed(prevRevealed.filter((id) => mapData.revealed.includes(id)))
      keyRef.current = structural
      cache.key = structural
      if (!sameArea) {
        // N1(b): a cross-area move must also drop the *cached* touched/view
        // state, not just the ref -- otherwise a pan in area A permanently
        // suppresses auto-fit on every future remount into area B (the ref
        // is per-instance and would reset fine on its own, but a remount
        // re-seeds it FROM this same cache, so a stale cache.userTouched=true
        // would immediately re-arm the suppression).
        userTouchedRef.current = false
        cache.userTouched = false
        cache.viewBox = FULL_VB
      } else if (userTouchedRef.current) {
        // N1(a): a same-area rebuild (e.g. remount after a tab switch, or a
        // structural change like a redacted room getting its name) creates a
        // brand-new SVG at mapper-lib's default full-map viewBox. If the
        // user had manually panned/zoomed before, restore that view instead
        // of silently reverting to full-map while the zoom indicator (seeded
        // from the same cache) claims otherwise.
        setViewBox(handleRef.current.svg, cache.viewBox)
        setCamera(cache.viewBox)
      }
    }

    const handle = handleRef.current
    if (!handle) return

    // F2: the server's revealed set can shrink (a reset re-fogging rooms),
    // not just grow. A shrink can't be expressed as an animated delta, so
    // detect it and hand the whole set to setRevealed (fog.js handles
    // hiding previously-shown rooms); otherwise animate just the additions.
    const currentRevealed = handle.revealed()
    const shrunk = [...currentRevealed, ...cache.revealed].some((id) => !mapData.revealed.includes(id))
    if (shrunk) {
      handle.setRevealed(mapData.revealed)
    } else {
      for (const id of diffReveals(currentRevealed, mapData.revealed)) handle.reveal(id)
    }
    cache.revealed = handle.revealed()
    setDrawing(handle.svg)
    if (shrunk) {
      setFocusedRowId(null)
      userTouchedRef.current = false
      cache.userTouched = false
    }

    applyCurrentMarker(handle.svg, currentIsRevealed ? mapData.currentLocationId : null)

    const relocated = cache.location !== mapData.currentLocationId
    cache.location = mapData.currentLocationId
    if (relocated || cache.chart !== chart || cache.sand !== sand) setFocusedRowId(null)
    if (cache.chart !== chart || cache.sand !== sand || relocated) {
      cache.sand = sand
      cache.chart = chart
      cache.userTouched = userTouchedRef.current = false
    }
    if (!userTouchedRef.current) {
      const fit = frameDiscoveries(
        mapData,
        handle.svg,
        computeAutoFitViewBox(handle.svg, mapData.revealed),
        chart,
        sand,
      )
      cache.viewBox = fit
      setViewBox(handle.svg, fit)
      setCamera(fit)
    }

    if (!panZoomCleanupRef.current) {
      panZoomCleanupRef.current = wirePanZoom(
        el.parentElement ?? el,
        () => handleRef.current?.svg ?? null,
        // N1(a) needs markTouched's cache.viewBox write: without it,
        // cache.viewBox only ever reflects the last auto-fit/reset/full-map
        // viewBox, never a live wheel-zoom/drag-pan position, so a same-area
        // remount would restore the wrong view.
        markTouched,
      )
    }
  }, [mapData, mapTheme, chart, sand, currentIsRevealed])

  // StrictMode-safe unmount: tears down pan/zoom listeners and the rendered
  // SVG so a remount never finds a dangling handle from a prior mount. Does
  // NOT clear keyRef/cache (F3) -- the next mount's effect run detects the
  // missing handle via `!handleRef.current` above and rebuilds, but reuses
  // the cached revealed/view state instead of animating from scratch.
  useLayoutEffect(
    () => () => {
      panZoomCleanupRef.current?.()
      panZoomCleanupRef.current = null
      handleRef.current?.destroy()
      handleRef.current = null
    },
    [],
  )

  function handleFit() {
    setFocusedRowId(null)
    const svg = handleRef.current?.svg
    if (!svg || !mapData) return
    // F4: recompute fresh rather than trusting a cached fit, which only
    // reflects whatever was revealed the last time auto-fit ran -- stale if
    // the party explored more rooms while the user had manually panned/
    // zoomed (auto-fit is skipped while userTouchedRef is true).
    const fit = frameDiscoveries(mapData, svg, computeAutoFitViewBox(svg, mapData.revealed), chart, sand)
    cache.viewBox = fit
    userTouchedRef.current = false
    cache.userTouched = false
    setViewBox(svg, fit)
    setCamera(fit)
  }

  function handleWhole() {
    setFocusedRowId(null)
    const svg = handleRef.current?.svg
    if (!svg) return
    userTouchedRef.current = true
    cache.userTouched = true
    // D1: full-map is a user view choice like any pan/zoom -- persist it so a
    // same-area remount restores full-map, not the previous cached view.
    cache.viewBox = FULL_VB
    setViewBox(svg, FULL_VB)
    setCamera(FULL_VB)
  }

  // Explorer's Notes row click: tight pan/zoom to that room (ported from
  // demo/neq-notes.js::onRowClick) plus the mockup's is-focused row
  // highlight.
  function handleRowClick(roomId: string) {
    const svg = handleRef.current?.svg
    if (!svg) return
    setFocusedRowId(roomId)
    const floor = !sand && !chart && mapData && interiorView(mapData, roomId)
    if (floor) {
      setViewBox(svg, floor)
      markTouched(floor)
    } else focusRoom(svg, roomId, markTouched)
  }

  return (
    <div className="neq-map-tab" data-map-theme={mapTheme}>
      <MapSurface
        data={mapData}
        stage={stageRef}
        svg={drawing}
        view={camera}
        onView={(vb) => {
          if (handleRef.current) setViewBox(handleRef.current.svg, vb)
          markTouched(vb)
        }}
        onFit={handleFit}
        onWhole={handleWhole}
        onToggle={() => setExpanded(true)}
        onSelect={handleRowClick}
        focused={focusedRowId}
        warning={warning}
        theme={mapTheme}
        chart={chart}
        onChart={setChart}
        sand={sand}
        onSand={setSand}
      />
      {mapData && (
        <ExplorerNotes
          key={mapData.areaId}
          mapData={mapData}
          focusedRowId={focusedRowId}
          onRowClick={handleRowClick}
          desktop={desktop} variant="rail"
        />
      )}
      {/* Independent second mapper instance (its own handle/pan-zoom/zoom%),
          portalled to document.body -- see MapModal. */}
      {expanded && mapData && (
        <MapModal
          mapData={mapData}
          initialChart={chart}
          initialSand={sand}
          warning={warning}
          theme={mapTheme}
          onClose={() => setExpanded(false)}
        />
      )}
    </div>
  )
}
