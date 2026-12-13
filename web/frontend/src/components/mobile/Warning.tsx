import { useId, type ReactNode } from 'react'
import { DialogShell } from '../dialogs/DialogShell'

type Props = {
  reset?: boolean
  name: string
  subtitle: string
  code: string
  value: string
  edit: (code: string) => void
  cancel: () => void
  confirm: () => void
  locked: boolean
  busy?: boolean
  children?: ReactNode
}
export function Warning({
  reset,
  name,
  subtitle,
  code,
  value,
  edit,
  cancel,
  confirm,
  locked,
  busy,
  children,
}: Props) {
  const id = useId()
  const verb = reset ? 'Reset campaign' : 'Delete save'
  return (
    <DialogShell
      title={reset ? 'Campaign' : 'Saved game'}
      onClose={cancel}
      className={'mq-danger ' + (reset ? 'mq-reset' : '')}
    >
      <div className="mq-warn">
        <section>
          <div className="mq-cube" aria-hidden="true" />
          <h2>{verb}?</h2>
          <div className="mq-victim">
            <strong>{name}</strong>
            <small>{subtitle}</small>
          </div>
          <p>
            {reset
              ? 'A backup is made first. Reset clears your characters, conversations and progress.'
              : 'Only this save will be deleted. You can’t undo this.'}
          </p>
          {reset && (
            <details>
              <summary>What stays safe?</summary>
              <p>
                System files, templates and module restore points stay intact. Modules return to their templates
                and the game restarts at setup.
              </p>
            </details>
          )}
        </section>
        <section>
          <label htmlFor={id}>Type this code to confirm</label>
          <output id={id + '-code'}>{code}</output>
          <input
            id={id}
            aria-describedby={id + '-code'}
            value={value}
            autoComplete="off"
            maxLength={5}
            inputMode="numeric"
            disabled={locked || busy}
            onChange={(e) => edit(e.target.value)}
            placeholder="– – – – –"
          />
          <small role="status">
            {value && (value.length === 5 || /\D/.test(value)) && value !== code
              ? 'The code doesn’t match.'
              : ''}
          </small>
          {children}
          <div className="mq-pair">
            <button onClick={cancel} disabled={busy}>
              Cancel
            </button>
            <button
              disabled={value !== code || locked || busy}
              onClick={() => {
                if (value === code) confirm()
              }}
            >
              {busy ? 'Resetting…' : verb}
            </button>
          </div>
        </section>
      </div>
    </DialogShell>
  )
}
