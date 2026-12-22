/**
 * Explorer's Notes card: the discovered-rooms list rendered beside (rail) or
 * inside (modal) the map. Extracted from MapTab so the full-screen MapModal
 * can render the same card without duplicating the list, the discovered/
 * undiscovered counts, or the current-row auto-scroll behaviour.
 *
 * Both the label and explicit reveal membership are required so a previous
 * name cannot light up a location after a campaign restore.
 */
import { unexploredExits } from './atlasGeometry'
import { Landmark } from './Atlas'
import { useEffect, useMemo, useRef, useState } from 'react'
import type { MapDataPayload, MapRoom } from '../../types/map'

/** A discovered room: one that has been revealed and so carries a name (see MapRoom's SECURITY NOTE cross-reference in types/map.ts). */
type DiscoveredRoom = MapRoom & { name: string }

export interface ExplorerNotesProps {
  mapData: MapDataPayload
  focusedRowId: string | null
  onRowClick: (roomId: string) => void
  /**
   * Which surface the card is rendered on. This is a LAYOUT switch only (it
   * picks the `neq-notes-wrap--rail` / `--modal` class); the content is
   * identical in both. In particular the area-description excerpt renders in
   * both variants by design (controller Ruling 8) -- the modal is a bigger
   * look at the same notes, not a reduced one.
   */
  desktop?: boolean
  variant: 'rail' | 'modal'
}

export function ExplorerNotes({ mapData, focusedRowId, onRowClick, variant, desktop }: ExplorerNotesProps) {
  const notesScrollRef = useRef<HTMLDivElement>(null)
  const [collapsed, collapse] = useState(false)
  const [query, filter] = useState('')
  const currentRowRef = useRef<HTMLButtonElement>(null)

  // Discovered rooms are simply the ones the server chose to name (see
  // types/map.ts -- unrevealed rooms never carry name/type), in id order so
  // the list doesn't reshuffle as new rooms get revealed out of discovery
  // order.
  const discovered = useMemo<DiscoveredRoom[]>(
    () =>
      mapData.map.rooms
        .filter((r): r is DiscoveredRoom => Boolean(r.name) && mapData.revealed.includes(r.id))
        .sort((a, b) => a.id.localeCompare(b.id)),
    [mapData],
  )
  const exits = useMemo(() => unexploredExits(mapData), [mapData])
  const canSearch = discovered.length > 7
  const matches =
    canSearch && query.trim()
      ? discovered.filter((room) =>
          [room.name, room.type].join(' ').toLowerCase().includes(query.trim().toLowerCase()),
        )
      : discovered
  const activeId = mapData.revealed.includes(focusedRowId ?? '') ? focusedRowId : mapData.currentLocationId
  const selected = discovered.find((room) => room.id === (desktop ? activeId : focusedRowId))
  const linked = selected ? discovered.filter((room) => selected.connections.includes(room.id)) : []
  const totalCount = mapData.map.rooms.length
  // Prefer the server-computed undiscoveredCount (counts real rooms not yet
  // revealed, independent of name leakage). Fall back to
  // totalCount - discovered.length for older payloads/fixtures that predate
  // it, so the header "N of M" and this line still sum to M, matching the
  // approved mockup, even if a revealed room ever arrives unnamed.
  const undiscoveredCount = mapData.undiscoveredCount ?? totalCount - discovered.length

  // The party's current room must always be visible on load/relocation --
  // scroll the notes list just far enough to bring it into view, without
  // disturbing the id-ordered layout otherwise. Manual scrollTop math (not
  // scrollIntoView): the latter also scrolls the overflow:hidden card
  // ancestor, dragging the pinned header out of view -- see
  // demo/neq-notes.js::buildNotesPanel for the same comment against the
  // mockup this is ported from.
  useEffect(() => {
    const scrollEl = notesScrollRef.current
    const currentRow = currentRowRef.current
    if (!scrollEl || !currentRow) return
    const raf = requestAnimationFrame(() => {
      const bottom = currentRow.offsetTop + currentRow.offsetHeight
      const view = scrollEl.clientHeight
      if (bottom > scrollEl.scrollTop + view) {
        scrollEl.scrollTop = bottom - view + 8
      } else if (currentRow.offsetTop < scrollEl.scrollTop) {
        scrollEl.scrollTop = currentRow.offsetTop - 8
      }
    })
    return () => cancelAnimationFrame(raf)
  }, [activeId, mapData.currentLocationId, discovered.length, collapsed, query])

  return (
    <>
    <div data-folded={collapsed} className={`neq-notes-wrap neq-notes-wrap--${variant}`}>
      <div className="neq-notes-card">
        <button
          className="neq-notes-header"
          type="button"
          aria-expanded={!collapsed}
          onClick={() => collapse(!collapsed)}
        >
          <span className="neq-notes-title">Explorer&rsquo;s Notes</span>
          <span className="neq-notes-progress">
            {discovered.length} of {totalCount} places discovered
          </span>
          <span className="atlas-fold" aria-hidden="true" />
        </button>
        {canSearch && !collapsed && (
          <input
            className="atlas-search"
            aria-label="Find a discovered place"
            type="search"
            placeholder="Find a place"
            value={query}
            onChange={(e) => filter(e.target.value)}
          />
        )}
        <div className="neq-notes-scroll" ref={notesScrollRef} hidden={collapsed}>
          <div className="neq-notes-list">
            {!matches.length && (
              <p className="atlas-empty">{discovered.length ? 'No matching places.' : 'No discoveries yet.'}</p>
            )}
            {matches.map((room) => {
              const count = exits.get(room.id)?.length ?? 0
              const isCurrent = room.id === mapData.currentLocationId
              const classes = ['neq-notes-row']
              if (isCurrent) classes.push('is-current')
              if (focusedRowId === room.id) classes.push('is-focused')
              return (
                <button
                  key={room.id}
                  type="button"
                  aria-current={isCurrent ? 'location' : undefined}
                  ref={room.id === activeId ? currentRowRef : undefined}
                  className={classes.join(' ')}
                  onClick={() => onRowClick(room.id)}
                >
                  <Landmark room={room} area={mapData} />
                  <span className="neq-notes-row-main">
                    {isCurrent && <span className="neq-notes-dot" aria-hidden="true" />}
                    <span className="neq-notes-row-name">{room.name}</span>
                    {count > 0 && (
                      <span className="atlas-exits">
                        <span aria-hidden="true">?</span>
                        {count} unexplored {count === 1 ? 'path' : 'paths'}
                      </span>
                    )}
                    {!desktop && selected === room && linked.length > 0 && (
                      <span className="atlas-linked">Paths to {linked.map((r) => r.name).join(' · ')}</span>
                    )}
                  </span>
                  <span className="neq-notes-row-type">
                    {isCurrent ? 'Current location' : (room.type ?? '')}
                  </span>
                </button>
              )
            })}
          </div>
          {undiscoveredCount > 0 && (
            <div className="neq-notes-undiscovered">
              &hellip;and {undiscoveredCount} {undiscoveredCount === 1 ? 'place' : 'places'} yet undiscovered.
            </div>
          )}
          {mapData.area.areaDescription && (
            <>
              <details open={variant === 'modal'} className="atlas-area">
                <summary>About {mapData.areaName}</summary>
                <div className="neq-notes-excerpt">{mapData.area.areaDescription}</div>
              </details>
            </>
          )}
        </div>
      </div>
    </div>
    {desktop && <aside className="desk-detail">
      <h2>Location</h2>
      {selected ? <div key={selected.id}>
        <Landmark room={selected} area={mapData} />
        <h3>{selected.name}</h3>
        <small>{selected.id === mapData.currentLocationId ? 'Current location' : selected.type}</small>
        <h4>Paths · {linked.length}</h4>
        {linked.map(room => <button key={room.id} onClick={() => onRowClick(room.id)}>{room.name} <span>›</span></button>)}
        {!!exits.get(selected.id)?.length && <p>Unexplored paths · {exits.get(selected.id)?.length}</p>}
      </div> : <p>Select a discovered location.</p>}
      <h4>Map key</h4>
      <p className="desk-key">Your location</p>
      <p className="desk-key">Known path</p>
      <p className="desk-key">Unexplored path</p>
    </aside>}
    </>
  )
}
