import { useEffect, useState } from 'react'
import { useDialogs, useSession } from '../../stores'
import { Chronicle } from '../dialogs/Chronicle'
import { LONG_WAIT_MS } from '../log/turnStatus'

// Only known routine notices on older servers. Current servers send a typed
// wait or a blank progress message. Never replace unrecognized warnings.
const routine =
  /^(?:Working|The DM is thinking|The Dungeon Master is thinking|Updating character info|Processing combat round|Compressing conversation history|Listening to companion voices(?: \(\d+\/\d+ complete, \d+ seconds? elapsed\))?)(?:\.{1,3}|…)?$/i

function useSustained(active: boolean, delay: number) {
  const [ready, show] = useState(false)
  useEffect(() => {
    if (!active) {
      show(false)
      return
    }
    const id = window.setTimeout(() => show(true), delay)
    return () => window.clearTimeout(id)
  }, [active, delay])
  return active && ready
}

export function PhoneActivity({ busy, status }: { busy: boolean; status: string | null }) {
  const wait = useSession((s) => s.wait)
  const received = useSession((s) => s.waitReceivedAt)
  const connected = useSession((s) => s.connected)
  const book = useDialogs((s) => s.compression)
  const chronicling = useSustained(connected && book.kind === 'chronicle' && book.running, 650)
  const thinking = useSustained(busy && connected, 350)
  const needsAttention = wait
    ? wait.retryInMs != null ||
      wait.phase === 'failed' ||
      wait.elapsedMs + Math.max(0, performance.now() - received) >= LONG_WAIT_MS
    : status && !routine.test(status.trim())
  if (status && (!busy || needsAttention))
    return (
      <p className="neq-turn-status" role="status">
        {status}
      </p>
    )
  if (chronicling) {
    const total = book.total || book.totalSections
    return (
      <Chronicle
        title="Binding the chronicle"
        text={
          total > 0 ? 'Preserving memories · ' + book.completed + ' of ' + total : 'Preserving your adventure…'
        }
      />
    )
  }
  if (!thinking) return null
  return (
    <details className="mq-activity">
      <summary>
        <span aria-hidden="true">✦</span>
        <span role="status">The tale unfolds…</span>
      </summary>
      <div>{status}</div>
    </details>
  )
}
