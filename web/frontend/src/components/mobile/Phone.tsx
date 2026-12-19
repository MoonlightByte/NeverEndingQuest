import { useState, type ReactNode } from 'react'
import { storyBackdrop } from '../sheet/shippedArt'
import { useDialogs, useWorld } from '../../stores'
import { DialogShell } from '../dialogs/DialogShell'
import { defaults, usePhone, type Page } from './phoneContext'

const tabs = [
  ['story', 'Story', 'M12 6Q7 2 2 4V20Q7 18 12 21Q17 18 22 20V4Q17 2 12 6V21'],
  [
    'character',
    'Character',
    'M3 19Q5 13 8 16L12 21L16 16Q19 13 21 19M5 13Q6 5 12 2Q18 5 19 13L13 8L5 13M9 12Q12 18 15 12',
  ],
  [
    'inventory',
    'Pack',
    'M10 5V2H14V5M5 19V8Q5 5 9 5H15Q19 5 19 8V19Q19 22 15 22H9Q5 22 5 19M5 10Q12 15 19 10M5 10H2V18H5M19 10H22V18H19M10 12V15H14V12',
  ],
  ['spells', 'Spells', 'M3 19L14 8L16 10L5 21Z M19 1V7M16 4H22M5 4V10M2 7H8M18 13V19M15 16H21'],
  ['dice', 'Dice', 'M12 1L22 7L20 18L12 23L4 18L2 7Z M12 1L6 14H18L12 1 M6 14L12 23L18 14L22 7H2L6 14L4 18'],
] as const
export function Glyph({ d }: { d: string }) {
  return (
    <svg
      aria-hidden="true"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d={d} />
    </svg>
  )
}
export const quill = 'M3 21L16 8M6 18Q3 14 8 9T22 2Q21 7 19 10L14 12L18 12Q11 19 6 18Z'
export function PhoneNav() {
  const { go, page } = usePhone()!
  return (
    <nav className="mq-tabs" aria-label="Game">
      {tabs.map(([id, title, path]) => (
        <button key={id} aria-current={page === id ? 'page' : undefined} onClick={() => go(id)}>
          <Glyph d={path} />
          {title}
        </button>
      ))}
    </nav>
  )
}

type Actions = {
  heroes?: () => void
  newHero?: () => void
  start: () => void
  load: () => void
  save: () => void
  reset: () => void
  exit: () => void
  update: () => void
  toolkit: () => void
  canStart: boolean
  canLoad: boolean
  canSave: boolean
  canReset: boolean
  startLabel: string
  landing: boolean
  hasUpdate: boolean
  status: ReactNode
}
export function PhoneHeader(a: Actions) {
  const { page, go, reading, setReading, partyOpen, setPartyOpen } = usePhone()!
  const showParty = useWorld((s) => !s.initiative.active && (s.party.length > 0 || s.locationNpcs.length > 0))
  const place = useWorld((s) => s.location)
  const [open, show] = useState<'menu' | 'place' | 'read' | null>(null)
  const [fullFailed, failed] = useState(false)
  const close = () => show(null)
  const jump = (p: Page) => {
    close()
    go(p)
  }
  const run = (fn: () => void) => () => {
    close()
    fn()
  }
  const local = (import.meta.env.VITE_EDITION ?? 'local') === 'local'
  const dialog = useDialogs((s) => s.openDialog)
  const title = {
    story: place?.currentLocation || 'Story',
    inventory: 'Pack',
    character: 'Character',
    spells: 'Spells & abilities',
    npcs: 'People',
    map: 'Map',
    dice: 'Dice',
    debug: 'Debug',
  }[page]
  const sub = ['map', 'npcs', 'debug'].includes(page)
  const fullscreen = async () => {
    try {
      if (document.fullscreenElement) await document.exitFullscreen()
      else await document.documentElement.requestFullscreen()
      close()
    } catch {
      failed(true)
    }
  }
  return (
    <>
      <div
        className="mq-banner"
        style={storyBackdrop(place)}
        data-start={a.landing && !place?.currentLocation && page === 'story'}
      >
        <button
          aria-label={sub ? 'Back to story' : 'Adventure menu'}
          onClick={() => (sub ? jump('story') : show('menu'))}
        >
          <Glyph d={sub ? 'M21 12H3M11 4L3 12L11 20' : 'M3 5H21M3 12H21M3 19H21'} />
        </button>
        <button className="mq-title" aria-label="Location and time" onClick={() => show('place')}>
          <small>{place?.currentArea || 'NeverEndingQuest'}</small>
          <span>{title}</span>
        </button>
        {page === 'story' && showParty && (
          <button
            className="mq-party-toggle"
            aria-label="Party"
            aria-expanded={partyOpen}
            aria-controls="mq-party-tray"
            onClick={() => setPartyOpen(!partyOpen)}
          >
            <Glyph d="M8 12a4 4 0 1 0 0-8a4 4 0 1 0 0 8M1 21a7 7 0 0 1 14 0M15 5a3.5 3.5 0 0 1 0 7M17 15q5 1 5 6" />
            Party
          </button>
        )}
        {page === 'map' && <div id="mq-map-actions" />}
        {page === 'story' && (
          <button aria-label="Reading settings" onClick={() => show('read')}>
            Aa
          </button>
        )}
      </div>
      {a.landing && page === 'story' && (
        <div className="mq-start">
          <button className="mq-gold" disabled={!a.canStart} onClick={a.start}>
            {a.startLabel}
          </button>
          <button disabled={!a.canLoad} onClick={a.load}>
            Load game
          </button>
          {local && <button onClick={() => dialog('settings')}>Settings</button>}
        </div>
      )}
      {open && (
        <DialogShell
          className="mq-menu"
          title={open === 'menu' ? 'Adventure' : open === 'read' ? 'Reading' : 'Location'}
          onClose={close}
        >
          {open === 'menu' && (
            <div className="mq-list">
              {a.status}
              <button onClick={() => jump('npcs')}>Party &amp; nearby</button>
              <button onClick={run(() => dialog('journal'))}>Journal</button>
              <button onClick={() => jump('map')}>Map</button>
              <button onClick={run(() => dialog('storage'))}>Player storage</button>
              <h4>Game</h4>
              <button disabled={!a.canStart} onClick={run(a.start)}>
                {a.startLabel}
              </button>
              <button disabled={!a.canSave} onClick={run(a.save)}>
                Save game
              </button>
              <button disabled={!a.canLoad} onClick={run(a.load)}>
                Load game
              </button>
              {local && a.newHero && <button onClick={run(a.newHero)}>New hero</button>}
              {local && a.heroes && <button onClick={run(a.heroes)}>Heroes</button>}
              {local && <button onClick={run(() => dialog('settings'))}>Settings</button>}
              <button onClick={run(a.update)}>{a.hasUpdate ? 'Update available' : 'Version & updates'}</button>
              {local && (
                <>
                  <button onClick={run(a.toolkit)}>Module toolkit</button>
                  <button onClick={() => jump('debug')}>Debug</button>
                </>
              )}
              <button onClick={fullscreen}>
                {document.fullscreenElement ? 'Leave full screen' : 'Full screen'}
              </button>
              {fullFailed && <p role="status">Full screen is unavailable in this browser.</p>}
              <button onClick={run(a.exit)}>Exit game</button>
              <button className="mq-warning" disabled={!a.canReset} onClick={run(a.reset)}>
                Reset campaign
              </button>
            </div>
          )}
          {open === 'place' && (
            <div className="mq-list">
              <h4>{place?.currentArea}</h4>
              <strong>{place?.currentLocation || 'Location unavailable'}</strong>
              <p>{[place?.day, place?.month, place?.year, place?.time].filter(Boolean).join(' ')}</p>
              <button onClick={() => jump('map')}>View map</button>
            </div>
          )}
          {open === 'read' && (
            <div className="mq-list">
              <label>
                Text size{' '}
                <select
                  value={reading.size}
                  onChange={(e) => setReading({ ...reading, size: Number(e.target.value), sizeChosen: true })}
                >
                  {[15, 16, 18, 20, 22].map((n) => (
                    <option key={n} value={n}>
                      {n} px
                    </option>
                  ))}
                </select>
              </label>
              <label>
                <input
                  type="checkbox"
                  checked={reading.spacious}
                  onChange={(e) => setReading({ ...reading, spacious: e.target.checked })}
                />{' '}
                More line spacing
              </label>
              <label>
                <input
                  type="checkbox"
                  checked={reading.original}
                  onChange={(e) => setReading({ ...reading, original: e.target.checked })}
                />{' '}
                Original narration
              </label>
              <p className="mq-sample">
                The trail winds through the pines. A lantern flickers in the distance.
              </p>
              <button onClick={() => setReading(defaults)}>Restore defaults</button>
            </div>
          )}
        </DialogShell>
      )}
    </>
  )
}
