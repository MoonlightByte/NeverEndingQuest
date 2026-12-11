// @vitest-environment jsdom
/**
 * #325-P: OpenAI narration plays piece by piece. The plan comes from /api/tts/plan, each piece is one
 * /api/tts request fetched while the piece before it plays, and no piece is ever asked for twice.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { useLog, useSettings } from '../../stores'
import { TtsButton, resetNarrationAudio } from './TtsButton'

vi.mock('../../services/socket', () => ({ emitC: vi.fn() }))

const VOICE_LOST = "I've lost my voice for now, so I'll carry on in text. You can choose another voice in Settings."
const initialLog = useLog.getState()
const initialSettings = useSettings.getState()

type Reply = { ok: boolean; json: () => Promise<unknown>; blob: () => Promise<Blob> }
type Call = { url: string; body: { text: string; voice?: string; model?: string }; deliver: (reply: Reply) => void }

let calls: Call[]
let audios: FakeAudio[]
let urls: number

class FakeAudio {
  src = ''
  onended: (() => void) | null = null
  onerror: (() => void) | null = null
  playing = false
  played: string[] = []
  unlocks = 0
  // The press's unlock (the page's silent WAV, blob:unlock here) is counted apart from the pieces it plays.
  play = vi.fn(async () => {
    if (this.src === 'blob:unlock') { this.unlocks += 1; return }
    this.playing = true
    this.played.push(this.src)
  })
  pause = vi.fn(() => { this.playing = false })
  constructor() { audios.push(this) }
  end() { this.playing = false; this.onended?.() }
}

const ok = (pieces?: string[]): Reply => ({ ok: true, json: async () => ({ pieces }), blob: async () => new Blob(['mp3']) })
const refused = (permanent: boolean): Reply => ({
  ok: false, json: async () => ({ error: 'Speech is unavailable.', code: 'speech_unavailable', permanent }), blob: async () => new Blob([]),
})
const settle = () => act(async () => { for (let i = 0; i < 5; i += 1) await new Promise((resolve) => setTimeout(resolve, 0)) })
const pieceCalls = () => calls.filter((call) => call.url === '/api/tts')
const planCalls = () => calls.filter((call) => call.url === '/api/tts/plan')

beforeEach(() => {
  calls = []
  audios = []
  urls = 0
  useLog.setState(initialLog, true)
  useSettings.setState({ ...initialSettings, ttsEnabled: true, engine: 'openai', voiceLost: false, voiceNoticed: false }, true)
  vi.stubGlobal('fetch', vi.fn((url: string, init: { body: string }) => new Promise<Reply>((resolve) => {
    calls.push({ url, body: JSON.parse(init.body) as Call['body'], deliver: resolve })
  })))
  vi.stubGlobal('Audio', FakeAudio)
  URL.createObjectURL = vi.fn((blob: Blob) => (blob.type === 'audio/wav' ? 'blob:unlock' : `blob:${++urls}`))
  URL.revokeObjectURL = vi.fn()
})

afterEach(() => {
  cleanup()
  resetNarrationAudio()
  vi.unstubAllGlobals()
})

describe('TtsButton narration pieces (#325-P)', () => {
  it('plays the planned pieces in order, each asked for once and one ahead', async () => {
    render(<TtsButton content="One. Two. Three." />)
    fireEvent.click(screen.getByTitle('Play DM Voice'))
    await settle()
    expect(planCalls()).toHaveLength(1)
    expect(planCalls()[0]!.body).toEqual({ text: 'One. Two. Three.' })
    planCalls()[0]!.deliver(ok(['One. ', 'Two. ', 'Three.']))
    await settle()
    expect(pieceCalls().map((call) => call.body.text)).toEqual(['One. '])
    expect(pieceCalls()[0]!.body).toMatchObject({ model: 'tts-1' })
    pieceCalls()[0]!.deliver(ok())
    await settle()
    const audio = audios[0]!
    expect(audio.played).toEqual(['blob:1'])
    expect(screen.getByTitle('Stop playback')).toBeTruthy()
    // The next piece is on its way while the first plays; the one after is not asked for yet.
    expect(pieceCalls().map((call) => call.body.text)).toEqual(['One. ', 'Two. '])
    pieceCalls()[1]!.deliver(ok())
    await settle()
    act(() => audio.end())
    await settle()
    expect(audio.played).toEqual(['blob:1', 'blob:2'])
    expect(pieceCalls().map((call) => call.body.text)).toEqual(['One. ', 'Two. ', 'Three.'])
    pieceCalls()[2]!.deliver(ok())
    await settle()
    act(() => audio.end())
    await settle()
    expect(audio.played).toEqual(['blob:1', 'blob:2', 'blob:3'])
    act(() => audio.end())
    await settle()
    expect(screen.getByTitle('Play DM Voice')).toBeTruthy()
    expect(audios).toHaveLength(1)
    expect(pieceCalls()).toHaveLength(3)
    expect(useLog.getState().messages).toEqual(initialLog.messages)
  })

  it('a stop pauses at once, lets the piece on its way land, and a replay asks for nothing again', async () => {
    render(<TtsButton content="First part. Second part." />)
    fireEvent.click(screen.getByTitle('Play DM Voice'))
    await settle()
    planCalls()[0]!.deliver(ok(['First part. ', 'Second part.']))
    await settle()
    pieceCalls()[0]!.deliver(ok())
    await settle()
    const first = audios[0]!
    expect(first.playing).toBe(true)
    expect(pieceCalls()).toHaveLength(2)
    fireEvent.click(screen.getByTitle('Stop playback'))
    expect(first.pause).toHaveBeenCalled()
    expect(first.playing).toBe(false)
    expect(screen.getByTitle('Play DM Voice')).toBeTruthy()
    pieceCalls()[1]!.deliver(ok())
    await settle()
    expect(first.played).toEqual(['blob:1'])
    fireEvent.click(screen.getByTitle('Play DM Voice'))
    await settle()
    const second = audios[1]!
    expect(second.played).toEqual(['blob:1'])
    act(() => second.end())
    await settle()
    expect(second.played).toEqual(['blob:1', 'blob:2'])
    act(() => second.end())
    await settle()
    expect(planCalls()).toHaveLength(1)
    expect(pieceCalls()).toHaveLength(2)
    expect(first.played).toEqual(['blob:1'])
    expect(screen.getByTitle('Play DM Voice')).toBeTruthy()
  })

  it('a stop while the first piece loads plays nothing, and that piece is kept for the replay', async () => {
    render(<TtsButton content="Short tale." />)
    fireEvent.click(screen.getByTitle('Play DM Voice'))
    await settle()
    planCalls()[0]!.deliver(ok(['Short tale.']))
    await settle()
    // Loading: the same button stops it (as before #325-P).
    expect(screen.getByTitle('Play DM Voice').textContent).toBe('...')
    fireEvent.click(screen.getByTitle('Play DM Voice'))
    expect(screen.getByTitle('Play DM Voice').textContent).toBe('\u25b6')
    pieceCalls()[0]!.deliver(ok())
    await settle()
    expect(audios[0]!.played).toEqual([])
    fireEvent.click(screen.getByTitle('Play DM Voice'))
    await settle()
    expect(audios[1]!.played).toEqual(['blob:1'])
    expect(pieceCalls()).toHaveLength(1)
  })

  it('a later piece that fails is told when playback reaches it, with the existing line, and tried once more on the next press', async () => {
    render(<TtsButton content="Heard. Lost." />)
    fireEvent.click(screen.getByTitle('Play DM Voice'))
    await settle()
    planCalls()[0]!.deliver(ok(['Heard. ', 'Lost.']))
    await settle()
    pieceCalls()[0]!.deliver(ok())
    await settle()
    pieceCalls()[1]!.deliver(refused(false))
    await settle()
    const audio = audios[0]!
    expect(audio.playing).toBe(true)
    expect(useLog.getState().messages.at(-1)?.content).not.toBe(VOICE_LOST)
    act(() => audio.end())
    await settle()
    expect(useLog.getState().messages.at(-1)).toMatchObject({ type: 'system', content: VOICE_LOST })
    expect(screen.getByTitle('Play DM Voice')).toBeTruthy()
    expect(useSettings.getState().voiceLost).toBe(false)
    expect(audio.played).toEqual(['blob:1'])
    fireEvent.click(screen.getByTitle('Play DM Voice'))
    await settle()
    expect(pieceCalls().map((call) => call.body.text)).toEqual(['Heard. ', 'Lost.', 'Lost.'])
    expect(audios[1]!.played).toEqual(['blob:1'])
  })

  it('a refusal that will stay marks the voice lost when playback reaches it', async () => {
    render(<TtsButton content="Heard. Refused." />)
    fireEvent.click(screen.getByTitle('Play DM Voice'))
    await settle()
    planCalls()[0]!.deliver(ok(['Heard. ', 'Refused.']))
    await settle()
    pieceCalls()[0]!.deliver(ok())
    await settle()
    pieceCalls()[1]!.deliver(refused(true))
    await settle()
    act(() => audios[0]!.end())
    await settle()
    expect(useSettings.getState().voiceLost).toBe(true)
    expect(screen.getByTitle('DM Voice unavailable. Press to try again.')).toBeTruthy()
  })

  it('a stop before a failing piece is reached says nothing', async () => {
    render(<TtsButton content="Heard. Never reached." />)
    fireEvent.click(screen.getByTitle('Play DM Voice'))
    await settle()
    planCalls()[0]!.deliver(ok(['Heard. ', 'Never reached.']))
    await settle()
    pieceCalls()[0]!.deliver(ok())
    await settle()
    fireEvent.click(screen.getByTitle('Stop playback'))
    pieceCalls()[1]!.deliver(refused(false))
    await settle()
    expect(useLog.getState().messages).toEqual(initialLog.messages)
    expect(screen.getByTitle('Play DM Voice')).toBeTruthy()
  })

  it('another narration started meanwhile stops this one, and its late piece never plays', async () => {
    render(<><TtsButton content="Older tale." /><TtsButton content="Newer tale." /></>)
    const [older, newer] = screen.getAllByTitle('Play DM Voice')
    fireEvent.click(older!)
    await settle()
    planCalls()[0]!.deliver(ok(['Older tale.']))
    await settle()
    fireEvent.click(newer!)
    await settle()
    pieceCalls()[0]!.deliver(ok())
    await settle()
    expect(audios[0]!.played).toEqual([])
    planCalls()[1]!.deliver(ok(['Newer tale.']))
    await settle()
    pieceCalls()[1]!.deliver(ok())
    await settle()
    expect(audios[1]!.played).toEqual(['blob:2'])
    expect(screen.getAllByTitle('Stop playback')).toHaveLength(1)
  })

  it('an unmount during playback pauses the narration', async () => {
    const view = render(<TtsButton content="Leaving now." />)
    fireEvent.click(screen.getByTitle('Play DM Voice'))
    await settle()
    planCalls()[0]!.deliver(ok(['Leaving now.']))
    await settle()
    pieceCalls()[0]!.deliver(ok())
    await settle()
    expect(audios[0]!.playing).toBe(true)
    view.unmount()
    expect(audios[0]!.playing).toBe(false)
  })

  it('a plan with no speakable piece plays nothing and asks for no piece', async () => {
    render(<TtsButton content="   " />)
    fireEvent.click(screen.getByTitle('Play DM Voice'))
    await settle()
    planCalls()[0]!.deliver(ok([]))
    await settle()
    expect(pieceCalls()).toHaveLength(0)
    expect(screen.getByTitle('Play DM Voice')).toBeTruthy()
  })

  it('a plan refused for its length (over 8 pieces) is told with the existing line and asks for no piece', async () => {
    render(<TtsButton content="Far too long a tale." />)
    fireEvent.click(screen.getByTitle('Play DM Voice'))
    await settle()
    planCalls()[0]!.deliver(refused(false))
    await settle()
    expect(pieceCalls()).toHaveLength(0)
    expect(useLog.getState().messages.at(-1)).toMatchObject({ type: 'system', content: VOICE_LOST })
    expect(screen.getByTitle('Play DM Voice')).toBeTruthy()
    expect(audios[0]!.played).toEqual([])
  })

  it('the press itself starts its one element (the unlock), before any request is answered', async () => {
    render(<TtsButton content="One. Two." />)
    fireEvent.click(screen.getByTitle('Play DM Voice'))
    // Still inside the click: the element exists and play() ran on it; the plan is sent, not answered.
    expect(audios).toHaveLength(1)
    expect(audios[0]!.unlocks).toBe(1)
    expect(audios[0]!.play).toHaveBeenCalledTimes(1)
    expect(calls.map((call) => call.url)).toEqual(['/api/tts/plan'])
    await settle()
    planCalls()[0]!.deliver(ok(['One. ', 'Two. ']))
    await settle()
    pieceCalls()[0]!.deliver(ok())
    await settle()
    // Piece 1 plays on that same element, after both fetches.
    expect(audios).toHaveLength(1)
    expect(audios[0]!.played).toEqual(['blob:1'])
  })

  it('a stop before piece 1 lands pauses the unlocked element', async () => {
    render(<TtsButton content="Quiet now." />)
    fireEvent.click(screen.getByTitle('Play DM Voice'))
    expect(audios[0]!.unlocks).toBe(1)
    fireEvent.click(screen.getByTitle('Play DM Voice'))
    expect(audios[0]!.pause).toHaveBeenCalled()
    await settle()
    expect(audios[0]!.played).toEqual([])
  })
})
