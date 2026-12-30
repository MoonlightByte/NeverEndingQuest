import { usePhone } from '../mobile/phoneContext'
/**
 * GenerateImageButton -- per-narration "Generate Image" control (plan 4.4b).
 * Emits generate_image with the message content as the prompt (the server adds
 * the style, the typed cast and their reference sheet); the server answers with
 * image_generated (stored in the log store and rendered inline by GameLog next
 * to its narration) or image_generation_error (appended to the log as an error
 * message). The pending state clears when either response lands, when the socket
 * drops during the request and comes back (#1396): an answer sent while no socket
 * was connected is lost, or after 210 s with a notice, so the button never stays
 * stuck. A click made while already disconnected stays pending, since socket.io
 * sends that buffered request on reconnect. While the server has scene images off
 * for this session the button is disabled and its tooltip says why.
 */
import { useEffect, useRef, useState } from 'react'
import { emitC } from '../../services/socket'
import { useLog, useSession } from '../../stores'
import { useSceneImages } from '../../stores/sceneImages'
import { useEmberDesktop } from '../layout/EmberPresentation'
import { EmberIcon } from '../layout/EmberIcon'

const buttonClass =
  'inline-flex h-[22px] cursor-pointer items-center justify-center rounded border-0 bg-[#4caf50] px-2 ' +
  'font-chrome text-[11px] font-bold text-white hover:bg-[#45a049] disabled:cursor-not-allowed disabled:bg-[#666]'

/** The page's longest wait for an answer; the server gives up on the image call at 180 s. */
export const IMAGE_WAIT_MS = 210000
export const IMAGE_LATE_MESSAGE =
  'The scene image has not arrived. It may still finish; check your connection before trying again.'

/** A tall picture for a narrow portrait screen, else a wide one. */
const imageLayout = (): 'desktop' | 'mobile' =>
  window.matchMedia?.('(max-width: 767px) and (orientation: portrait)').matches ? 'mobile' : 'desktop'

export function GenerateImageButton({ content, messageId }: { content: string; messageId?: string }) {
  const mobile = usePhone()?.active
  const wide = useEmberDesktop()
  const ember = mobile || wide
  const [pending, setPending] = useState(false)
  const requestIdRef = useRef<string | undefined>(undefined)
  const images = useLog((s) => s.images)
  const messages = useLog((s) => s.messages)
  const connected = useSession((s) => s.connected)
  const available = useSceneImages((s) => s.available)
  const unavailableTooltip = useSceneImages((s) => s.tooltip)
  const droppedRef = useRef(false)
  const wasConnectedRef = useRef(connected)

  useEffect(() => {
    if (!pending) return
    const timer = window.setTimeout(() => {
      useLog.getState().imageFailed({ request_id: requestIdRef.current, message: IMAGE_LATE_MESSAGE })
      setPending(false)
    }, IMAGE_WAIT_MS)
    return () => window.clearTimeout(timer)
  }, [pending])

  useEffect(() => {
    if (!pending) return
    const requestId = requestIdRef.current
    const matched = images.some((image) =>
      requestId ? image.request_id === requestId : image.source_message_id === messageId)
    const errored = Boolean(requestId && messages.some((message) => message.message_id === `image-error-${requestId}`))
    if (matched || errored) setPending(false)
  }, [pending, images, messages, content, messageId])

  useEffect(() => {
    const wasConnected = wasConnectedRef.current
    wasConnectedRef.current = connected
    if (!pending) return
    if (wasConnected && !connected) {
      droppedRef.current = true
    } else if (connected && droppedRef.current) {
      droppedRef.current = false
      setPending(false)
    }
  }, [pending, connected])

  const request = () => {
    if (pending || !available) return
    droppedRef.current = false
    setPending(true)
    requestIdRef.current = emitC('generate_image', { prompt: content, source_message_id: messageId, layout: imageLayout() })
  }

  const title = pending
    ? 'Image generation in progress'
    : !available
      ? unavailableTooltip ?? 'Scene images are not available on this account.'
      : 'Generate an image for this scene'

  return (
    <button
      type="button"
      onPointerDown={mobile ? e => { if (document.activeElement instanceof HTMLTextAreaElement) e.preventDefault() } : undefined}
      aria-busy={pending}
      onClick={request}
      disabled={pending || !available}
      title={title}
      aria-label={mobile ? title : undefined}
      className={ember ? 'ember-message-action' : buttonClass}
    >
      {ember && <EmberIcon name="image" />}
      {mobile && pending
        ? <span className="mq-painting" role="status">Painting scene…</span>
        : pending ? 'Generating...' : ember ? 'Generate image' : 'Generate Image'}
    </button>
  )
}
