import { usePhone } from '../mobile/phoneContext'
/**
 * GameLog -- scrolling message log (plan Task 4.4b).
 * Renders the log store ring as typed MessageCards, attaches generated
 * images (image_generated) inline to the narration whose content matches
 * the echoed prompt (GenerateImageButton emits the message content as the
 * prompt). New narration opens at its beginning; reading is never pulled
 * to the ending of a long response.
 */
import { useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useRulesRoll } from '../../stores/rulesRoll'
import { useLog, useWorld } from '../../stores'
import type { GeneratedImage } from '../../stores'
import { SceneImage } from './SceneImage'
import { firstNewNarration, revealStoryStart, softenStoryArrival } from './storyReading'
import { MessageCard } from './MessageCard'
import { useEmberDesktop } from '../layout/EmberPresentation'

/** Within this many pixels of the bottom still counts as pinned. */
const BOTTOM_PIN_THRESHOLD_PX = 48

export function GameLog() {
  const ember = useEmberDesktop()
  const mobile = usePhone()?.active
  // The combat card can shrink the log after the last message has arrived.
  // Reuse the existing pinned/unread decision when the roll changes.
  const combatRollId = useRulesRoll(s => s.combat?.id)
  const messages = useLog((s) => s.messages)
  const images = useLog((s) => s.images)
  const previousSessionCount = useLog((s) => s.previousSessionCount)
  // Cached history can arrive before this connection's first initiative reply.
  const canResume = useWorld((s) => s.revisions.initiative >= 0 && !s.initiativeError && !s.initiative.partyDefeated)
  const showDivider = !mobile || (previousSessionCount > 0 && canResume)
  const containerRef = useRef<HTMLDivElement | null>(null)
  const pinnedRef = useRef(true)
  const heightRef = useRef(0)
  const priorMessagesRef = useRef(messages)
  const unreadRef = useRef<HTMLElement | null>(null)
  const [hasNew, setHasNew] = useState(false)

  // Attach each generated image to the most recent narration whose content
  // equals the image prompt; anything unmatched renders at the end of the log.
  const { imagesByMessage, orphanImages } = useMemo(() => {
    const byMessage = new Map<number, GeneratedImage[]>()
    const orphans: GeneratedImage[] = []
    for (const image of images) {
      let matchIndex = -1
      for (let i = messages.length - 1; i >= 0; i--) {
        const message = messages[i]
        if (message !== undefined && message.type === 'narration' && (
          image.source_message_id
            ? image.source_message_id === message.message_id
            : image.prompt.includes(message.content)
        )) {
          matchIndex = i
          break
        }
      }
      if (matchIndex >= 0) {
        const list = byMessage.get(matchIndex)
        if (list) {
          list.push(image)
        } else {
          byMessage.set(matchIndex, [image])
        }
      } else {
        orphans.push(image)
      }
    }
    return { imagesByMessage: byMessage, orphanImages: orphans }
  }, [messages, images])

  const handleScroll = () => {
    const el = containerRef.current
    // A shrinking log fires this before its observer below has moved it: still at the end.
    if (!el || (pinnedRef.current && el.clientHeight < heightRef.current)) return
    pinnedRef.current = el.scrollHeight - el.scrollTop - el.clientHeight <= BOTTOM_PIN_THRESHOLD_PX
    if (pinnedRef.current) { unreadRef.current = null; setHasNew(false) }
  }

  const readFromStart = (message: HTMLElement) => {
    const el = containerRef.current
    if (!el) return
    pinnedRef.current = false
    revealStoryStart(el, message)
    pinnedRef.current = el.scrollHeight - el.scrollTop - el.clientHeight <= 1
    unreadRef.current = null
    setHasNew(false)
  }

  useLayoutEffect(() => {
    const index = firstNewNarration(messages, priorMessagesRef.current, previousSessionCount)
    priorMessagesRef.current = messages
    const el = containerRef.current
    if (unreadRef.current && !el?.contains(unreadRef.current)) {
      unreadRef.current = null
      setHasNew(false)
    }
    const message = el?.querySelector<HTMLElement>(`[data-story-index="${index}"]`)
    if (message) {
      softenStoryArrival(message)
      if (pinnedRef.current) readFromStart(message)
      else {
        if (!unreadRef.current || !el?.contains(unreadRef.current)) unreadRef.current = message
        setHasNew(true)
      }
    } else if (el && pinnedRef.current) {
      el.scrollTop = el.scrollHeight
    }
  }, [messages, images, previousSessionCount, showDivider, combatRollId])

  // #2577: the phone's keyboard (or a new row above the box) takes height from
  // the log. A player at the end keeps the newest words in view; a player
  // reading further up is left alone. Hidden behind another page it is 0 high.
  useLayoutEffect(() => {
    const el = containerRef.current
    if (!el || typeof ResizeObserver === 'undefined') return
    heightRef.current = el.clientHeight
    const observer = new ResizeObserver(() => {
      const shrunk = el.clientHeight < heightRef.current
      heightRef.current = el.clientHeight
      if (heightRef.current && shrunk && pinnedRef.current) el.scrollTop = el.scrollHeight
    })
    observer.observe(el)
    return () => observer.disconnect()
  }, [mobile])

  const jump = hasNew && (
    <button type="button"
      className={mobile ? 'mq-unread' : 'sticky bottom-2 mx-auto block rounded-full border border-card bg-panel px-4 py-2 text-sm text-primary'}
      onClick={() => {
        const el = containerRef.current
        if (el && unreadRef.current && el.contains(unreadRef.current)) readFromStart(unreadRef.current)
      }}
    >New from the DM ↓</button>
  )

  const log = (
    <div
      ref={containerRef}
      onScroll={handleScroll}
      onLoadCapture={() => {
        const el = containerRef.current
        if (ember && el && pinnedRef.current) el.scrollTop = el.scrollHeight
      }}
      role="log"
      aria-label="Game log"
      className="neq-game-log h-full min-h-0 overflow-y-auto px-[10px] py-2"
    >
      {messages.length > 0 || orphanImages.length > 0 ? (
        <>
          {!mobile && previousSessionCount > 0 && <div className="neq-session-divider mx-auto my-8 max-w-[500px] rounded border border-card py-2 text-center font-log text-sm italic text-secondary">--- Previous Session Messages ---</div>}
          {messages.map((message, index) => <div key={message.message_id ?? index} data-story-index={message.type === 'narration' ? index : undefined}>{index === previousSessionCount && showDivider && <div className="neq-session-divider mx-auto my-8 max-w-[500px] rounded border border-card py-2 text-center font-log text-sm italic text-secondary">{mobile ? 'Your tale resumes' : ember ? 'Current session' : '--- Current Session ---'}</div>}<MessageCard message={message} images={imagesByMessage.get(index)} /></div>)}
          {previousSessionCount === messages.length && previousSessionCount > 0 && showDivider && <div className="neq-session-divider mx-auto my-8 max-w-[500px] rounded border border-card py-2 text-center font-log text-sm italic text-secondary">{mobile ? 'Your tale resumes' : '--- Current Session ---'}</div>}
          {orphanImages.map((image, index) => (
            <div key={`${image.image_url}-${index}`} className="my-4 flex justify-center">
              <SceneImage
                image={image}
                className="max-w-full rounded-lg border-2 border-card"
              />
            </div>
          ))}
          {!mobile && jump}
        </>
      ) : null}
    </div>
  )
  // On phones the unread action gets its own row outside the scrolling text.
  return mobile ? <>{log}{jump}</> : log
}
