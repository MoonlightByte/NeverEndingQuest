import { heroes } from '../../services/heroes'
import { usePhone } from '../mobile/phoneContext'
import { useEffect, useRef, useState } from 'react'
import { useLog, useSettings } from '../../stores'
import { useEmberDesktop } from '../layout/EmberPresentation'
import { EmberIcon } from '../layout/EmberIcon'
import { claimAudio, finishAudio as finishPlayback, ownsAudio, stopAudio as stopActive } from '../../services/audioCoordinator'

const buttonClass =
  'mr-1.5 inline-flex h-[22px] w-[22px] min-w-[22px] cursor-pointer items-center justify-center rounded ' +
  'border-0 bg-[#4a4a4a] p-0 font-chrome text-xs leading-none hover:bg-[#666] disabled:cursor-not-allowed disabled:bg-[#666]'

const VOICE_LOST = "I've lost my voice for now, so I'll carry on in text. You can choose another voice in Settings."

// #1786: the server's word that the online voice failed; the provider's own text stays in the server log.
class SpeechUnavailable extends Error {
  permanent: boolean
  constructor(permanent: boolean) {
    super('Speech unavailable')
    this.permanent = permanent
  }
}

// Told once, however many narrations fail; a refusal that will stay also rests autoplay.
function tellVoiceLost(permanent: boolean): void {
  const settings = useSettings.getState()
  if (permanent) settings.setVoiceLost(true)
  if (settings.voiceNoticed) return
  settings.setVoiceNoticed(true)
  useLog.getState().append({ type: 'system', content: VOICE_LOST })
}

// #325-P: 10 ms of silence (a 204-byte WAV), played on a narration's element inside the press itself. A
// browser that lets an element play only when a press started it (Safari) then lets the pieces play
// on it, however long their fetches take. Main played a new element after one fetch instead. Its
// source is a blob: URL, made once per page and kept: the desktop app's CSP allows blob: media, not data:.
const UNLOCK_SILENCE_WAV = 'UklGRsQAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YaAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA'
let unlockSource: string | null = null
function unlockSilence(): string {
  if (!unlockSource) {
    const bytes = Uint8Array.from(atob(UNLOCK_SILENCE_WAV), (c) => c.charCodeAt(0))
    unlockSource = URL.createObjectURL(new Blob([bytes], { type: 'audio/wav' }))
  }
  return unlockSource
}

// #325-P: a narration plays piece by piece. The server's plan (/api/tts/plan) cuts it, and
// each piece is one ordinary /api/tts request, fetched while the piece before it plays.
// Every request lands here, even after a stop, so a replay never asks for a piece twice.
type Narration = { pieces: string[] | null; urls: (string | undefined)[]; requests: Map<number, Promise<string>>; dropped: boolean }
const narrations = new Map<string, Narration>()

function dropNarration(narration: Narration) {
  narration.dropped = true
  for (const url of narration.urls) if (url) URL.revokeObjectURL(url)
}

export function resetNarrationAudio() {
  stopActive()
  for (const narration of narrations.values()) dropNarration(narration)
  narrations.clear()
}

function narrationFor(key: string): Narration {
  const known = narrations.get(key)
  if (known) return known
  if (narrations.size >= 12) {
    const first = narrations.keys().next().value
    if (first !== undefined) { dropNarration(narrations.get(first)!); narrations.delete(first) }
  }
  const narration: Narration = { pieces: null, urls: [], requests: new Map(), dropped: false }
  narrations.set(key, narration)
  return narration
}

async function speechFailure(response: Response): Promise<Error> {
  let failure: { error?: string; code?: string; permanent?: boolean } = {}
  try { failure = await response.json() as typeof failure } catch { /* non-JSON */ }
  if (failure.code === 'speech_unavailable') return new SpeechUnavailable(failure.permanent === true)
  return new Error(failure.error ?? 'TTS generation failed')
}

async function speechPlan(narration: Narration, text: string): Promise<string[]> {
  if (narration.pieces) return narration.pieces
  const response = await heroes.post('/api/tts/plan', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text }),
  })
  if (!response.ok) throw await speechFailure(response)
  const plan = await response.json() as { pieces?: unknown }
  const pieces = Array.isArray(plan.pieces) ? plan.pieces.filter((piece): piece is string => typeof piece === 'string') : []
  narration.pieces = pieces
  return pieces
}

// One request per piece: a piece already fetched or on its way is never asked for again.
function speechPiece(narration: Narration, index: number, voice: string, engine: 'openai' | 'openai-hd'): Promise<string> {
  const ready = narration.urls[index]
  if (ready) return Promise.resolve(ready)
  const running = narration.requests.get(index)
  if (running) return running
  const request = (async () => {
    const response = await heroes.post('/api/tts', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: narration.pieces![index], voice, model: engine === 'openai-hd' ? 'tts-1-hd' : 'tts-1' }),
    })
    if (!response.ok) throw await speechFailure(response)
    const url = URL.createObjectURL(await response.blob())
    if (narration.dropped) URL.revokeObjectURL(url)
    else narration.urls[index] = url
    return url
  })()
  narration.requests.set(index, request)
  request.then(() => narration.requests.delete(index), () => narration.requests.delete(index))
  return request
}

export function TtsButton({ content, autoplay = false }: { content: string; autoplay?: boolean }) {
  const mobile = usePhone()?.active
  const wide = useEmberDesktop()
  const ember = mobile || wide
  const enabled = useSettings((s) => s.ttsEnabled)
  const engine = useSettings((s) => s.engine)
  const voice = useSettings((s) => s.voices[s.engine])
  const voiceLost = useSettings((s) => s.voiceLost)
  const idleTitle = voiceLost ? 'DM Voice unavailable. Press to try again.' : 'Play DM Voice'
  const [state, setState] = useState<'idle' | 'loading' | 'playing'>('idle')
  const mounted = useRef(true)
  const playGeneration = useRef(0)
  const ownerRef = useRef(Symbol('narration'))

  // React StrictMode intentionally runs an effect setup/cleanup/setup cycle in
  // development. Reset the flag in setup as well as clearing it in cleanup so
  // asynchronous playback completion can never inherit the simulated cleanup
  // and leave the control stuck in its loading/playing state.
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false; stopActive(ownerRef.current) }
  }, [])

  // Match the legacy global DM Voice switch: turning the feature off stops
  // whichever narration is active, including paid OpenAI audio (not only the
  // browser speech engine).
  useEffect(() => {
    if (!enabled) stopActive()
  }, [enabled])
  useEffect(() => {
    return () => stopActive(ownerRef.current)
  }, [engine, voice])

  const play = async () => {
    if (!enabled) {
      useLog.getState().append({ type: 'system', content: 'Enable "DM Voice" toggle in Settings to use text-to-speech.' })
      return
    }
    if (state === 'playing' || state === 'loading') { stopActive(); return }
    stopActive()
    const owner = Symbol('narration-play')
    ownerRef.current = owner
    const generation = ++playGeneration.current
    claimAudio(owner, () => { playGeneration.current += 1; if (mounted.current) setState('idle') })
    try {
      if (engine === 'browser') {
        if (!('speechSynthesis' in window)) throw new Error('Your browser does not support text-to-speech.')
        const utterance = new SpeechSynthesisUtterance(content)
        const selected = window.speechSynthesis.getVoices().find((entry) => entry.name === voice)
        if (selected) utterance.voice = selected
        utterance.onend = () => finishPlayback(owner, () => { if (mounted.current) setState('idle') })
        utterance.onerror = utterance.onend
        claimAudio(owner, () => { window.speechSynthesis.cancel(); if (mounted.current) setState('idle') })
        setState('playing')
        window.speechSynthesis.speak(utterance)
      } else {
        // #325-P: one element for the whole narration (its source moves to each piece), so
        // the press that started it covers every piece; a stop pauses it and wakes the loop.
        const audio = new Audio()
        try {
          audio.src = unlockSilence()
          audio.play().catch(() => undefined) // in the press, before any await: the unlock
        } catch { /* no unlock: the pieces play as they did before it */ }
        let stopped = false
        let wake: (() => void) | null = null
        const idle = () => { if (mounted.current) setState('idle') }
        claimAudio(owner, () => {
          stopped = true
          playGeneration.current += 1
          audio.onended = null
          audio.onerror = null
          audio.pause()
          wake?.()
          idle()
        })
        const live = () => !stopped && mounted.current && generation === playGeneration.current && ownsAudio(owner)
        setState('loading')
        const speaker = voice || 'fable'
        const narration = narrationFor(`${engine}:${speaker}:${content}`)
        const pieces = await speechPlan(narration, content)
        if (!live()) return
        if (pieces.length === 0) { finishPlayback(owner, idle); return }
        let next = speechPiece(narration, 0, speaker, engine)
        for (let index = 0; index < pieces.length; index += 1) {
          const url = await next
          if (!live()) return
          if (index + 1 < pieces.length) {
            next = speechPiece(narration, index + 1, speaker, engine)
            next.catch(() => undefined) // a failure is told when playback reaches that piece
          }
          const ended = new Promise<boolean>((resolve) => {
            wake = () => resolve(false)
            audio.onended = () => resolve(true)
            audio.onerror = () => resolve(false)
          })
          audio.src = url
          if (index === 0) setState('playing')
          await audio.play()
          if (index === 0) useSettings.getState().setVoiceLost(false)
          if (!(await ended)) { if (live()) finishPlayback(owner, idle); return }
          if (!live()) return
        }
        finishPlayback(owner, idle)
      }
    } catch (error) {
      if (generation !== playGeneration.current || !ownsAudio(owner)) return
      finishPlayback(owner, () => { if (mounted.current) setState('idle') })
      if (error instanceof DOMException && error.name === 'AbortError') return
      if (error instanceof SpeechUnavailable) { tellVoiceLost(error.permanent); return }
      useLog.getState().append({ type: 'error', content: `Voice generation failed: ${error instanceof Error ? error.message : String(error)}` })
    }
  }

  useEffect(() => {
    if (autoplay && enabled && !useSettings.getState().voiceLost) { const timer = window.setTimeout(() => void play(), 100); return () => window.clearTimeout(timer) }
    return undefined
    // Only run once for a newly mounted narration.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  if (ember) return <button aria-pressed={mobile ? state !== 'idle' : undefined} type="button" onClick={() => void play()} title={state === 'playing' ? 'Stop playback' : idleTitle} className="ember-message-action"><EmberIcon name="sound" />{state === 'loading' ? 'Loading…' : state === 'playing' ? 'Stop' : 'Listen'}</button>
  return <button type="button" onClick={() => void play()} title={state === 'playing' ? 'Stop playback' : idleTitle} className={buttonClass} style={{ backgroundColor: state === 'playing' ? '#e74c3c' : state === 'loading' ? '#ffa500' : autoplay ? '#27ae60' : '#4a4a4a', color: '#ddd' }}>{state === 'loading' ? '...' : state === 'playing' ? '■' : '▶'}</button>
}
