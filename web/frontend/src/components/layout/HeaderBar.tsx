import { useRulesRoll } from '../../stores/rulesRoll'
import { HeroDialog, useHeroes } from '../dialogs/HeroDialog'
import { heroes } from '../../services/heroes'
import { usePhone } from '../mobile/phoneContext'
import { PhoneHeader } from '../mobile/Phone'
import { useEffect, useRef, useState } from 'react'
import { emitC } from '../../services/socket'
import { ConfirmDialog } from '../dialogs/ConfirmDialog'
import { useEmberViewport } from './useEmberViewport'
import { useSession, useWorld, useDialogs } from '../../stores'
import { SettingsMenu } from '../settings/SettingsMenu'
import { useUiMode } from '../../modes/useUiMode'
import { SpendLine } from './SpendLine'
import { needsOpenaiKey } from '../settings/keySetupText'
import { useAllowance } from '../../stores/allowance'
import { allowanceLocked } from './allowanceText'

const injectedVersion = document
  .querySelector<HTMLMetaElement>('meta[name="neq-version"]')
  ?.content.replace('__NEQ_VERSION__', '') || undefined

function ShimmerTitle({ version, updateAvailable, onUpdate }: { version?: string | undefined; updateAvailable: boolean; onUpdate: () => void }) {
  return (
    <h1 className="neq-shimmer-title whitespace-nowrap">
      Never<span>Ending</span>Quest{' '}{version && <small className="neq-version">{`v${version}`}</small>}
      {updateAvailable && <button type="button" onClick={onUpdate} className="neq-update-button-parity">[UPDATE] Update Available</button>}
    </h1>
  )
}

function ConnectionDot() {
  const connected = useSession((s) => s.connected)
  const label = connected ? 'Connected' : 'Disconnected'
  return <div className="neq-connection flex items-center"><span>{label}</span><span title={connected ? 'Connected' : 'Disconnected'} aria-label={connected ? 'Connected' : 'Disconnected'} className="inline-block h-[10px] w-[10px] rounded-full" style={{ backgroundColor: connected ? 'var(--accent)' : '#555' }} /></div>
}

const buttonClass =
  'font-chrome text-sm text-primary bg-[#555] border-0 rounded px-3 py-1.5 ' +
  'cursor-pointer hover:border-soft disabled:cursor-not-allowed'

export const EXIT_SAFE_MESSAGE = 'You can now safely close this browser tab.'

export function HeaderBar() {
  const phone = usePhone()
  const ember = useEmberViewport()
  const moduleTitle = useWorld(s => s.plot?.moduleTitle)
  const [confirmExit, setConfirmExit] = useState(false)
  const exitSubmitted = useRef(false)
  const { mode } = useUiMode()
  const games = useHeroes()
  const connected = useSession((s) => s.connected) && !games.blocked
  // Before connection and with an older server, keep the original caption.
  const restartButtonLabel = useSession((s) => s.restartButtonLabel) ?? 'Reset'
  const sessionMode = useSession((s) => s.mode)
  const recoveryRequired = useSession((s) => s.restoreRecoveryRequired)
  const restorePending = useSession((s) => s.restorePending)
  const startupStatus = useSession((s) => s.startupStatus)
  // #2072 (auditor 2c): Start is locked while free play is used or paused.
  const startLockedByAllowance = allowanceLocked(useAllowance((s) => s.value))
  const version = useSession((s) => s.version)
  const location = useWorld((s) => s.location)
  const locationError = useWorld((s) => s.locationError)
  const resetPending = useDialogs((s) => s.actionResult?.kind === 'reset')
  const companionVoicesEnabled = useDialogs((s) => s.settings.companionVoicesEnabled)
  const isLocalEdition = (import.meta.env.VITE_EDITION ?? 'local') === 'local'

  // #1399 G2: New game and Load need the provider and key status before
  // Settings is ever opened; they can change while disconnected.
  useEffect(() => {
    if (!connected || !isLocalEdition) return
    emitC('get_model_provider', undefined)
    emitC('get_openai_key', undefined)
    emitC('get_companion_voices', undefined)
  }, [connected, isLocalEdition])
  // #1399 G2: with no OpenAI key, New game and Load open Settings on the
  // guided key panel instead of starting; the panel resumes the action.
  const keyGate = (action: 'start' | 'load') => {
    const dialogs = useDialogs.getState()
    if (!isLocalEdition || !needsOpenaiKey(dialogs.settings)) return false
    dialogs.setKeyGate(action)
    dialogs.setOpenaiKeyCheck(null)
    dialogs.openDialog('settings')
    return true
  }
  const handleStart = () => {
    if (!connected || recoveryRequired || restorePending || startLockedByAllowance) return
    if (keyGate('start')) return
    useSession.getState().startRequested()
    emitC('start_game', undefined)
  }
  const handleSave = () => useDialogs.getState().openDialog('save')
  const handleLoad = () => {
    if (keyGate('load')) return
    useDialogs.getState().openDialog('load')
  }
  const handleReset = () => useDialogs.getState().openDialog('reset')
  const handleVersion = () => useDialogs.getState().openDialog('update')
  const handleToolkit = () => {
    window.open('/toolkit', 'ModuleToolkit', 'width=1400,height=900')
  }
  const handleExit = () => {
    if (exitSubmitted.current) return
    exitSubmitted.current = true
    setConfirmExit(false)
    // Socket.IO queues emits made while offline. Do not enqueue a stale exit
    // that could be delivered after an automatic reconnect; the legacy client
    // only notifies the server when it is connected.
    if (useSession.getState().connected) emitC('user_exit', undefined)
    window.close()
    useDialogs.getState().setActionResult({ kind: 'exit', message: EXIT_SAFE_MESSAGE })
  }
  const gameReady = sessionMode === 'play' && !recoveryRequired && !restorePending
  const lifecycleAvailable = !recoveryRequired && !restorePending
    && (gameReady || startupStatus === 'in_progress' || startupStatus === 'failed')
  const recoveryControlsAvailable = lifecycleAvailable || recoveryRequired || restorePending
  const isStarting = mode === 'starting' || sessionMode === 'starting'
  // #1705: on the start screen (no game running or starting) Load is open too,
  // so a returning player loads a save before any model call; the resume call
  // comes after the load, when they press Start.
  const loadAvailable = recoveryControlsAvailable || (!isStarting && sessionMode !== 'play')
  // Legacy changes the initial connected/pre-start label to "New Game" until
  // the first successful start records neq_hasPlayed. Subsequent fresh starts
  // retain the normal "Start Game" wording.
  const resume = useSession(s => s.resumeGame)
  const missingTranscript = useSession(s => s.missingTranscript)
  const canStart = connected && !isStarting && !gameReady && !recoveryRequired && !restorePending && !startLockedByAllowance
  const startLabel = resume ? 'Continue' : connected && !localStorage.getItem('neq_hasPlayed') ? 'New Game' : 'Start Game'
  const preparing = isStarting && startupStatus !== 'failed' && !locationError && !location?.currentLocationId
  const locationName = location
    ? `${location.currentLocation} (${location.currentArea})`
    : ''
  const locationDetails = location
    ? (location.time ? `${location.day} ${location.month} ${location.year} - ${location.time}` : 'Time Unknown')
    : ''

  const snapshot = useSession(s => s.serverInstanceId)
  const processing = useSession(s => s.isProcessing)
  const atPrompt = useSession(s => s.inputAttached && s.inputHistoryReady && s.inputPermission?.state === 'play')
  const fighting = useWorld(s => s.initiative.active)
  const keysReady = useDialogs(s => s.settings.provider !== null && s.settings.openaiHasKey !== null)
  const idle = connected && !!snapshot && sessionMode === 'disconnected' && !isStarting && !restorePending && !recoveryRequired
  const waitingRoll = useRulesRoll(s => !!s.prompt && !s.prompt.submitted)
  const settled = !waitingRoll && !resetPending && !processing && !fighting && (idle || (gameReady && atPrompt))
  const enabled = isLocalEdition && games.ready && !games.blocked && connected && !!snapshot
  const picker = enabled ? () => heroes.show('list') : undefined
  const createHero = enabled && idle && settled && games.canCreate
    ? () => heroes.show('confirm') : undefined
  const heroDialog = isLocalEdition && <HeroDialog start={handleStart} idle={idle} settled={settled} />
  useEffect(() => {
    if (gameReady && games.ready) heroes.onPlay()
  }, [gameReady, games.ready])
  useEffect(() => {
    if (enabled && keysReady && idle && heroes.takeStart()) handleStart()
  }, [enabled, keysReady, idle])
  if (phone?.active) return <>
    {heroDialog}
    <PhoneHeader heroes={picker} newHero={createHero} start={handleStart} save={handleSave} load={handleLoad} reset={handleReset} update={handleVersion} toolkit={handleToolkit}
      exit={() => { exitSubmitted.current = false; setConfirmExit(true) }}
      landing={!games.blocked && !gameReady && !isStarting && (!games.ready || !!snapshot)} hasUpdate={version?.update_available === true}
      startLabel={gameReady ? 'Game running' : isStarting ? 'Starting…' : startLabel}
      canStart={canStart}
      canSave={!resetPending && connected && lifecycleAvailable}
      canLoad={!resetPending && connected && loadAvailable}
      canReset={!resetPending && connected && recoveryControlsAvailable}
      status={<><ConnectionDot />{isLocalEdition && <SpendLine />}
        {isLocalEdition && companionVoicesEnabled !== null && <label>Companion voices
          <select disabled={!connected} value={companionVoicesEnabled ? 'on' : 'off'} onChange={e => emitC('set_companion_voices', { enabled: e.target.value === 'on' })}><option value="on">On</option><option value="off">Off</option></select>
        </label>}</>} />
    {isLocalEdition && <SettingsMenu />}
    {confirmExit && <ConfirmDialog title="Exit Game" message="Are you sure you want to exit the game?" confirmLabel="Exit Game" onCancel={() => setConfirmExit(false)} onConfirm={handleExit} />}
  </>

  return (
    <div style={resume && missingTranscript && canStart ? { flexWrap: 'wrap' } : undefined} className="neq-header flex items-center justify-between border-b-2 border-card bg-panel px-5 py-[10px]">
      <div className="neq-header-brand flex items-baseline gap-2">
        <ShimmerTitle version={version?.local_version ?? injectedVersion} updateAvailable={version?.update_available === true} onUpdate={handleVersion} />
      </div>

      <div className="neq-header-location min-w-0 flex-1 text-center">
        {preparing ? (ember ? null : <div className="neq-location-name">Getting your adventure ready…</div>) : location?.currentLocation ? (
          <><div className="neq-location-name truncate font-log text-sm font-bold text-accent">{ember && moduleTitle ? moduleTitle : locationName}</div><div className="neq-location-details truncate font-log text-xs text-secondary" title={location.currentLocationId ? `${location.currentAreaId}:${location.currentLocationId}` : undefined}>{locationDetails}</div></>
        ) : location || locationError ? (
          ember ? null : <div className="neq-location-name truncate font-log text-sm font-bold">Location Unknown</div>
        ) : (
          <div className="neq-location-name truncate font-log text-sm font-bold">Loading location...</div>
        )}
        {/* #2042 (D-SPEND-LINE-2): no session cost line on a hosted page build. */}
        {isLocalEdition && <SpendLine />}
      </div>

      <div className="neq-header-actions flex items-center gap-2">
        <ConnectionDot />
        {heroDialog}
        {createHero && <button type="button" className={buttonClass} onClick={createHero}>{heroes.words.create}</button>}
        {picker && <button type="button" className={buttonClass} onClick={picker}>{heroes.words.list}</button>}
        <button type="button" className={buttonClass} onClick={handleStart}
          disabled={!canStart}
          style={{ backgroundColor: isStarting ? '#1976d2' : '#2196f3', borderRadius: '3px', color: 'white', fontWeight: 700 }}>
          {gameReady ? 'Game Running' : isStarting ? 'Starting...' : startLabel}
        </button>
        <button type="button" className={buttonClass} onClick={handleSave} disabled={resetPending || !connected || !lifecycleAvailable}
          style={{ backgroundColor: lifecycleAvailable ? '#ff9800' : '#555', color: 'white' }}>
          Save
        </button>
        <button type="button" className={buttonClass} onClick={handleLoad} disabled={resetPending || !connected || !loadAvailable}
          style={{ backgroundColor: loadAvailable ? '#9c27b0' : '#555', color: 'white' }}>
          Load
        </button>
        <button type="button" className={buttonClass} onClick={handleReset} disabled={resetPending || !connected || !recoveryControlsAvailable}
          style={{ backgroundColor: recoveryControlsAvailable ? '#f44336' : '#555', color: 'white' }}>
          {restartButtonLabel}
        </button>
        {isLocalEdition && companionVoicesEnabled !== null && (
          <div className="w-64 min-w-0 max-w-full font-chrome text-xs text-secondary max-[761px]:col-span-2">
            <label className="flex flex-wrap items-center gap-2">
              Separate companion replies
              <select
                aria-describedby="companion-voices-note"
                className="rounded border border-card bg-panel px-1 py-1 text-primary"
                disabled={!connected}
                value={companionVoicesEnabled ? 'on' : 'off'}
                onChange={(event) => emitC('set_companion_voices', { enabled: event.currentTarget.value === 'on' })}
              >
                <option value="on">On</option>
                <option value="off">Off</option>
              </select>
            </label>
            <p id="companion-voices-note" className="mt-0.5 whitespace-normal leading-tight">
              Companions prepare their own replies. Turning this off uses fewer AI requests.
            </p>
          </div>
        )}
        {isLocalEdition && <SettingsMenu />}
        {isLocalEdition && <button type="button" className={`${buttonClass} neq-toolkit-button`} onClick={handleToolkit} title="Open Module Toolkit">
          <svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M22,2V8H20V4H17V2H22M2,8V2H7V4H4V8H2M20,13.09A2.5,2.5 0 0,0 22.5,15.59C22.5,16.9 21.4,18 20,18H4C2.6,18 1.5,16.9 1.5,15.59C1.5,14.09 2.59,12.83 4,12.5V10H20V13.09M20,16H4A1,1 0 0,1 3,15A1,1 0 0,1 4,14H20A1,1 0 0,1 21,15A1,1 0 0,1 20,16Z" /></svg>
          <span>Toolkit</span>
        </button>}
        <button type="button" className={`${buttonClass} neq-exit-button`} onClick={() => {
          exitSubmitted.current = false
          if (ember) setConfirmExit(true)
          else if (window.confirm('Are you sure you want to exit the game?')) handleExit()
        }} style={{ color: 'white', fontWeight: 700 }}>
          × Exit
        </button>
      </div>
      {confirmExit && <ConfirmDialog title="Exit Game" message="Are you sure you want to exit the game?" confirmLabel="Exit Game" onCancel={() => setConfirmExit(false)} onConfirm={handleExit} />}
      {resume && missingTranscript && canStart && <div role="status" className="w-full">Earlier messages aren’t available. Choose Continue to pick up where you left off.</div>}
    </div>
  )
}
