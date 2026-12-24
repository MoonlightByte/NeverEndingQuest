import { heroes } from './heroes'
import { DISCONNECTED, isTransientNotice, useConnectionNotice } from '../stores/connectionNotices'
import { useRulesRoll, type TrayOrigin } from '../stores/rulesRoll'
import { useInputSuggestion } from '../stores/inputSuggestion'
import { useUnsentLine } from '../stores/unsentLine'
import { useAllowance } from '../stores/allowance'
import { useSceneImages } from '../stores/sceneImages'
/**
 * services/socket.ts -- the ONLY module in src/ allowed to import socket.io-client.
 * It owns the connection to the Flask-SocketIO server (:8357, default /socket.io
 * path, proxied by Vite in dev) and dispatches every player-scope server event
 * into the Zustand stores. Components never touch the socket: they call emitC()
 * for user intents and subscribe to stores for state. No logic here beyond
 * store writes (plan Task 4.2).
 */
import { io, Socket } from 'socket.io-client'
import type { ClientEvents, CompressionStamp, ServerEvents } from '../contract/events'
import { CLIENT_EVENT_ARITY } from '../contract/events'
import { useSession, useLog, useWorld, usePlayer, useDialogs, useSettings } from '../stores'
import { shouldAcceptSnapshot } from '../stores/session'
import {
  HydrationCoordinator,
  isHydrationEvent,
  type HydrationEvent,
  type HydrationPayload,
} from './hydration'
import { cancelPendingRestart, reloadIfRestartPending } from './restart'

// Use Socket.IO's default polling-first negotiation. The local Flask/Werkzeug
// server does not guarantee direct WebSocket support on every supported setup;
// forcing websocket-only leaves the UI permanently disconnected there.
export const socket: Socket = io({ auth: { hero_bindings: true } })

let requestSequence = 0
// #1396: image answers go to every connection, so their request ids must not
// repeat across tabs. getRandomValues also works outside a secure context.
const tabToken = crypto.getRandomValues(new Uint32Array(1))[0].toString(16).padStart(8, '0')
const baseDocumentTitle = document.title
let readyTitleMarked = false

function clearReadyTitle(): void {
  if (!readyTitleMarked) return
  document.title = baseDocumentTitle
  readyTitleMarked = false
}

function applyProcessingTransition(apply: () => void): void {
  const wasProcessing = useSession.getState().isProcessing
  apply()
  if (wasProcessing && !useSession.getState().isProcessing && document.hidden) {
    document.title = `Adventure ready — ${baseDocumentTitle}`
    readyTitleMarked = true
  }
}

document.addEventListener('visibilitychange', () => {
  if (!document.hidden) clearReadyTitle()
})
window.addEventListener('focus', clearReadyTitle)

const hydration = new HydrationCoordinator((event, payload, arity) => {
  // socket.io-client queues emits made while disconnected and replays every
  // one on reconnect. Periodic hydration must never enter that send buffer;
  // the connect handler performs one authoritative refresh instead.
  if (!socket.connected) return
  if (arity === 0) socket.emit(event)
  else socket.emit(event, payload ?? {})
})

// #2503: a poll can carry the receipt and ACK together long after 10 s.
// A disconnect loses the ACK, so reconcile with post-enqueue receipts.
// These timers only hand text back to the composer. Never resend a line.
export const LINE_ACK_MS = 60_000
const pendingLines = new Map<string, {
  input: string
  origin?: TrayOrigin
  instance: string | null
  epoch: number
  buffered?: boolean
  disconnected?: ReturnType<typeof setTimeout>
}>()

heroes.draftReader(() => [...Array.from(pendingLines.values(), line => line.input),
  ...useUnsentLine.getState().lines.map(line => line.input)].filter(Boolean).join('\n'))

function currentAttempt(id: string): boolean {
  const line = pendingLines.get(id)
  return connectionLive && line?.epoch === hydration.currentEpoch() && line.instance === hydration.activeServerInstance()
}

function settleLine(submission: string, handBack?: 'lost' | 'stale' | 'allowance'): void {
  const pending = pendingLines.get(submission)
  if (!pending) return
  pendingLines.delete(submission)
  useUnsentLine.getState().release(submission)
  clearTimeout(pending.disconnected)
  if (handBack === 'allowance') useAllowance.setState({ refused: { input: pending.input, origin: pending.origin } })
  else if (handBack) useUnsentLine.getState().report(pending.input, handBack === 'stale', pending.origin)
}

function sendPlayerLine(payload: ClientEvents['user_input'], origin?: TrayOrigin): void {
  // Nothing enters socket.io's send buffer while disconnected: it would be
  // replayed after the player was told the line was not sent.
  if (!socket.connected) {
    useUnsentLine.getState().report(payload.input, false, origin)
    return
  }
  const prompt = useSession.getState().inputPermission?.setup_prompt
  const submission = `${tabToken}-${++requestSequence}`
  useUnsentLine.getState().hold(submission, payload.input)
  if (!hydration.supportsRollGenerationsAndReceipts()) {
    // Release servers acknowledge with an empty ACK and have no queue receipts.
    const line = prompt ? { ...payload, setup_prompt: prompt, submission } : payload
    socket.timeout(10_000).emit('user_input', line, (err: Error | null, result?: string) => {
      useUnsentLine.getState().release(submission)
      if (err || result === 'return_draft') useUnsentLine.getState().report(payload.input, result === 'return_draft', origin)
    })
    return
  }
  const line = { ...payload, ...(prompt ? { setup_prompt: prompt } : {}), submission }
  pendingLines.set(submission, {
    input: payload.input, origin, instance: hydration.activeServerInstance(), epoch: hydration.currentEpoch(),
  })
  socket.timeout(LINE_ACK_MS).emit('user_input', line, (err: Error | null, result?: string) => {
    const pending = pendingLines.get(submission)
    if (!pending || (err && pending.disconnected !== undefined)) return
    if (err && !socket.connected) {
      pending.disconnected = setTimeout(() => settleLine(submission, 'lost'), LINE_ACK_MS)
      return
    }
    if (result === 'allowance_refused') return settleLine(submission, 'allowance')
    // A heartbeat expiry can buffer the emit until a different server
    // answers. Only a release server acknowledges success with no value.
    const refused = result !== 'queued' && !(result == null && currentAttempt(submission)
      && !hydration.supportsRollGenerationsAndReceipts())
    settleLine(submission, err ? 'lost' : refused ? 'stale' : undefined)
  })
}

function requestKey(event: string): string | null {
  if (event === 'generate_image') return event
  return null
}

function withRequestIdentity(event: string, payload: unknown): { payload: unknown; requestId?: string } {
  const key = requestKey(event)
  if (!key) return { payload }
  const requestId = `e${hydration.currentEpoch()}-${++requestSequence}-${tabToken}`
  return { payload: { ...(payload && typeof payload === 'object' ? payload : {}), request_id: requestId }, requestId }
}

/** Typed emit: event names and payloads come from the frozen contract. */
export function emitC<K extends keyof ClientEvents>(ev: K, payload: ClientEvents[K], origin?: TrayOrigin): string | undefined {
  if (isHydrationEvent(String(ev))) {
    if (!socket.connected) return
    return hydration.request(ev as HydrationEvent, payload as HydrationPayload)
  }
  // This pair never changes in this document, even across transport epochs.
  const pair = heroes.binding()
  const read = ev.startsWith('request_') || ev.startsWith('get_')
  if (!read && (heroes.snapshot().blocked || (pair && !socket.connected))) {
    if (ev === 'user_input') useUnsentLine.getState().report((payload as ClientEvents['user_input']).input, false, origin)
    return
  }
  if (!socket.connected && (ev === 'set_build_art' || ev === 'submit_check_roll' || ev === 'set_companion_voices')) return
  if (ev === 'user_input') {
    sendPlayerLine({ ...(payload as ClientEvents['user_input']), ...pair }, origin)
    return
  }
  // Another Send can land before the card receipt. Hold only tray data.
  if (ev === 'submit_check_roll') {
    const { combat, prompt } = useRulesRoll.getState()
    if ((combat ?? prompt)?.id === (payload as ClientEvents['submit_check_roll']).id) {
      useRulesRoll.setState({ trayHeld: true })
    }
  }
  if (ev === 'submit_check_roll' && hydration.supportsRollGenerationsAndReceipts()) {
    const roll = payload as ClientEvents['submit_check_roll']
    const submission = `${tabToken}-${++requestSequence}`
    pendingRoll = { id: roll.id, submission }
    if (pair) heroes.write(ev, { ...roll, submission }, reply => {
      if (reply?.status === 'stale') {
        clearRoll()
        heroes.stale(reply)
        refreshAuthoritativeState()
      }
    })
    else socket.emit(ev, { ...roll, submission })
    return
  }
  const identified = withRequestIdentity(String(ev), payload)
  if (pair && !read) heroes.write(ev, identified.payload)
  else if (CLIENT_EVENT_ARITY[ev] === 0) {
    socket.emit(ev)
  } else {
    socket.emit(ev, identified.payload)
  }
  return identified.requestId
}

/** Typed on-registration against the frozen contract. */
function on<K extends keyof ServerEvents>(
  ev: K,
  handler: (payload: ServerEvents[K]) => void,
): void {
  socket.on(ev as string, handler as (...args: unknown[]) => void)
}

function refreshAuthoritativeState(): void {
  // #1782: `connect` refreshes in the same tick as the events Socket.IO delivers before it, so a refresh before it is only sent twice.
  if (!connectionLive) return
  emitC('request_location_data', undefined)
  emitC('request_party_data', undefined)
  emitC('request_initiative_data', undefined)
  emitC('request_ui_snapshot', undefined)
  for (const dataType of ['stats', 'inventory', 'spells', 'npcs'] as const) {
    emitC('request_player_data', { dataType })
  }
  emitC('request_plot_data', undefined)
  emitC('request_storage_data', undefined)
  // Payload-only refresh: MapTab (Task 7) additionally polls while active, but
  // keeping this here means the map is never more than one connection-refresh
  // stale even before the tab has mounted, and a redundant response is cheap
  // (store write, no render for an unmounted tab).
  emitC('request_map_data', undefined)
}

// ---------- transport-level ----------
// Socket.IO drains inbound events before firing connect. Begin the epoch
// on the first advertisement so a valid pre-connect roll survives connect.
let connectionLive = false
let advertisedBeforeConnect = false

function clearRoll(): void {
  rollRevision = -1
  pendingRoll = null
  useRulesRoll.getState().setPrompt(null)
}

function beginEpoch(): void {
  const epoch = hydration.beginConnection()
  useSession.getState().beginConnection()
  useWorld.getState().beginConnection(epoch)
  usePlayer.getState().beginConnection(epoch)
  clearRoll()
}

// Keep the composer and dialogs disconnected until the managed page has
// established its game. Hydration still runs on the underlying transport.
heroes.subscribe(() => {
  if (connectionLive && socket.connected && !heroes.snapshot().blocked && !useSession.getState().connected) {
    useSession.getState().setConnected(true)
  }
})

socket.on('connect', () => {
  useConnectionNotice.getState().clear()
  void reloadIfRestartPending()
  if (!advertisedBeforeConnect) beginEpoch()
  advertisedBeforeConnect = false
  connectionLive = true
  if (!heroes.snapshot().blocked) useSession.getState().setConnected(true)
  // These values can change while a tab is asleep or disconnected. Components
  // remain mounted across reconnects, so their mount effects will not run again.
  // Refresh the volatile server-owned state on every successful connection.
  refreshAuthoritativeState()
})
// Socket.IO retains events received before a failed namespace handshake.
// They belong to the abandoned attempt, even if the next server has the same id.
function discardInbound(): void {
  if (socket.receiveBuffer) socket.receiveBuffer.length = 0
  advertisedBeforeConnect = false
}
socket.on('connect_error', discardInbound)
socket.on('disconnect', () => {
  discardInbound()
  connectionLive = false
  // A heartbeat may expire inside emit. Only packets Socket.IO still
  // holds unsent may move their receipt binding to the next server.
  for (const packet of socket.sendBuffer ?? []) {
    if (packet.data?.[0] !== 'user_input') continue
    const line = pendingLines.get(packet.data[1]?.submission)
    if (line) line.buffered = true
  }
  hydration.dispose()
  clearRoll()
  useAllowance.getState().clear()
  useSession.getState().setConnected(false)
  // #214 F10: a welcome clear emitted while disconnected is lost; drop the
  // placeholder now - a still-active welcome's next heartbeat restores it.
  useSession.getState().setWelcome('')
  useConnectionNotice.getState().show(DISCONNECTED)
})

// ---------- session / startup ----------
let displayedServerInstance: string | undefined
let compressionSequence = 0

// Live and snapshot deliveries share a clock independent of snapshot revision.
function acceptCompression(op: CompressionStamp | null): boolean {
  if (op?.server_instance_id && op.server_instance_id !== displayedServerInstance) return false
  const seq = op?.compression_sequence
  // Old servers have no stamp. A null snapshot can predate the first event.
  if (seq === undefined) return compressionSequence === 0
  if (!Number.isSafeInteger(seq) || seq <= compressionSequence) return false
  compressionSequence = seq
  return true
}

on('input_queued', (p) => {
  if (currentAttempt(p.submission)) settleLine(p.submission)
})
on('connected', (payload) => {
  const previous = hydration.activeServerInstance()
  const changed = previous !== null && previous !== payload.server_instance_id
  if ((!connectionLive && !advertisedBeforeConnect) || changed) beginEpoch()
  advertisedBeforeConnect = !connectionLive
  hydration.advertise(payload.capabilities, payload.server_instance_id)
  const epoch = hydration.currentEpoch()
  const instance = hydration.activeServerInstance()
  useWorld.getState().bindServerInstance(epoch, payload.server_instance_id)
  useSession.setState({ restartButtonLabel: payload.restart_button_label })
  usePlayer.getState().bindServerInstance(epoch, payload.server_instance_id)
  // Only the original process can confirm an earlier enqueue on rejoin.
  if (hydration.supportsRollGenerationsAndReceipts()) {
    payload.queued_submissions?.forEach(id => {
      const line = pendingLines.get(id)
      if (line && !line.buffered && line.instance === instance) settleLine(id)
    })
  }
  for (const line of pendingLines.values()) {
    if (line.buffered) {
      line.buffered = false
      line.epoch = epoch
      line.instance = instance
    }
  }
  heroes.attach(socket, payload.hero_bindings === true && (import.meta.env.VITE_EDITION ?? 'local') === 'local', payload.hero_binding)
  if (payload.server_instance_id && payload.server_instance_id !== displayedServerInstance) {
    useLog.setState({ messages: [], previousSessionCount: 0, images: [] })
    displayedServerInstance = payload.server_instance_id
    compressionSequence = 0
    useDialogs.getState().applyOperationSnapshot({ compression: null })
  }
  // The server sends `connected` and `cached_messages` before Socket.IO
  // delivers `connect`, so the history window must open here (#1373).
  useLog.getState().beginHistorySync()
  useSession.getState().bindInputServer(payload.server_instance_id, payload.capabilities?.input_permission === true)
  if (!heroes.snapshot().blocked) useSession.getState().setConnected(true)
  if (connectionLive && changed) refreshAuthoritativeState()
})
on('version_status', (v) => useSession.getState().setVersion(v))
on('status_update', (s) => {
  const wasProcessing = useSession.getState().isProcessing
  applyProcessingTransition(() => useSession.getState().setStatus(s))
  if (wasProcessing && !useSession.getState().isProcessing) refreshAuthoritativeState()
})
on('startup_status', (s) => {
  useSession.getState().setStartup(s.status, s.phase, s.startupAttemptId, s.input_permission)
  if (s.status === 'ready') refreshAuthoritativeState()
})
// #214 D-214-4=A: background welcome liveness - presentational only, never
// touches isProcessing, so it can never lock the input.
on('welcome_progress', (p) => useSession.getState().setWelcome((p && p.message) || '', p?.kind))
on('game_started', (p) => {
  localStorage.setItem('neq_hasPlayed', 'true')
  useSession.getState().gameStarted(p.message)
  // #1990: a new game; the returned-words hint belongs to the old one.
  useInputSuggestion.getState().forget()
  refreshAuthoritativeState()
})
on('game_resumed', (p) => {
  applyProcessingTransition(() => useSession.getState().gameResumed(p.is_processing, p))
  if (isTransientNotice(p.message)) useConnectionNotice.getState().show(p.message)
  else useLog.getState().append({ type: 'system', content: p.message })
  refreshAuthoritativeState()
})
// #1808: the game thread has ended; the snapshot brings Start back and locks the input.
on('game_loop_ended', (p) => {
  if (useSession.getState().gameEnded(p)) refreshAuthoritativeState()
})
on('input_permission_changed', (p) => useSession.getState().receiveInputPermission(p))
on('startup_recovery_response', (p) => useSession.getState().setRecovery(p))
// The roll can change independently while a snapshot is being built.
// Only compare generations taken under the same lock as the prompt.
let rollRevision = -1
let pendingRoll: { id: string; submission: string } | null = null
function applyRoll(prompt: ServerEvents['roll_prompt']['prompt'], revision?: number, combat?: ServerEvents['roll_prompt']['combat_roll']): void {
  if (revision === undefined ? rollRevision >= 0 : revision <= rollRevision) return
  if (revision !== undefined) rollRevision = revision
  pendingRoll = null
  useRulesRoll.getState().setPrompt(prompt, combat)
}
on('roll_prompt', (p) => {
  if (p.server_instance_id && p.server_instance_id !== hydration.activeServerInstance()) return
  // Only an explicit refusal of this attempt may reopen an unchanged
  // waiting token. Equal snapshots and delayed earlier refusals cannot.
  const reoffer = p.combat_roll ?? p.prompt
  if (p.roll_revision === rollRevision && pendingRoll && p.refused_submission === pendingRoll.submission
      && reoffer && reoffer.id === pendingRoll.id && !reoffer.submitted) {
    const state = useRulesRoll.getState()
    const current = state.combat ?? state.prompt
    pendingRoll = null
    if (current?.id === reoffer.id && !current.submitted) {
      state.setPrompt(state.prompt && { ...state.prompt }, state.combat ?? undefined)
    }
    return
  }
  applyRoll(p.prompt, p.roll_revision, p.combat_roll)
})
on('ui_state_snapshot', (p) => {
  const session = useSession.getState()
  // A snapshot is one atomic revision. If its session portion is stale or
  // belongs to another server instance, its operation portion must not be
  // allowed to roll a terminal dialog back to an older running state.
  // Release closes its short snapshot flight even on a stale launch.
  // A generation-aware server can retry until the session can apply it.
  const current = shouldAcceptSnapshot(session, p)
  if (!current && hydration.supportsRollGenerationsAndReceipts()) return
  if (!hydration.accept('request_ui_snapshot', p) || !current) return
  applyProcessingTransition(() => session.applySnapshot(p))
  applyRoll(p.roll_prompt ?? null, p.roll_revision, p.combat_roll)
  if (p.operations) {
    if (p.operations.restore?.can_resume === false || p.operations.restore?.restart_required === false) cancelPendingRestart()
    const { compression, ...other } = p.operations
    useDialogs.getState().applyOperationSnapshot(
      compression !== undefined && !acceptCompression(compression) ? other : p.operations,
    )
    const module = p.operations.module
    const currentModule = useDialogs.getState().moduleOperation
    // A terminal snapshot heals a client that actually saw this build running,
    // but must not resurrect a completed modal on every fresh page load.
    if (module && (!module.terminal || currentModule?.buildId === module.build_id)) {
      useDialogs.getState().moduleProgress(module)
    }
  }
})

// ---------- game log ----------
on('game_output', (m) => {
  if (m.type === 'input_suggestion') useInputSuggestion.getState().offer(m.content, m.reason)
  else if (m.type === 'system' && isTransientNotice(m.content)) useConnectionNotice.getState().show(m.content)
  else useLog.getState().append(m)
})
on('opening_action_closed', ({ message_id }) => useLog.getState().closeOpeningAction(message_id))
on('cached_messages', (ms) => {
  for (const [id, line] of pendingLines) {
    if (line.disconnected !== undefined) settleLine(id, 'lost')
  }
  useLog.getState().replaceAll(ms)
  useSession.getState().setInputHistoryReady()
})
on('debug_output', (m) => useLog.getState().appendDebug(m))
on('system_message', (p) => {
  if (isTransientNotice(p.content)) useConnectionNotice.getState().show(p.content)
  else useLog.getState().append({ type: 'system', content: p.content })
})
on('error', (p) => useLog.getState().append({ type: 'error', content: p.message }))
on('token_update', (t) => useLog.getState().setTokens(t))
// #2072: the hosted play allowance (a gateway world only; memory only).
on('play_allowance', (p) => {
  // The event and ACK share the pending line. Only the first one offers
  // its text to the allowance composer, which preserves a newer draft.
  const { refused_submission, ...allowance } = p
  if (refused_submission) {
    if (currentAttempt(refused_submission)) settleLine(refused_submission, 'allowance')
    delete allowance.refused_input
  }
  useAllowance.getState().receive(allowance)
  // #2072: the server refused this page's start (free play used or paused): nothing is starting.
  if (p.refused_start && useSession.getState().mode === 'starting') useSession.setState({ mode: 'disconnected' })
})
on('image_generated', (p) => useLog.getState().addImage(p))
on('image_generation_error', (p) => useLog.getState().imageFailed(p))
// Scene images on or off for this session (sent on connect and when it changes).
// A page with AI Images off greys nothing it shows and gets no popup.
on('scene_images_state', (p) =>
  useSceneImages.getState().receive(useSettings.getState().aiImages ? p : { ...p, notify: false }))

// ---------- world ----------
on('location_data_response', (p) => {
  if (hydration.accept('request_location_data', p)) useWorld.getState().setLocation(p)
})
on('party_data_response', (p) => {
  if (hydration.accept('request_party_data', p)) useWorld.getState().setParty(p)
})
on('initiative_data_response', (p) => {
  if (!hydration.accept('request_initiative_data', p)) return
  useWorld.getState().setInitiative(p)
})
on('plot_data_response', (p) => {
  if (hydration.accept('request_plot_data', p)) useWorld.getState().setPlot(p)
})
on('storage_data_response', (p) => {
  if (hydration.accept('request_storage_data', p)) useWorld.getState().setStorage(p)
})
on('map_data_response', (p) => {
  if (hydration.accept('request_map_data', p)) useWorld.getState().setMapData(p)
})

// ---------- player / NPC data ----------
on('player_data_response', (p) => {
  if (hydration.accept('request_player_data', p)) usePlayer.getState().setPlayerData(p)
})
on('npc_details_response', (p) => usePlayer.getState().setNpcDetails(p))
on('npc_inventory_response', (p) => usePlayer.getState().setNpcInventory(p))

// ---------- dialogs / flows ----------
on('save_list_response', (list) => useDialogs.getState().setSaveList(list))
on('module_list_response', (list) => useDialogs.getState().setModuleList(list))
on('restore_complete', (p) => {
  if (p.can_resume === false || p.restart_required === false) cancelPendingRestart()
  useSession.getState().setRestoreResult(p)
  useInputSuggestion.getState().forget() // #1990: Load
  useDialogs.getState().setActionResult({ kind: 'restore', ...p })
  if (isTransientNotice(p.message)) useConnectionNotice.getState().show(p.message)
  else useLog.getState().append({ type: 'system', content: p.message })
})
on('reset_complete', (p) => {
  useDialogs.getState().setActionResult({ kind: 'reset', message: p.message })
  useInputSuggestion.getState().forget() // #1990: Reset
  useLog.getState().append({ type: 'system', content: 'Campaign has been reset. The page will now reload.' })
})
on('message_log_cleared', () => {
  useLog.getState().clear()
  useInputSuggestion.getState().forget() // #1990: setup reset another adventure's save
})
on('exit_acknowledged', () => {
  // The legacy overlay owns fixed player-facing copy. Do not let the server's
  // transport acknowledgment ("Exit acknowledged") replace that sentence.
  const current = useDialogs.getState().actionResult
  if (current?.kind !== 'exit') {
    useDialogs.getState().setActionResult({ kind: 'exit', message: 'You can now safely close this browser tab.' })
  }
})
on('compression_start', (p) => { if (acceptCompression(p)) useDialogs.getState().compressionStart(p) })
on('compression_progress', (p) => { if (acceptCompression(p)) useDialogs.getState().compressionProgress(p) })
on('compression_complete', (p) => { if (acceptCompression(p)) useDialogs.getState().compressionComplete(p) })
on('compression_error', (p) => { if (acceptCompression(p)) useDialogs.getState().compressionFailed(p) })
on('episodic_upgrade_start', (p) => { if (acceptCompression(p)) useDialogs.getState().memoryUpgradeStart(p) })
on('episodic_upgrade_progress', (p) => { if (acceptCompression(p)) useDialogs.getState().memoryUpgradeProgress(p) })
on('episodic_upgrade_complete', (p) => { if (acceptCompression(p)) useDialogs.getState().memoryUpgradeComplete(p) })
on('update_log', (p) => useDialogs.getState().updateLog(p))
on('update_error', (p) => { cancelPendingRestart(); useDialogs.getState().updateError(p) })
on('update_complete', (p) => useDialogs.getState().updateComplete(p))
on('module_creation_progress', (p) => useDialogs.getState().moduleProgress(p))

// ---------- local-edition operator settings (VITE_EDITION=local) ----------
on('companion_voices_changed', (p) => useDialogs.getState().setCompanionVoices(p))
on('provider_changed', (p) => useDialogs.getState().setProvider(p))
on('local_endpoint_changed', (p) => useDialogs.getState().setLocalEndpoint(p))
on('openai_key_status', (p) => useDialogs.getState().setOpenaiKeyStatus(p))
on('openai_key_check', (p) => useDialogs.getState().setOpenaiKeyCheck(p))
on('gemini_key_status', (p) => useDialogs.getState().setGeminiKeyStatus(p))
on('claude_key_status', (p) => useDialogs.getState().setClaudeKeyStatus(p))
on('local_endpoint_test_result', (p) => useDialogs.getState().setEndpointTestResult(p))

// Toolkit/operator-scope events (module_creation_progress, generation_progress,
// generation_complete, generation_error, npc_portrait_progress,
// npc_generation_complete, build_started, module_progress, module_complete,
// module_error, unified_generation_progress, unified_generation_complete,
// update_log, update_error, update_complete, bestiary_update_*,
// npc_description_*) are intentionally NOT bound here: the player app does not
// own them (plan scope rules -- the /toolkit page handles them).
