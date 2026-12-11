// @vitest-environment jsdom
/**
 * #325-P: the press's unlock, with a fake whose play() is a plain method. (A vi.fn play attaches its own
 * handler to every promise it returns, so it would hide an unlock rejection nobody catches.) The unlock
 * source is made once per page, so the order of these cases matters: the first one runs before any source
 * exists in this file.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { useLog, useSettings } from '../../stores'
import { TtsButton, resetNarrationAudio } from './TtsButton'

vi.mock('../../services/socket', () => ({ emitC: vi.fn() }))

type Reply = { ok: boolean; json: () => Promise<unknown>; blob: () => Promise<Blob> }
type Call = { url: string; deliver: (reply: Reply) => void }
let calls: Call[]
let audios: FakeAudio[]
let urls: number
let unlockRefusal: string | null
let pieceRefusal: string | null
let unlockBlobs: Blob[] = [] // every silent source made in this file (a page)
let unlockSourceFails = false

class FakeAudio {
  src = ''
  onended: (() => void) | null = null
  onerror: (() => void) | null = null
  playing = false
  played: string[] = []
  unlockAttempts = 0
  async play() {
    if (this.src === 'blob:unlock') {
      this.unlockAttempts += 1
      if (unlockRefusal) throw new DOMException('refused', unlockRefusal)
      return
    }
    if (pieceRefusal) throw new DOMException('play() can only be initiated by a user gesture.', pieceRefusal)
    this.playing = true
    this.played.push(this.src)
  }
  pause = vi.fn(() => { this.playing = false })
  constructor() { audios.push(this) }
  end() { this.playing = false; this.onended?.() }
}
const ok = (pieces?: string[]): Reply => ({ ok: true, json: async () => ({ pieces }), blob: async () => new Blob(['mp3']) })
const settle = () => act(async () => { for (let i = 0; i < 5; i += 1) await new Promise((resolve) => setTimeout(resolve, 0)) })
const pieceCalls = () => calls.filter((call) => call.url === '/api/tts')
const planCalls = () => calls.filter((call) => call.url === '/api/tts/plan')
const initialLog = useLog.getState()
const initialSettings = useSettings.getState()

async function playTwoPieces() {
  fireEvent.click(screen.getByTitle('Play DM Voice'))
  await settle()
  planCalls().at(-1)!.deliver(ok(['One. ', 'Two. ']))
  await settle()
  pieceCalls().at(-1)!.deliver(ok())
  await settle()
  pieceCalls().at(-1)!.deliver(ok())
  await settle()
}

beforeEach(() => {
  calls = []; audios = []; urls = 0; unlockRefusal = null; pieceRefusal = null
  useLog.setState(initialLog, true)
  useSettings.setState({ ...initialSettings, ttsEnabled: true, engine: 'openai', voiceLost: false, voiceNoticed: false }, true)
  vi.stubGlobal('fetch', vi.fn((url: string) => new Promise<Reply>((resolve) => { calls.push({ url, deliver: resolve }) })))
  vi.stubGlobal('Audio', FakeAudio)
  URL.createObjectURL = vi.fn((blob: Blob) => {
    if (blob.type !== 'audio/wav') return `blob:${++urls}`
    if (unlockSourceFails) throw new Error('no object URLs here')
    unlockBlobs.push(blob)
    return 'blob:unlock'
  })
  URL.revokeObjectURL = vi.fn()
})
afterEach(() => { cleanup(); resetNarrationAudio(); vi.unstubAllGlobals(); unlockSourceFails = false })

describe('TtsButton unlock (#325-P)', () => {
  it('with no unlock source to be had, the pieces play as before the unlock and nothing is told', async () => {
    unlockSourceFails = true
    render(<TtsButton content="One. Two." />)
    await playTwoPieces()
    const audio = audios[0]!
    expect(audio.unlockAttempts).toBe(0)
    expect(audio.played).toEqual(['blob:1'])
    act(() => audio.end())
    await settle()
    expect(audio.played).toEqual(['blob:1', 'blob:2'])
    expect(useLog.getState().messages).toEqual(initialLog.messages)
    expect(unlockBlobs).toHaveLength(0)
  })

  it('the source is one 204-byte WAV blob for the page, made at the first press and kept', async () => {
    render(<><TtsButton content="Alpha." /><TtsButton content="Beta." /></>)
    fireEvent.click(screen.getAllByTitle('Play DM Voice')[0]!)
    expect(audios[0]!.unlockAttempts).toBe(1) // inside the press
    expect(unlockBlobs).toHaveLength(1)
    expect(unlockBlobs[0]!.size).toBe(204)
    expect(unlockBlobs[0]!.type).toBe('audio/wav')
    await settle()
    fireEvent.click(screen.getAllByTitle('Play DM Voice')[1]!) // another narration's press
    expect(audios).toHaveLength(2)
    expect(audios[1]!.unlockAttempts).toBe(1)
    expect(unlockBlobs).toHaveLength(1)
    expect(URL.revokeObjectURL).not.toHaveBeenCalledWith('blob:unlock')
    resetNarrationAudio()
    expect(URL.revokeObjectURL).not.toHaveBeenCalledWith('blob:unlock')
  })

  it('an unlock refused (NotSupportedError, as a CSP would) still lets every piece play, and nothing is told', async () => {
    unlockRefusal = 'NotSupportedError'
    render(<TtsButton content="One. Two." />)
    await playTwoPieces()
    const audio = audios[0]!
    expect(audio.unlockAttempts).toBe(1)
    expect(audio.played).toEqual(['blob:1'])
    act(() => audio.end())
    await settle()
    expect(audio.played).toEqual(['blob:1', 'blob:2'])
    act(() => audio.end())
    await settle()
    expect(screen.getByTitle('Play DM Voice')).toBeTruthy()
    expect(audios).toHaveLength(1)
    expect(useLog.getState().messages).toEqual(initialLog.messages)
  })

  it('an unlock and a piece both refused (NotAllowedError) give the one message the earlier tip gave', async () => {
    unlockRefusal = 'NotAllowedError'; pieceRefusal = 'NotAllowedError'
    render(<TtsButton content="One." />)
    fireEvent.click(screen.getByTitle('Play DM Voice'))
    await settle()
    planCalls()[0]!.deliver(ok(['One.']))
    await settle()
    pieceCalls()[0]!.deliver(ok())
    await settle()
    const added = useLog.getState().messages.slice(initialLog.messages.length)
    expect(added).toHaveLength(1)
    expect(added[0]!.type).toBe('error')
    expect(added[0]!.content).toMatch(/^Voice generation failed: .*play\(\) can only be initiated by a user gesture\.$/)
    expect(audios[0]!.unlockAttempts).toBe(1)
    expect(screen.getByTitle('Play DM Voice')).toBeTruthy()
  })
})
