import { usePhone } from '../mobile/phoneContext'
import { Warning } from '../mobile/Warning'
import { generateResetCode } from './ResetDialog'
import { useEffect, useRef, useState } from 'react'
import { emitC } from '../../services/socket'
import { useDialogs, useLog, useSession } from '../../stores'
import { ConfirmDialog } from './ConfirmDialog'
import { prepareForServerRestart, reloadWhenServerReady } from '../../services/restart'
import { useEmberViewport } from '../layout/useEmberViewport'
import {
  DialogShell,
  dialogButtonDanger,
  dialogButtonPrimary,
  dialogButtonSecondary,
} from './DialogShell'

interface SaveEntry {
  folder: string
  /** #1715: the module folder the list found the save in (typed by the server); null = the default folder. */
  saveModule: string | null
  mode: string
  date: string
  module: string
  location: string
  description: string
  autoBackup: string
}

// #1376: the typed save_metadata kind of the save the game takes before the
// Effects V2 conversion. Only this field labels it; the description is never read.
const EFFECTS_BACKUP_KIND = 'effects_v2_preconversion'

function asString(value: unknown): string {
  if (typeof value === 'string') return value
  if (typeof value === 'number') return String(value)
  return ''
}

function toSaveEntry(raw: Record<string, unknown>): SaveEntry {
  const gameState =
    typeof raw['game_state'] === 'object' && raw['game_state'] !== null
      ? (raw['game_state'] as Record<string, unknown>)
      : {}
  return {
    folder: asString(raw['save_folder']),
    saveModule: typeof raw['save_module'] === 'string' ? raw['save_module'] : null,
    mode: asString(raw['save_mode']),
    date: asString(raw['save_date_readable']) || 'Unknown',
    module: asString(raw['module']) || (typeof raw['save_module'] === 'string' ? raw['save_module'] : '') || 'Unknown Module',
    location: asString(gameState['current_location']) || 'Unknown Location',
    description: asString(raw['description']),
    autoBackup: asString(raw['auto_backup']),
  }
}

/** One save in the list: its folder and the module folder it was listed from (#1715). */
interface SavePick {
  folder: string
  saveModule: string | null
}

const samePick = (a: SavePick | null, b: SavePick | null) =>
  a !== null && b !== null && a.folder === b.folder && a.saveModule === b.saveModule

/** The action parameters for a pick; saveModule only when the list typed one, so the default folder's payload is unchanged. */
const pickParameters = (pick: SavePick) =>
  pick.saveModule === null ? { saveFolder: pick.folder } : { saveFolder: pick.folder, saveModule: pick.saveModule }

const saveExists = (pick: SavePick) => useDialogs.getState().saveList?.some(entry => samePick(toSaveEntry(entry), pick)) === true

function LoadDialogBody() {
  const mobile = usePhone()?.active
  const ember = useEmberViewport()
  const closeDialog = useDialogs((s) => s.closeDialog)
  const saveList = useDialogs((s) => s.saveList)
  const recoveryRequired = useSession((s) => s.restoreRecoveryRequired)
  const [selected, setSelected] = useState<SavePick | null>(null)
  const [restoring, setRestoring] = useState(false)
  const [restoreError, setRestoreError] = useState('')
  const connected = useSession((s) => s.connected)
  const [confirmation, setConfirmation] = useState<{ kind: 'load' | 'delete'; pick: SavePick } | null>(null)
  const [code,setCode] = useState('')
  const [typed,setTyped] = useState('')
  const operation = useRef(0)
  const busy = useRef(false)
  const cancelConfirmation = () => {
    operation.current++
    busy.current = false
    setRestoring(false)
    setConfirmation(null)
  }
  useEffect(() => {
    if (!connected) cancelConfirmation()
    return () => { operation.current++; busy.current = false }
  }, [connected])
  useEffect(() => {
    if (selected && !saveExists(selected)) setSelected(null)
    if (confirmation && !saveExists(confirmation.pick)) cancelConfirmation()
  }, [saveList, selected, confirmation])
  const refreshTimer = useRef<number | null>(null)

  // Ask for the current list every time the dialog opens (body mounts).
  useEffect(() => {
    if (useSession.getState().connected) emitC('action', { action: 'listSaves' })
    return () => {
      if (refreshTimer.current !== null) window.clearTimeout(refreshTimer.current)
    }
  }, [])

  const performLoad = async (pick: SavePick) => {
    if (busy.current || !useSession.getState().connected || !saveExists(pick)) return
    const ticket = ++operation.current
    busy.current = true
    setRestoring(true)
    setRestoreError('')
    try {
      await prepareForServerRestart(() => ticket === operation.current && useSession.getState().connected && saveExists(pick))
      if (ticket !== operation.current || !useSession.getState().connected || !saveExists(pick)) {
        return
      }
      emitC('action', { action: 'restoreGame', parameters: pickParameters(pick) })
      closeDialog()
      // restore_complete triggers the page reload (see LoadDialog effect below).
    } catch (error) {
      if (ticket !== operation.current) return
      setRestoreError(`Game restore could not start: ${error instanceof Error ? error.message : String(error)}`)
      useLog.getState().append({
        type: 'error',
        content: `Game restore could not start: ${error instanceof Error ? error.message : String(error)}`,
      })
      setRestoring(false)
      busy.current = false
    }
  }

  const deleteSelected = (pick: SavePick) => {
    if (busy.current || restoring || useSession.getState().restoreRecoveryRequired
      || !useSession.getState().connected || !saveExists(pick)) return
    busy.current = true
    emitC('action', { action: 'deleteSave', parameters: pickParameters(pick) })
    setConfirmation(null)
    setSelected(null)
    // Legacy parity: refresh the list shortly after the delete lands.
    refreshTimer.current = window.setTimeout(() => {
      busy.current = false
      if (useSession.getState().connected) emitC('action', { action: 'listSaves' })
    }, 500)
  }

  const entries = (saveList ?? []).map(toSaveEntry).filter((e) => e.folder !== '')
  const requestConfirmation = (kind: 'load' | 'delete') => {
    if (!selected || busy.current || !useSession.getState().connected || !saveExists(selected)) return
    setRestoreError('')
    if (kind === 'delete') { setCode(generateResetCode()); setTyped('') }
    if (ember || mobile) setConfirmation({ kind, pick: selected })
    else if (window.confirm(kind === 'load' ? 'Load this save point? Anything that happened after it was saved will be lost.' : 'Delete this save? This cannot be undone.')) {
      if (kind === 'load') void performLoad(selected)
      else deleteSelected(selected)
    }
  }

  if (mobile) {
    const pick = entries.find(e => samePick(e,selected))
    const backup = pick?.autoBackup === EFFECTS_BACKUP_KIND
    const label = pick?.description.trim() || pick?.folder || ''
    const subtitle = pick ? [pick.module.replaceAll('_',' '),pick.location,pick.date].join(' · ') : ''
    if (pick && confirmation && samePick(confirmation.pick,pick)) {
      if (confirmation.kind === 'delete') return <Warning name={label} subtitle={subtitle}
        code={code} value={typed} edit={setTyped} locked={!connected || recoveryRequired}
        cancel={cancelConfirmation} confirm={() => { if(code && typed===code)deleteSelected(confirmation.pick) }} />
      return <DialogShell title="Load this game?" onClose={cancelConfirmation} className="mq-menu">
        <h2>{label}</h2><p>{subtitle}</p>
        <p>Anything that happened after this save will be lost.</p>
        {backup && <p className="mq-warning">This backup predates the effects upgrade. Loading it restores the earlier module setup.</p>}
        {restoreError && <p role="alert">{restoreError}</p>}
        <div className="mq-pair"><button onClick={cancelConfirmation}>Cancel</button>
          <button className="mq-gold" disabled={restoring || !connected} onClick={() => void performLoad(confirmation.pick)}>{restoring?'Loading…':'Load game'}</button></div>
      </DialogShell>
    }
    return <DialogShell title="Load game" onClose={closeDialog} className="mq-saves">
      <div className="mq-save-list">
        {saveList===null?'Loading…':entries.length===0?'No save games found.':entries.map(e =>
          <button key={JSON.stringify([e.saveModule,e.folder])} onClick={()=>setSelected(e)} aria-pressed={samePick(e,selected)}>
            <i/><span>{e.description.trim()||e.folder}<small>{[e.location, e.autoBackup===EFFECTS_BACKUP_KIND ? 'Auto backup' : e.mode==='full' ? 'Archive' : ''].filter(Boolean).join(' · ')}</small></span><time>{e.date}</time>
          </button>)}
      </div>
      <div className="mq-save-footer">
        {pick ? <><small>{[pick.module.replaceAll('_',' '),backup?'Auto backup':pick.mode==='full'?'Archive':'Game state',pick.date].filter(Boolean).join(' · ')}</small><strong>{label}</strong></> : <span>Choose a save</span>}
        <button className="mq-gold" disabled={!pick||!connected} onClick={()=>requestConfirmation('load')}>Load game</button>
        <button className="mq-warning" disabled={!pick||!connected||recoveryRequired} onClick={()=>requestConfirmation('delete')}>Delete selected save</button>
      </div>
    </DialogShell>
  }
  return (
    <DialogShell title="Load Saved Game" onClose={closeDialog} maxWidth="700px" legacy>
      <div>
        <div className="neq-save-list-parity">
          {saveList === null ? (
            <p className="neq-save-list-empty-parity">Loading...</p>
          ) : entries.length === 0 ? (
            <p className="neq-save-list-empty-parity">No save games found.</p>
          ) : (
            entries.map((entry) => {
              const isSelected = samePick(entry, selected)
              return (
                <button
                  key={`${entry.saveModule ?? ''}/${entry.folder}`}
                  type="button"
                  onClick={() => setSelected({ folder: entry.folder, saveModule: entry.saveModule })}
                  aria-pressed={isSelected}
                  className="neq-save-item-parity"
                >
                  <div className="neq-save-item-header-parity">
                    {entry.folder}
                    {entry.mode && (
                      <span className={`neq-save-mode-badge-parity ${entry.mode === 'full' ? 'full' : 'essential'}`}>
                        {entry.mode}
                      </span>
                    )}
                    {entry.autoBackup === EFFECTS_BACKUP_KIND && (
                      <span className="neq-save-mode-badge-parity auto-backup">Auto backup</span>
                    )}
                  </div>
                  <div>
                    <div className="neq-save-detail-row-parity"><span className="neq-save-detail-label-parity">Date:</span><span className="neq-save-detail-value-parity date">{entry.date}</span></div>
                    <div className="neq-save-detail-row-parity"><span className="neq-save-detail-label-parity">Module:</span><span className="neq-save-detail-value-parity module">{entry.module}</span></div>
                    <div className="neq-save-detail-row-parity"><span className="neq-save-detail-label-parity">Location:</span><span className="neq-save-detail-value-parity location">{entry.location}</span></div>
                    {entry.autoBackup === EFFECTS_BACKUP_KIND && (
                      <div className="neq-save-detail-row-parity"><span className="neq-save-detail-label-parity">Backup:</span><span className="neq-save-detail-value-parity auto-backup">Taken before the effects upgrade. Loading it returns to before that upgrade and its module setup.</span></div>
                    )}
                    {entry.description && (
                      <div className="neq-save-detail-row-parity"><span className="neq-save-detail-label-parity">Notes:</span><span className="neq-save-detail-value-parity description">{entry.description}</span></div>
                    )}
                  </div>
                </button>
              )
            })
          )}
        </div>

        {restoring && (
          <p className="mt-3 text-center font-log text-xs text-accent">
            Restoring save... the page will reload when the server is ready.
          </p>
        )}

        <div className="neq-dialog-buttons-parity">
          <button type="button" className={dialogButtonSecondary} onClick={closeDialog}>
            Cancel
          </button>
          <button
            type="button"
            className={dialogButtonDanger}
            onClick={() => requestConfirmation('delete')}
            disabled={!selected || restoring || recoveryRequired || !connected}
          >
            Delete
          </button>
          <button
            type="button"
            className={dialogButtonPrimary}
            onClick={() => requestConfirmation('load')}
            disabled={!selected || restoring || !connected}
          >
            Load Game
          </button>
        </div>
        {confirmation && <ConfirmDialog
          title={confirmation.kind === 'load' ? 'Restore Saved Game' : 'Delete Saved Game'}
          message={confirmation.kind === 'load' ? 'Load this save point? Anything that happened after it was saved will be lost.' : 'Delete this save? This cannot be undone.'}
          confirmLabel={confirmation.kind === 'load' ? 'Restore Game' : 'Delete Save'}
          pending={restoring} error={restoreError} disabled={!connected} onCancel={cancelConfirmation}
          onConfirm={() => confirmation.kind === 'load' ? void performLoad(confirmation.pick) : deleteSelected(confirmation.pick)}
        />}
      </div>
    </DialogShell>
  )
}

/**
 * Load dialog: action listSaves -> save_list_response; Load emits restoreGame and
 * reloads the page on restore_complete; Delete emits deleteSave (plan 4.4e).
 */
export function LoadDialog() {
  const open = useDialogs((s) => s.open)
  const actionResult = useDialogs((s) => s.actionResult)

  // restore_complete lands in the dialogs store as an actionResult; the server
  // restarts itself after emitting it, so the client reloads to reattach.
  useEffect(() => {
    if (actionResult?.kind === 'restore'
      && actionResult.can_resume !== false
      && (actionResult.restart_required ?? (actionResult.restore_outcome === undefined || actionResult.can_resume === true))) {
      // #2067: the reloaded page starts the game itself only for selected_applied (services/restoreStart.ts).
      void reloadWhenServerReady('/play/', 1000, 120_000, actionResult.restore_outcome)
    }
  }, [actionResult])

  if (open !== 'load') return null
  return <LoadDialogBody />
}
