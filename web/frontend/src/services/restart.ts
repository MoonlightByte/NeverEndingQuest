export const RELOAD_HERO_KEY = 'neq_reload_game_binding'
const RESTART_BASELINE_KEY = 'neq_restart_server_instance'
/** #2067: the typed outcome of this tab's Load, kept beside the baseline until the reload. */
const RESTORE_OUTCOME_KEY = 'neq_restart_restore_outcome'
/**
 * #2067: the one-shot hand-over to the reloaded page (services/restoreStart.ts reads and removes it).
 * The outcome never travels in the URL, so a typed or shared link cannot start a game.
 */
export const RELOAD_RESTORE_OUTCOME_KEY = 'neq_reload_restore_outcome'

export function hasServerRestarted(baseline: string | null, current: string | null, observedUnavailable = false): boolean {
  if (!current) return false
  if (baseline === 'unavailable') return observedUnavailable
  if (baseline) return current !== baseline
  return observedUnavailable
}

async function readServerInstance(): Promise<string | null> {
  try {
    const response = await fetch(`/api/server-instance?restart_probe=${Date.now()}`, { cache: 'no-store' })
    if (!response.ok) return null
    return ((await response.json()) as { server_instance_id?: string }).server_instance_id ?? null
  } catch { return null }
}

/** Capture process identity before emitting an action that will restart it. */
export async function prepareForServerRestart(isCurrent: () => boolean = () => true): Promise<string | null> {
  if (typeof window === 'undefined') return null
  const instance = await readServerInstance()
  if (isCurrent()) {
    const game = window.neqHeroes?.binding()
    if (game) window.sessionStorage.setItem(RELOAD_HERO_KEY, JSON.stringify(game))
    else window.sessionStorage.removeItem(RELOAD_HERO_KEY)
    window.sessionStorage.setItem(RESTART_BASELINE_KEY, instance ?? 'unavailable')
    // #2067: an earlier Load's outcome (its poll timed out) must not ride on this action's reload; a Load
    // sets its own again through reloadWhenServerReady after this call.
    window.sessionStorage.removeItem(RESTORE_OUTCOME_KEY)
  }
  return instance
}

/** #2067: the typed outcome of a Load, carried to the reloaded page (services/restoreStart.ts). */
export type RestoreReloadOutcome = 'selected_applied' | 'previous_restored' | 'unchanged' | 'recovery_required'

function navigateAfterRestart(path: string): void {
  const restoreOutcome = window.sessionStorage.getItem(RESTORE_OUTCOME_KEY)
  window.sessionStorage.removeItem(RESTART_BASELINE_KEY)
  window.sessionStorage.removeItem(RESTORE_OUTCOME_KEY)
  if (!restoreOutcome) window.sessionStorage.removeItem(RELOAD_HERO_KEY)
  if (restoreOutcome) window.sessionStorage.setItem(RELOAD_RESTORE_OUTCOME_KEY, restoreOutcome)
  else window.sessionStorage.removeItem(RELOAD_RESTORE_OUTCOME_KEY)
  window.location.replace(`${path}?restarted=${Date.now()}`)
}

export function cancelPendingRestart(): void {
  if (typeof window === 'undefined') return
  window.sessionStorage.removeItem(RELOAD_HERO_KEY)
  window.sessionStorage.removeItem(RESTART_BASELINE_KEY)
  window.sessionStorage.removeItem(RESTORE_OUTCOME_KEY)
}

/** A missed completion packet still converges when Socket.IO reconnects. */
export async function reloadIfRestartPending(path = '/play/'): Promise<boolean> {
  if (typeof window === 'undefined') return false
  const baseline = window.sessionStorage.getItem(RESTART_BASELINE_KEY)
  if (!baseline) return false
  const current = await readServerInstance()
  // This runs on a Socket.IO connect. For an unavailable baseline, that
  // reconnect is the post-action transition the HTTP probe could not observe.
  if (hasServerRestarted(baseline, current, true)) {
    navigateAfterRestart(path)
    return true
  }
  return false
}

/**
 * Poll after restore/reset/update and bound the wait instead of hanging forever.
 * Only a Load passes restoreOutcome, and only the page that sent the Load carries it on; reset and
 * update reloads keep the plain URL.
 */
export async function reloadWhenServerReady(path = '/play/', intervalMs = 1000, timeoutMs = 120_000, restoreOutcome?: RestoreReloadOutcome): Promise<void> {
  if (typeof window === 'undefined') return
  const baseline = window.sessionStorage.getItem(RESTART_BASELINE_KEY)
  // Only the page that sent the Load holds a baseline (prepareForServerRestart, this tab's sessionStorage);
  // another open page reloads without the outcome, so one Load sends one start. Kept in storage, so the
  // Socket.IO reconnect path (reloadIfRestartPending) carries it too when it reloads first.
  if (baseline && restoreOutcome) window.sessionStorage.setItem(RESTORE_OUTCOME_KEY, restoreOutcome)
  const deadline = Date.now() + timeoutMs
  let observedUnavailable = false
  while (Date.now() < deadline) {
    const current = await readServerInstance()
    if (!current) observedUnavailable = true
    else if (hasServerRestarted(baseline, current, observedUnavailable)) {
      navigateAfterRestart(path)
      return
    }
    await new Promise<void>((resolve) => window.setTimeout(resolve, intervalMs))
  }
  // Retain the marker. A later Socket.IO reconnect can finish recovery; never
  // clear it by reloading a process whose replacement was not proven.
}
