import { useEffect, useState } from 'react'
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
  const percent = complete ? 100 : total > 0 ? Math.round((completed / total) * 100) : 0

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
    <div
      className={`neq-compression-progress-parity${complete ? ' complete' : ''}${failed ? ' failed' : ''}`}
      role="status"
      aria-live="polite"
    >
      <div className="neq-compression-title-parity">
        {kind === 'memory' ? 'Companion Memory Recovery' : 'Chronicle Compression'}
      </div>
      {kind === 'memory' && (
        <div className="neq-compression-text-parity">Reweaving the companions' shared journey...</div>
      )}
      <div className="neq-compression-bar-track-parity">
        <div
          className={`neq-compression-bar-parity${complete ? ' complete' : ''}${failed ? ' failed' : ''}`}
          style={{
            width: `${percent}%`,
          }}
        />
      </div>
      <div className="neq-compression-status-parity">{statusText}</div>
    </div>
  )
}
