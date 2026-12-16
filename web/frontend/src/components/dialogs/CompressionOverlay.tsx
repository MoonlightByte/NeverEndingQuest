import { useEffect, useState } from 'react'
import { Chronicle } from './Chronicle'
import { useDialogs } from '../../stores'

const HIDE_DELAY_MS = 2000

/** Routine chronicle work is diagnostic. Keep failures and companion recovery visible. */
export function CompressionOverlay() {
  const compression = useDialogs((s) => s.compression)
  const { completed, total, kind, message, error } = compression
  const failed = error !== null
  const complete = compression.terminal && !failed
  const [visible, setVisible] = useState(false)

  useEffect(() => {
    if (failed || (kind === 'memory' && complete)) {
      setVisible(true)
      const timer = window.setTimeout(() => setVisible(false), HIDE_DELAY_MS)
      return () => window.clearTimeout(timer)
    }
    setVisible(false)
  }, [kind, complete, failed, error, message])

  if (kind === 'chronicle' && !failed) return null
  if (!compression.running && !visible) return null

  let statusText: string
  if (kind === 'chronicle') {
    statusText = `Chronicle compression failed: ${error}`
  } else if (failed) {
    statusText = `Companion memory recovery failed: ${error}`
  } else if (complete) {
    statusText = message || 'Companion memory recovery complete.'
  } else {
    const count = total > 0 ? ` (${completed}/${total})` : ''
    statusText = `${message || 'Recovering companion memories...'}${count}`
  }

  return (
    <Chronicle
      floating
      failed={failed}
      title={kind === 'memory' ? 'Companion Memory Recovery' : 'The chronicle was interrupted'}
      text={statusText}
    />
  )
}
