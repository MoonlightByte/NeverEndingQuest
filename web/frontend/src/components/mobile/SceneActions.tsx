import { useEffect, useState } from 'react'

export function SceneActions({ src }: { src: string }) {
  const [file, setFile] = useState<File | null>(null)
  const [message, setMessage] = useState('')
  const [wall, setWall] = useState(false)
  const [idle, setIdle] = useState(false)
  const [time, setTime] = useState(new Date())
  useEffect(() => {
    if (!idle) return
    const tick = window.setInterval(() => setTime(new Date()), 10000)
    return () => clearInterval(tick)
  }, [idle])
  useEffect(() => {
    const abort = new AbortController()
    setFile(null)
    setMessage('')
    void fetch(src, { signal: abort.signal, cache: 'force-cache' })
      .then(async (r) => {
        if (!r.ok) throw Error()
        const blob = await r.blob()
        const format = /^image\/(png|jpeg|webp|gif|avif)$/i.exec(blob.type)?.[1]
        if (!format) throw Error()
        if (!abort.signal.aborted) setFile(new File([blob], 'NEQ-scene.' + format, { type: blob.type }))
      })
      .catch(() => {
        if (!abort.signal.aborted) setMessage('Open the original image to save or share it.')
      })
    return () => abort.abort()
  }, [src])
  const save = () => {
    if (!file) return
    const link = document.createElement('a')
    link.href = URL.createObjectURL(file)
    link.download = file.name
    link.click()
    window.setTimeout(() => URL.revokeObjectURL(link.href), 30000)
  }
  const share = async () => {
    try {
      if (!file || !navigator.canShare?.({ files: [file] })) {
        setMessage('Save the image, then share it from Photos.')
        return
      }
      await navigator.share({ files: [file] })
    } catch (e) {
      if (!(e instanceof Error && e.name === 'AbortError'))
        setMessage('Save the image and share it from your device.')
    }
  }
  return (
    <div className="mq-scene-actions">
      {message && (
        <p role="status">
          {message}{' '}
          {!file && (
            <a href={src} target="_blank" rel="noreferrer">
              Open image
            </a>
          )}
        </p>
      )}
      {wall && <p>Save the image and choose it in your phone’s wallpaper settings.</p>}
      <div className="mq-pair">
        {wall ? (
          <button
            onClick={() => {
              setTime(new Date())
              setIdle(true)
            }}
          >
            Idle preview
          </button>
        ) : (
          <button onClick={share} disabled={!file}>
            Share
          </button>
        )}
        <button onClick={() => setWall(!wall)}>{wall ? 'Back' : 'Wallpaper'}</button>
        <button onClick={save} disabled={!file}>
          Save image
        </button>
      </div>
      {idle && (
        <button className="mq-idle" onClick={() => setIdle(false)}>
          <img src={src} alt="" />
          <time>{time.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</time>
          <span>{time.toLocaleDateString([], { weekday: 'long', month: 'long', day: 'numeric' })}</span>
          <small>Tap to return</small>
        </button>
      )}
    </div>
  )
}
