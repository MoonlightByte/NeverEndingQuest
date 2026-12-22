import { usePhone } from '../mobile/phoneContext'
/**
 * Right panel tab rail (plan Task 4.4d): Character / Inventory / Spells /
 * NPCs / Debug. Activating a tab emits its backing data request through the
 * frozen contract; components render purely from the Zustand stores.
 */
import { useEffect, useState } from 'react'
import { useDialogs, usePlayer, useWorld } from '../../stores'
import { requestTabData, type SheetTab } from './sheetRequests'
import { CharacterSheet } from './CharacterSheet'
import { InventoryTab } from './InventoryTab'
import { SpellsTab } from './SpellsTab'
import { NpcsTab } from './NpcsTab'
import { DebugTab } from './DebugTab'
import { MapTab } from './MapTab'
import { useEmberDesktop } from '../layout/EmberPresentation'
import { EmberIcon } from '../layout/EmberIcon'
import { storyBackdrop } from './shippedArt'
import { InventoryViewProvider } from './InventoryViewState'

const TABS: ReadonlyArray<{ id: SheetTab; label: string }> = [
  { id: 'character', label: 'Character' },
  { id: 'inventory', label: 'Inventory' },
  { id: 'spells', label: 'Spells & Magic' },
  { id: 'npcs', label: 'NPCs' },
]

// #2067: the Debug view is for a player's own machine; a hosted page build does not show it.
const isLocalEdition = (import.meta.env.VITE_EDITION ?? 'local') === 'local'


type DesktopNavigation = { tab: SheetTab; navigate: (tab: SheetTab) => void }

function SheetHeading({ desktop }: { desktop: DesktopNavigation }) {
  const location = useWorld(s => s.location)
  const map = useWorld(s => s.mapData)
  const name = usePlayer(s => s.stats?.name)
  const tab = desktop.tab
  return <div className="tavern-story-heading" style={storyBackdrop(location)}>
    <div><span className="tavern-eyebrow">{tab === 'map' ? 'Map' : String(name || 'Character')}</span>
      <h2>{tab === 'map' ? map?.areaName || location?.currentArea || 'Map' : tab === 'inventory' ? 'Inventory' : 'Spells & abilities'}</h2>
    </div>
    <button type="button" onClick={() => desktop.navigate('character')}>← Story</button>
  </div>
}

export function RightPanelTabs({ navigation }: { navigation?: DesktopNavigation } = {}) {
  const ember = useEmberDesktop()
  const [chosen, setChosen] = useState<SheetTab>('character')
  const desktop = ember ? navigation : undefined
  const setActive = navigation?.navigate ?? setChosen
  const phone = usePhone()
  const page = phone?.active ? phone.page : null
  const active = page === 'story' || page === 'dice' ? 'character' : page ?? navigation?.tab ?? chosen
  const browsing = desktop && (active === 'inventory' || active === 'map' || active === 'spells')

  useEffect(() => {
    requestTabData(active)
    const timer = window.setInterval(() => requestTabData(active), 5000)
    return () => window.clearInterval(timer)
  }, [active])

  return (
    <InventoryViewProvider>
    <div className="neq-rail-panel flex h-full min-h-0 flex-col overflow-hidden">
      <div role="tablist" aria-label="Party panel" className="neq-tabs flex h-10 shrink-0 bg-[#333]" onKeyDown={ember ? (event) => {
        if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
        const tabs = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="tab"]'))
        const index = tabs.indexOf(event.target as HTMLButtonElement)
        if (index < 0) return
        event.preventDefault()
        const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 : (index + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length
        tabs[next]?.focus()
        tabs[next]?.click()
      } : undefined}>
        {(ember ? [...TABS.filter(tab => tab.id !== 'npcs'), { id: 'map' as const, label: 'Map' }] : TABS).map((tab) => {
          const selected = active === tab.id
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={selected}
              aria-controls={ember ? 'ember-sheet-panel' : undefined}
              tabIndex={ember ? selected || (active === 'debug' && tab.id === 'character') ? 0 : -1 : undefined}
              onClick={() => setActive(tab.id)}
              className={
                'neq-tab-button flex-1 border-b-2 border-r border-card px-1 py-2 font-chrome text-xs font-bold transition-colors ' +
                (selected
                  ? 'border-accent bg-page text-accent'
                  : 'border-card text-secondary hover:text-primary')
              }
            >
              {ember && <EmberIcon name={tab.id === 'map' ? 'map' : tab.id === 'inventory' ? 'pack' : tab.id === 'spells' ? 'wand' : 'person'} />}
              {ember && tab.id === 'spells' ? <>Spells<span className="sr-only"> &amp; Magic</span></> : tab.label}
            </button>
          )
        })}
        {!ember && <><button type="button" onClick={() => useDialogs.getState().openDialog('journal')} className="neq-tab-button flex-1 border-b-2 border-r border-card px-1 py-2 font-chrome text-xs font-bold text-secondary hover:text-primary">Journal</button>
        {isLocalEdition && <button type="button" role="tab" aria-selected={active === 'debug'} onClick={() => setActive('debug')} className={'neq-tab-button flex-1 border-b-2 border-r border-card px-1 py-2 font-chrome text-xs font-bold ' + (active === 'debug' ? 'border-accent bg-panel text-accent' : 'border-card text-secondary hover:text-primary')}>Debug</button>}
        <button type="button" role="tab" aria-selected={active === 'map'} onClick={() => setActive('map')} className={'neq-tab-button flex-1 border-b-2 px-1 py-2 font-chrome text-xs font-bold ' + (active === 'map' ? 'border-accent bg-panel text-accent' : 'border-card text-secondary hover:text-primary')}>Map</button>
        </>}
      </div>
      <div role="tabpanel" id={ember ? 'ember-sheet-panel' : undefined} aria-label={ember ? active : undefined} className="min-h-0 flex-1 overflow-hidden">
        {browsing && <SheetHeading desktop={desktop} />}
        {active === 'character' && <CharacterSheet />}
        {active === 'inventory' && <InventoryTab desktop={!!desktop} />}
        {active === 'spells' && <SpellsTab desktop={!!desktop} />}
        {active === 'npcs' && <NpcsTab />}
        {isLocalEdition && active === 'debug' && <DebugTab />}
        {active === 'map' && <MapTab desktop={!!desktop} />}
      </div>
      {ember && <div className="ember-sheet-footer">
        {isLocalEdition && <button type="button" aria-pressed={active === 'debug'} onClick={() => setActive('debug')}><EmberIcon name="bug" />Debug</button>}
        <button type="button" onClick={() => useDialogs.getState().openDialog('journal')}><EmberIcon name="book" />Journal</button>
      </div>}
    </div>
    </InventoryViewProvider>
  )
}
