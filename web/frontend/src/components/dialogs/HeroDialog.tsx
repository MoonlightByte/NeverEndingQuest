import { useSyncExternalStore } from 'react'
import { createPortal } from 'react-dom'
import { heroes } from '../../services/heroes'
import { DialogShell, dialogButtonPrimary, dialogButtonSecondary } from './DialogShell'
import { ConfirmDialog } from './ConfirmDialog'

export function useHeroes() {
  return useSyncExternalStore(heroes.subscribe, heroes.snapshot)
}

export function HeroDialog({ start, idle, settled }: { start: () => void; idle: boolean; settled: boolean }) {
  const { screen, active, heroes: rows, blocked } = useHeroes()
  if (!screen) return null
  const text = heroes.words
  const close = () => heroes.show(null)
  const draft = rows.some(row => row.draft || row.unavailable)
  if (screen === 'confirm' && !draft) return <ConfirmDialog title={text.confirm} message={text.explain}
    confirmLabel={text.accept} onCancel={close} disabled={!settled || blocked} onConfirm={() => heroes.change()} />
  const list = screen === 'list' || screen === 'confirm'
  return createPortal(
    <DialogShell title={text.list} onClose={close}>
      {list ? rows.map((row, index) => {
        const current = active === row.id
        return <div key={row.id} className="flex flex-wrap items-center justify-between gap-2 py-2">
          <span>{heroes.label(row, index)}</span>
          {current && <strong>{text.current}</strong>}
          {row.unavailable ? <span>{text.unavailable}</span> : (!current || idle) &&
            <button type="button" className={dialogButtonPrimary} disabled={blocked}
              onClick={() => current ? (close(), start()) : heroes.change(row.id)}>
              {row.draft ? text.draft : text.play}
            </button>}
        </div>
      }) : <p role="status">{screen === 'stale' ? text.busy : text[screen]}</p>}
      <div className="neq-dialog-buttons-parity">
        {screen === 'stale' || screen === 'unavailable'
          ? <button className={dialogButtonPrimary} onClick={heroes.retry}>{text.retry}</button>
          : screen !== 'opening' && <button className={dialogButtonSecondary} onClick={close}>{text.cancel}</button>}
      </div>
    </DialogShell>, document.body)
}
