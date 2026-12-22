import { PhoneContext, usePhoneLayout, usePhone } from '../mobile/phoneContext'
import { storyBackdrop } from '../sheet/shippedArt'
import { PhoneNav } from '../mobile/Phone'
import { MobileDice } from '../mobile/MobileDice'
import { ConnectionNotice } from './ConnectionNotice'
/**
 * AppShell (plan 4.4a) -- the full player layout:
 *
 *   +----------------------------------------------+
 *   | HeaderBar (title, location/time, buttons)    |
 *   +---------------------------------+------------+
 *   | party rail (AdventureBox +      | RightPanel |
 *   |   PartyStrip <-> Initiative)    |   Tabs     |
 *   | GameLog                         |            |
 *   | InputBar                        |            |
 *   | DiceStrip                       |            |
 *   +---------------------------------+------------+
 *
 * All dialogs are mounted here behind the dialogs store (each self-gates on
 * useDialogs.open), plus the CompressionOverlay which drives itself from
 * compression_* events. Startup preserves the legacy command-row geometry;
 * the input's disabled state is controlled by the session mode.
 */
import { useDialogs, useSession, useWorld } from '../../stores'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { EXIT_SAFE_MESSAGE, HeaderBar } from './HeaderBar'
import { CoreHydrationOwner } from './CoreHydrationOwner'
import { StartingPanel } from './StartingPanel'
import { GameLog } from '../log/GameLog'
import { useRulesRoll } from '../../stores/rulesRoll'
import { InputBar } from '../log/InputBar'
import { DiceStrip, useDiceRolls } from '../log/DiceStrip'
import { timeOfDayImage } from '../party/AdventureBox'
import { AdventureBox, InitiativeTracker, PartyStrip } from '../party'
import type { SheetTab } from '../sheet/sheetRequests'
import { RightPanelTabs } from '../sheet/RightPanelTabs'
import { SaveDialog } from '../dialogs/SaveDialog'
import { SceneImagesNotice } from '../dialogs/SceneImagesNotice'
import { LoadDialog } from '../dialogs/LoadDialog'
import { ResetDialog } from '../dialogs/ResetDialog'
import { JournalModal } from '../dialogs/JournalModal'
import { StorageModal } from '../dialogs/StorageModal'
import { UpdateDialog } from '../dialogs/UpdateDialog'
import { CompressionOverlay } from '../dialogs/CompressionOverlay'
import { ModuleProgressOverlay } from '../dialogs/ModuleProgressOverlay'
import { PlayAllowanceBars } from './PlayAllowanceBars'
import { EmberPresentation, useEmberDesktop } from './EmberPresentation'
import { EmberIcon } from './EmberIcon'
import { useEmberViewport } from './useEmberViewport'
import { invalidateMediaCaches } from '../party/media'
import { resetNarrationAudio } from '../log/TtsButton'
import { startAfterRestoreReload } from '../../services/restoreStart'
import '../../theme/ember-desktop.css'
import '../../theme/tavern-desktop-review.css'
import '../../theme/tavern-play.css'

function FirstRunBanner() {
  const mobile = usePhone()?.active
  const sessionMode = useSession((s) => s.mode)
  const [dismissed, setDismissed] = useState(true)
  useEffect(() => setDismissed(Boolean(localStorage.getItem('neq_bannerDismissed'))), [])
  // #1808: once a game has run on this page, a stop is not a first run, so the banner stays away.
  useEffect(() => { if (sessionMode !== 'disconnected') setDismissed(true) }, [sessionMode])
  // Legacy only exposes this first-run guidance before a game starts. A
  // resumed game must not gain a React-only row that shifts the entire log.
  // #2067: the banner points at Settings and API keys, which a hosted page does not offer.
  const isLocalEdition = (import.meta.env.VITE_EDITION ?? 'local') === 'local'
  if (!isLocalEdition || dismissed || sessionMode !== 'disconnected') return null
  if (mobile) return <div className="ember-welcome-banner mq-welcome">
    <strong>Before your first adventure</strong>
    <p>Choose your AI provider in Settings. For a local server, enter its URL and tap Test Connection.</p>
    <button onClick={() => { localStorage.setItem('neq_bannerDismissed', 'true'); setDismissed(true) }}>Dismiss</button>
  </div>
  return <div className="ember-welcome-banner m-2 flex items-center gap-3 rounded-md border border-[#4a6da7] bg-[#2b3a55] px-3.5 py-2.5 text-[13px] leading-snug text-[#dde6f5]"><span className="flex-1">Welcome to NeverEndingQuest! Before you start, open <strong>Settings</strong> (gear icon, top right) to choose your AI provider. Want local/zero-cost or a custom server? Pick <strong>Local / Custom Server</strong>, paste your endpoint URL, then click <strong>Test Connection</strong>. You can also set your OpenAI API key there -- no file editing needed.</span><button type="button" onClick={() => { localStorage.setItem('neq_bannerDismissed', 'true'); setDismissed(true) }} className="rounded bg-[#4a6da7] px-3 py-1 text-xs text-white">Dismiss</button></div>
}


function ExitOverlay() {
  const result = useDialogs((s) => s.actionResult)
  if (result?.kind !== 'exit') return null
  return <div className="ember-exit-overlay fixed left-1/2 top-1/2 z-[10000] -translate-x-1/2 -translate-y-1/2 rounded-[10px] border-2 border-[#8b0000] bg-[#2c2c2c] p-[30px] text-center shadow-[0_0_20px_rgba(0,0,0,.5)]"><h2 className="mb-5 text-2xl font-bold text-accent" style={{ lineHeight: 'normal' }}>Thank you for playing!</h2><p className="mb-5" style={{ lineHeight: 'normal' }}>{EXIT_SAFE_MESSAGE}</p><p className="text-sm text-[#888]" style={{ lineHeight: 'normal' }}>Due to browser security, we cannot close this tab automatically.</p></div>
}

/** Center column: transcript, dice and command; compact mode retains its party rail. */
function CenterColumn({ focused, onToggleFocus, tray, setTray }: { tray: boolean; setTray: (open: boolean) => void; focused: boolean; onToggleFocus: () => void }) {
  const ember = useEmberDesktop()
  const phone = usePhone()
  const mobile = phone?.active
  const inCombat = useWorld(state => state.initiative.active)
  const location = useWorld(state => state.location)
  const starting = useSession(s => s.mode === 'starting' && s.startupStatus !== 'failed')
  const locationError = useWorld(s => s.locationError)
  const preparing = starting && !locationError && !location?.currentLocationId
  const dice = useDiceRolls()
  const { setD20Rolls, setDamageRolls } = dice
  const insertRoll = useRulesRoll(s => s.insertTray)
  const instance = useSession(state => state.serverInstanceId)
  const previous = useRef(instance)
  useEffect(() => {
    if (instance && previous.current && previous.current !== instance) {
      setD20Rolls([]); setDamageRolls([])
    }
    if (instance) previous.current = instance
  }, [instance, setD20Rolls, setDamageRolls])
  const awaitingInitiative = useWorld((state) => state.revisions.initiative < 0)
  return (
    <div className="neq-main-panel flex min-h-0 flex-col">
      {!ember && <><div className="neq-game-panel-header flex shrink-0 items-center">
        {!mobile && awaitingInitiative && <span className="neq-panel-header-label">Game Output</span>}
        {!mobile && <AdventureBox />}
        <div className="neq-party-scroller min-w-0 flex-1" id={mobile ? 'mq-party-tray' : undefined}
          hidden={mobile && !inCombat && !phone.partyOpen}>
          {/* Self-gating pair: PartyStrip out of combat, InitiativeTracker in. */}
          <PartyStrip />
          <InitiativeTracker />
        </div>
        {!mobile && <DiceStrip state={dice} onInsertRoll={insertRoll} />}
      </div>
      <div className="neq-header-divider" /></>}
      {!ember && !mobile && <div id="neq-dice-results-host" />}
      {mobile && <MobileDice state={dice} insert={(text, faces) => { insertRoll(text, faces); phone.go('story') }} />}
      <FirstRunBanner />
      <ConnectionNotice />
      {ember && <div className="tavern-story-heading" style={storyBackdrop(location)}>
        <div>
          <span className="tavern-eyebrow">{tray ? location?.currentLocation : location?.currentArea || 'Your adventure'}</span>
          <h2>{tray ? 'Dice tray' : preparing ? 'Getting your adventure ready…' : location?.currentLocation || 'The next chapter awaits'}</h2>
          {!tray && location?.time && <small>
            <span aria-hidden="true">{timeOfDayImage(location.time).includes('nightfall') ? '☾' : '☀'}　</span>
            {location.day} {location.month} {location.year}　·　{location.time}
          </small>}
        </div>
        {tray ? <button type="button" onClick={() => setTray(false)}>← Story</button> : <button type="button" aria-pressed={focused} onClick={onToggleFocus}>{focused ? 'Show character & party' : 'Focus story'}<span aria-hidden="true">{focused ? ' ↙' : ' ↗'}</span></button>}
      </div>}
      {ember && <MobileDice desktop={{ open: tray, close: () => setTray(false) }} state={dice} insert={(text, faces) => { insertRoll(text, faces); setTray(false) }} />}
      <div className="mq-log-host min-h-0 flex-1" hidden={tray}>
        <GameLog />
      </div>
      <ModuleProgressOverlay />
      {ember && <div className="ember-dice-dock" hidden={tray}><DiceStrip openTray={() => setTray(true)} state={dice} onInsertRoll={insertRoll} /><div id="neq-dice-results-host" /></div>}
      {/* Keep the draft and pending check mounted while browsing. */}
      <InputBar />
    </div>
  )
}

/** App shell: CSS grid of header / center column / right panel rail. */
export function AppShell() {
  const [tab, setTab] = useState<SheetTab>('character')
  const [tray, setTray] = useState(false)
  const [focused, setFocused] = useState(false)
  useEffect(() => startAfterRestoreReload(), []) // #2067: after a Load's reload
  const phone = usePhoneLayout()
  const emberViewport = useEmberViewport()
  const ember = emberViewport && !phone.active
  useEffect(() => { if (!ember) { setFocused(false); setTray(false) } }, [ember])
  const connected = useSession(state => state.connected)
  const instance = useSession(state => state.serverInstanceId)
  const previousInstance = useRef(instance)
  useEffect(() => {
    if (!connected) resetNarrationAudio()
    if (instance && previousInstance.current && instance !== previousInstance.current) {
      setTray(false); setTab('character'); setFocused(false)
      resetNarrationAudio(); invalidateMediaCaches()
    }
    if (instance) previousInstance.current = instance
  }, [connected, instance])
  useLayoutEffect(() => {
    document.body.dataset.emberDesktop = String(ember)
    return () => { delete document.body.dataset.emberDesktop }
  }, [ember])
  useEffect(() => {
    const readRevision = () => { try { return localStorage.getItem('neq_media_revision') } catch { return null } }
    let revision = readRevision()
    const refresh = (next: string | null) => {
      if (next === revision) return
      revision = next
      invalidateMediaCaches()
    }
    const changed = (event: StorageEvent) => {
      if (event.key === 'neq_media_revision') refresh(event.newValue)
    }
    // Catch a missed cross-tab signal without discarding unchanged media viewers.
    const returned = () => { if (!document.hidden) refresh(readRevision()) }
    window.addEventListener('storage', changed)
    document.addEventListener('visibilitychange', returned)
    return () => {
      window.removeEventListener('storage', changed)
      document.removeEventListener('visibilitychange', returned)
    }
  }, [])
  const browsing = ember && (tab === 'inventory' || tab === 'spells' || tab === 'map')
  const navigate = (next: SheetTab) => { setTray(false); setTab(next) }
  const location = useWorld(s => s.location)
  const combat = useWorld((state) => state.initiative.active)
  return (
    <PhoneContext.Provider value={phone}>
    <EmberPresentation value={ember}>
      <CoreHydrationOwner />
      <StartingPanel />
      <div
        className={`neq-app-grid${ember ? ' ember-desktop' : ''}${focused ? ' tavern-story-focused' : ''}`}
        data-page={phone.active ? phone.page : undefined}
        data-desktop-design="tavern-review"
        data-browse={browsing ? tab : undefined}
        data-tray={ember && tray ? true : undefined}
      >
        <header style={{ gridArea: 'header' }}>
          <HeaderBar />
          <PlayAllowanceBars />
        </header>
        <main inert={browsing} className="neq-main-area min-h-0" style={{ gridArea: 'main' }}>
          <CenterColumn tray={ember && tray} setTray={setTray} focused={focused} onToggleFocus={() => setFocused(value => !value)} />
        </main>
        <aside className="neq-rail-area min-h-0" style={{ gridArea: browsing ? '2 / 1 / 3 / -1' : 'rail' }}>
          <RightPanelTabs navigation={{ tab, navigate }} />
        </aside>
        {phone.active && <PhoneNav />}
        {ember && <aside inert={browsing} className="ember-people" style={{ gridArea: 'people' }} aria-label="Party and initiative">
          <h2><EmberIcon name="people" />{combat ? 'Initiative order' : 'Party & nearby'}{!combat && <AdventureBox />}</h2>
          {combat && <AdventureBox />}
          <PartyStrip />
          <InitiativeTracker />
          <button className="tavern-map-link" style={storyBackdrop(location)} onClick={() => navigate('map')}>{location?.currentArea && <span>{location.currentArea}</span>}View map ↗</button>
        </aside>}
      </div>

      {/* Dialogs: each self-gates on the dialogs store (MODAL overlay). */}
      <SaveDialog />
      <LoadDialog />
      <ResetDialog />
      <JournalModal />
      <StorageModal />
      <UpdateDialog />
      <SceneImagesNotice />
      {/* Compression banner drives itself from compression_* events. */}
      <CompressionOverlay />
      <ExitOverlay />
    </EmberPresentation>
    </PhoneContext.Provider>
  )
}
