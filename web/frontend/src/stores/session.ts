import { create } from 'zustand'
import type { InputPermission, ServerEvents, WaitRecord } from '../contract/events'

/** UI mode state machine (plan Task 4.5 seeds live here). */
export type UiMode = 'disconnected' | 'starting' | 'play' | 'combat'

export type StartupStatus = 'idle' | 'in_progress' | 'ready' | 'failed'

export interface SessionState {
  /** Socket transport connected. */
  resumeGame: boolean
  missingTranscript: boolean
  connected: boolean
  /** Coarse UI mode; MODAL overlays are orthogonal (dialogs store). */
  mode: UiMode
  /** Server is processing a turn -- input locked. */
  isProcessing: boolean
  /** Mirrors legacy gameStarted/startupInputEnabled command authorization. */
  inputAuthorized: boolean
  /** A non-busy status update has opened the startup wizard input prompt. */
  startupInputReady: boolean
  inputPermissionRequired: boolean
  inputPermission: InputPermission | null
  inputServerInstance: string | undefined
  inputHistoryReady: boolean
  inputAttached: boolean
  statusSequence: number
  /** Status ticker text (status_update.message). */
  statusMessage: string
  /** #1271: the typed in-flight model call, and performance.now() at receipt. */
  wait: WaitRecord | null
  waitReceivedAt: number
  /** #214: background startup-welcome liveness (presentational; never locks input). */
  welcomeMessage: string
  /** #1422 F4: the welcome is a new game's opening scene (typing waits for it). */
  welcomeOpeningScene: boolean
  /** Startup lifecycle (startup_status). */
  startupStatus: StartupStatus
  startupPhase: string
  startupAttemptId: string
  /** Last startup_recovery_response payload. */
  recovery: ServerEvents['startup_recovery_response'] | null
  /** In-process restore trust, separate from startup handoff recovery. */
  restoreRecoveryRequired: boolean
  restorePending: boolean
  /** Last version_status payload. */
  version: ServerEvents['version_status'] | null
  snapshotRevision: number
  serverInstanceId: string | null
  restartButtonLabel?: string

  beginConnection: () => void
  setConnected: (connected: boolean) => void
  /** User pressed Start (start_game emitted). */
  startRequested: () => void
  bindInputServer: (instance: string | undefined, required: boolean) => void
  setInputHistoryReady: () => void
  receiveInputPermission: (permission: InputPermission) => void
  gameEnded: (event: ServerEvents['game_loop_ended']) => boolean
  gameStarted: (message: string) => void
  gameResumed: (isProcessing: boolean, event?: ServerEvents['game_resumed']) => void
  setStatus: (status: ServerEvents['status_update']) => void
  setRestoreResult: (result: ServerEvents['restore_complete']) => void
  setWelcome: (message: string, kind?: ServerEvents['welcome_progress']['kind']) => void
  setStartup: (status: 'in_progress' | 'ready' | 'failed', phase: string, startupAttemptId?: string, permission?: InputPermission) => void
  setRecovery: (recovery: ServerEvents['startup_recovery_response']) => void
  setVersion: (version: ServerEvents['version_status']) => void
  applySnapshot: (snapshot: ServerEvents['ui_state_snapshot']) => void
}

export const useSession = create<SessionState>((set, get) => ({
  resumeGame: false, missingTranscript: false,
  connected: false,
  mode: 'disconnected',
  isProcessing: false,
  inputAuthorized: false,
  startupInputReady: false,
  inputPermissionRequired: false,
  inputPermission: null,
  inputServerInstance: undefined,
  inputHistoryReady: false,
  inputAttached: false,
  statusSequence: -1,
  statusMessage: '',
  wait: null,
  waitReceivedAt: 0,
  welcomeMessage: '',
  welcomeOpeningScene: false,
  startupStatus: 'idle',
  startupPhase: '',
  startupAttemptId: '',
  recovery: null,
  restoreRecoveryRequired: false,
  restorePending: false,
  version: null,
  snapshotRevision: -1,
  serverInstanceId: null,

  beginConnection: () => set({ serverInstanceId: null, snapshotRevision: -1 }),
  // Transport loss must not erase whether a game was running. The derived UI
  // mode still becomes disconnected and locks input until transport returns.
  setConnected: (connected) => set(connected ? { connected } : {
    connected, inputAuthorized: false, startupInputReady: false, inputAttached: false, inputHistoryReady: false,
  }),
  startRequested: () => set({ mode: 'starting', inputAuthorized: false, startupInputReady: false, inputAttached: false }),
  bindInputServer: (instance, required) => set((s) => ({
    inputServerInstance: instance,
    inputPermissionRequired: required,
    ...(instance !== s.inputServerInstance ? {
      inputPermission: null, inputHistoryReady: false, inputAttached: false, statusSequence: -1,
    } : {}),
  })),
  setInputHistoryReady: () => set({ inputHistoryReady: true }),
  receiveInputPermission: (permission) => set(s => permissionPatch(s, permission)),
  gameEnded: ({ input_permission: ended }) => {
    if (!ended) return !get().inputPermissionRequired
    const current = get().inputPermission
    if (!sameOrLaterLaunch(current, ended) || newerPermission(current, ended) !== ended) return false
    set({
      inputPermission: ended,
      inputAttached: false, inputAuthorized: false, startupInputReady: false, mode: 'disconnected',
    })
    return true
  },
  gameStarted: (message) => set({ missingTranscript: false, mode: 'play', startupStatus: 'ready', statusMessage: message, inputAuthorized: true, startupInputReady: false }),
  gameResumed: (isProcessing, event) => set(s => {
    const permission = event?.input_permission
    if (permission && !sameOrLaterLaunch(s.inputPermission, permission)) return {}
    return {
      mode: s.startupStatus === 'ready' ? 'play' : 'starting',
      ...(event?.status_message !== undefined ? statusPatch(s, {
        message: event.status_message, is_processing: isProcessing,
        status_sequence: event.status_sequence, wait: event.wait,
      }) : { isProcessing }),
      inputAuthorized: s.startupStatus === 'ready' || s.startupStatus === 'in_progress',
      startupInputReady: s.startupStatus === 'in_progress' && !isProcessing,
      ...(permission ? {
        inputPermission: newerPermission(s.inputPermission, permission),
        inputPermissionRequired: true, inputAttached: true,
      } : {}),
    }
  }),
  setWelcome: (message, kind) => set({ welcomeMessage: message, welcomeOpeningScene: Boolean(message) && kind === 'opening_scene' }),
  setStatus: (status) => set(s => ({
    ...statusPatch(s, status),
    ...permissionPatch(s, status.input_permission),
  })),
  setStartup: (status, phase, startupAttemptId, permission) => set(s => {
    if (permission && !sameOrLaterLaunch(s.inputPermission, permission)) return {}
    return {
      startupStatus: status,
      startupPhase: phase,
      startupAttemptId: startupAttemptId ?? s.startupAttemptId,
      mode: status === 'ready' ? 'play' : 'starting',
      inputAuthorized: status !== 'failed',
      startupInputReady: false,
      ...(permission ? {
        inputPermission: newerPermission(s.inputPermission, permission),
        inputPermissionRequired: true,
        ...(phase === 'launching' && permission.revision === 0 ? { inputAttached: true } : {}),
      } : {}),
    }
  }),
  setRecovery: (recovery) => set({ recovery }),
  setRestoreResult: (result) => set((s) => ({
    restorePending: result.pending === true,
    restoreRecoveryRequired: result.can_resume === false || result.restore_outcome === 'recovery_required',
    statusMessage: result.message,
    inputAuthorized: result.restart_required === false && result.can_resume !== false ? s.inputAuthorized : false,
    startupInputReady: result.restart_required === false && result.can_resume !== false ? s.startupInputReady : false,
    inputAttached: result.restart_required === false && result.can_resume !== false ? s.inputAttached : false,
  })),
  setVersion: (version) => set({ version }),
  applySnapshot: (snapshot) =>
    set((s) => {
      if (!shouldAcceptSnapshot(s, snapshot)) return {}
      const startupStatus = snapshot.startup?.status ?? s.startupStatus
      return {
        resumeGame: snapshot.resume_game === true,
        missingTranscript: snapshot.missing_transcript === true,
        serverInstanceId: snapshot.server_instance_id,
        snapshotRevision: snapshot.revision,
        mode: snapshot.game_running ? (startupStatus === 'ready' ? 'play' : 'starting') : 'disconnected',
        inputAuthorized: snapshot.game_running && (startupStatus === 'ready' || startupStatus === 'in_progress'),
        ...statusPatch(s, {
          message: snapshot.status_message, is_processing: snapshot.is_processing,
          status_sequence: snapshot.status_sequence, wait: snapshot.wait,
        }),
        startupInputReady: snapshot.game_running && startupStatus === 'in_progress' && !snapshot.is_processing,
        ...(snapshot.input_permission ? {
          inputPermission: newerPermission(s.inputPermission, snapshot.input_permission),
          inputPermissionRequired: true, inputAttached: snapshot.game_running,
        } : {}),
        restorePending: snapshot.operations?.restore?.pending === true,
        restoreRecoveryRequired: snapshot.operations?.restore?.can_resume === false
          || snapshot.operations?.restore?.restore_outcome === 'recovery_required',
        startupStatus,
        startupPhase: snapshot.startup?.phase ?? s.startupPhase,
        startupAttemptId: snapshot.startup?.startupAttemptId ?? s.startupAttemptId,
      }
    }),
}))

function statusPatch(s: SessionState, status: ServerEvents['status_update']): Partial<SessionState> {
  const sequence = status.status_sequence
  if (sequence != null && sequence < s.statusSequence) return {}
  return {
    statusSequence: sequence ?? s.statusSequence,
    statusMessage: status.message,
    isProcessing: status.is_processing,
    wait: status.is_processing ? status.wait ?? null : null,
    waitReceivedAt: performance.now(),
    restoreRecoveryRequired: status.recovery_required ?? s.restoreRecoveryRequired,
    startupInputReady: !s.inputPermissionRequired && s.mode === 'starting' && s.startupStatus === 'in_progress' && !status.is_processing
      ? true
      : s.startupInputReady,
  }
}

function permissionPatch(s: SessionState, permission?: InputPermission): Partial<SessionState> {
  if (!permission || !sameOrLaterLaunch(s.inputPermission, permission)
      || newerPermission(s.inputPermission, permission) !== permission) return {}
  return { inputPermissionRequired: true, inputPermission: permission }
}

function sameOrLaterLaunch(current: InputPermission | null, incoming: InputPermission): boolean {
  return !current || incoming.launch_revision > current.launch_revision
    || (incoming.launch_revision === current.launch_revision && (current.state !== 'ended' || incoming.state === 'ended'))
}

function newerPermission(current: InputPermission | null, incoming: InputPermission): InputPermission {
  if (!current || incoming.launch_revision > current.launch_revision) return incoming
  return incoming.revision >= current.revision ? incoming : current
}

export function shouldAcceptSnapshot(
  current: Pick<SessionState, 'serverInstanceId' | 'snapshotRevision' | 'inputPermission'>,
  snapshot: ServerEvents['ui_state_snapshot'],
): boolean {
  if (current.serverInstanceId && snapshot.server_instance_id !== current.serverInstanceId) return false
  if (snapshot.input_permission && !sameOrLaterLaunch(current.inputPermission, snapshot.input_permission)) return false
  return snapshot.revision >= current.snapshotRevision
}
