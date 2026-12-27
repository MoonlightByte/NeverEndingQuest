// @vitest-environment jsdom
/**
 * Component logic tests for the game log group (plan Task 4.4b).
 * services/socket is mocked -- no socket connection is made.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { StrictMode } from 'react'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { useDialogs, useLog, useSession, useSettings, useWorld } from '../../stores'
import { PhoneContext, usePhoneLayout } from '../mobile/phoneContext'
import { emitC } from '../../services/socket'
import { GameLog } from './GameLog'
import { MessageCard } from './MessageCard'
import { InputBar } from './InputBar'
import { useInputSuggestion } from '../../stores/inputSuggestion'
import { useUnsentLine } from '../../stores/unsentLine'
import { useAllowance } from '../../stores/allowance'
import { heroes } from '../../services/heroes'
import { DiceStrip, rollDie } from './DiceStrip'
import { TtsButton } from './TtsButton'
import { GenerateImageButton, IMAGE_LATE_MESSAGE, IMAGE_WAIT_MS } from './GenerateImageButton'
import { useSceneImages } from '../../stores/sceneImages'

vi.mock('../../services/socket', () => ({ emitC: vi.fn() }))

const initialWorld = useWorld.getState()
const initialLog = useLog.getState()
const initialSession = useSession.getState()
const initialSettings = useSettings.getState()
const initialSceneImages = useSceneImages.getState()

beforeEach(() => {
  sessionStorage.clear()
  useWorld.setState(initialWorld, true)
  useLog.setState(initialLog, true)
  useSession.setState(initialSession, true)
  useSettings.setState(initialSettings, true)
  useSceneImages.setState(initialSceneImages, true)
  useDialogs.setState({ actionResult: null })
  vi.clearAllMocks()
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('MessageCard', () => {
  it('sends only the live surrender button id, never a line of player input', () => {
    const offer = { type: 'system', content: 'Surrender and leave this fight?', opening_action: true,
      message_id: 'this-read', yield_button: 'Surrender' } as const
    const { rerender } = render(<MessageCard message={offer} />)
    fireEvent.click(screen.getByRole('button', { name: 'Surrender' }))
    expect(emitC).toHaveBeenCalledExactlyOnceWith('confirm_hero_yield', { id: 'this-read' })
    rerender(<MessageCard message={{ ...offer, opening_action: false }} />)
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('renders narration with the DM header treatment and per-message controls', () => {
    const { container } = render(
      <MessageCard message={{ type: 'narration', content: 'A cold wind rises.' }} />,
    )
    expect(screen.getByText('Dungeon Master')).toBeTruthy()
    expect(screen.getByText('A cold wind rises.')).toBeTruthy()
    expect(screen.getByTitle('Play DM Voice')).toBeTruthy()
    expect(screen.getByText('Generate Image')).toBeTruthy()
    expect(container.querySelector('[data-message-type="narration"]')).not.toBeNull()
  })

  it('renders user input in the legacy left-aligned flow', () => {
    const { container } = render(
      <MessageCard message={{ type: 'user-input', content: 'I draw my sword.' }} />,
    )
    const card = container.querySelector('[data-message-type="user-input"]')
    expect(card).not.toBeNull()
    expect(card!.className).not.toContain('flex-row-reverse')
    expect(screen.getByText('I draw my sword.')).toBeTruthy()
  })

  it('labels only a typed completed check, keeping the arithmetic visible', () => {
    const content = 'Rowan Survival check: 19'
    const view = render(<MessageCard message={{ type: 'system', content }} />)
    expect(screen.queryByText(/No need to roll again/)).toBeNull()
    view.rerender(<MessageCard message={{ type: 'system', content, completed_check: 'Survival check' }} />)
    expect(screen.getByText('Survival check complete. No need to roll again.')).toBeTruthy()
    expect(screen.getByText(content)).toBeTruthy()
  })

  it('styles error messages as centered system cards', () => {
    const { container } = render(
      <MessageCard message={{ type: 'error', content: 'Something failed.' }} />,
    )
    expect(container.querySelector('[data-message-type="error"]')).not.toBeNull()
    expect(screen.getByText('Something failed.')).toBeTruthy()
  })
})

describe('GameLog', () => {
  it('waits for initiative and hides both phone resume dividers during a defeat pause', () => {
    function PhoneLog() {
      const phone = usePhoneLayout()
      return <PhoneContext.Provider value={{ ...phone, active: true }}><GameLog /></PhoneContext.Provider>
    }
    const cached = { type: 'system' as const, content: 'Earlier notice' }
    useLog.getState().replaceAll([cached])
    render(<PhoneLog />)
    expect(screen.queryByText('Your tale resumes')).toBeNull()
    act(() => useWorld.getState().setInitiative({ revision: 1, active: true, combatants: [], party_defeated: true }))
    expect(screen.getByText(cached.content)).toBeTruthy()
    expect(screen.queryByText('Your tale resumes')).toBeNull()
    act(() => useLog.getState().append({ type: 'system', content: 'Later notice' }))
    expect(screen.queryByText('Your tale resumes')).toBeNull()
    act(() => useWorld.getState().setInitiative({ revision: 2, active: false, combatants: [] }))
    expect(screen.getByText('Your tale resumes')).toBeTruthy()
  })

  it('keeps the legacy output area blank before transport hydration', () => {
    render(<GameLog />)

    expect(screen.getByRole('log').textContent).toBe('')
  })

  it('renders log store messages and attaches generated images to the matching narration', () => {
    useLog.getState().append({ type: 'narration', content: 'The dragon roars.' })
    useLog.getState().append({ type: 'user-input', content: 'I run.' })
    useLog.getState().addImage({ image_url: '/media/scene1.jpg', prompt: 'The dragon roars.' })
    const { container } = render(<GameLog />)
    expect(screen.getByText('The dragon roars.')).toBeTruthy()
    expect(screen.getByText('I run.')).toBeTruthy()
    const img = container.querySelector('img[alt^="Generated scene:"]')
    expect(img).not.toBeNull()
    expect(img!.getAttribute('src')).toBe('/media/scene1.jpg')
    expect(img!.closest('[data-message-type="narration"]')).not.toBeNull()
  })

  it('renders unmatched images at the end of the log', () => {
    useLog.getState().append({ type: 'narration', content: 'A quiet village.' })
    useLog.getState().addImage({ image_url: '/media/orphan.jpg', prompt: 'different prompt' })
    const { container } = render(<GameLog />)
    const img = container.querySelector('img[alt^="Generated scene:"]')
    expect(img).not.toBeNull()
    expect(img!.getAttribute('src')).toBe('/media/orphan.jpg')
    expect(img!.closest('[data-message-type="narration"]')).toBeNull()
  })

  it('uses a stable source ID instead of attaching to newer duplicate narration text', () => {
    useLog.getState().append({ type: 'narration', content: 'The same omen appears.', message_id: 'older' })
    useLog.getState().append({ type: 'narration', content: 'The same omen appears.', message_id: 'newer' })
    useLog.getState().addImage({ image_url: '/media/older.jpg', prompt: 'The same omen appears.', source_message_id: 'older', request_id: 'image-older' })
    const { container } = render(<GameLog />)
    const cards = container.querySelectorAll('[data-message-type="narration"]')
    expect(cards).toHaveLength(2)
    expect(cards[0]?.querySelector('img[alt^="Generated scene:"]')?.getAttribute('src')).toBe('/media/older.jpg')
    expect(cards[1]?.querySelector('img[alt^="Generated scene:"]')).toBeNull()
  })
})

describe('GameLog when the keyboard opens (#2577)', () => {
  it('keeps the newest words in view at the end, and never moves a player who reads further up', () => {
    let resized = () => {}
    vi.stubGlobal('ResizeObserver', class {
      constructor(run: () => void) { resized = run }
      observe() {} disconnect() {} unobserve() {}
    })
    useLog.setState({ messages: [{ type: 'narration', content: 'Three cold forges wait.' }] })
    const height = vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600)
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockReturnValue(900)
    const to = (pixels: number) => { height.mockReturnValue(pixels); resized() }
    render(<GameLog />)
    const log = screen.getByRole('log')
    const read = (top: number) => { log.scrollTop = top; fireEvent.scroll(log) }

    read(300)
    to(260)
    expect(log.scrollTop).toBe(900) // a browser stops at the end
    height.mockReturnValue(200) // it shrinks in two steps: the scroll of the first one is told after the second
    read(640)
    to(200)
    expect(log.scrollTop).toBe(900)
    read(300)
    to(600) // the keyboard closes
    expect(log.scrollTop).toBe(300)
    to(0) // another page of the phone, and back
    to(600)
    expect(log.scrollTop).toBe(300)
    read(100)
    to(260)
    expect(log.scrollTop).toBe(100)
    vi.restoreAllMocks()
  })
})

describe('InputBar', () => {
  it.each([true, false])('retires the returned-line alert when the draft is cleared (stale=%s)', (stale) => {
    useSession.getState().setConnected(true)
    useSession.getState().gameStarted('ready')
    render(<InputBar />)
    const input = screen.getByLabelText('Player input') as HTMLInputElement
    act(() => useUnsentLine.getState().report('Wait', stale))
    expect(input.value).toBe('Wait')
    expect(screen.getByRole('alert')).toBeTruthy()
    fireEvent.change(input, { target: { value: '  ' } })
    expect(screen.queryByRole('alert')).toBeNull()
    fireEvent.change(input, { target: { value: 'Wait' } })
    expect(screen.queryByRole('alert')).toBeNull()
    expect(emitC).not.toHaveBeenCalled()
  })

  it('asks for Send only while Send can be pressed', () => {
    useSession.getState().setConnected(true)
    useSession.getState().gameStarted('ready')
    render(<InputBar />)
    const input = screen.getByLabelText('Player input') as HTMLInputElement
    const send = screen.getByText('Send') as HTMLButtonElement
    const busy = (is_processing: boolean) => act(() => useSession.getState().setStatus({ message: '', is_processing }))
    const asks = () => screen.queryByText(/press Send to try again/) !== null
    act(() => useInputSuggestion.getState().offer('I light the third forge', 'lost_words'))
    for (const grey of [false, true, false]) {
      busy(grey)
      expect(input.value).toBe('I light the third forge')
      expect([send.disabled, asks()]).toEqual([grey, !grey])
    }
    fireEvent.change(input, { target: { value: '' } })
    act(() => useUnsentLine.getState().report('I ask the smith'))
    expect(asks()).toBe(true)
    busy(true)
    expect(asks()).toBe(false)
    expect(screen.getByRole('alert').textContent).toBe('Not sent: the connection to the game dropped. Your line is back in the box.')
  })

  describe('words the game gave back', () => {
    const line = 'I light the third forge'
    const box = () => screen.getByLabelText('Player input') as HTMLInputElement
    const hint = () => screen.queryByText('Your last action is back here; press Send to try again.') !== null
    const enter = (server = 'one') => {
      useSession.getState().bindInputServer(server, false)
      useSession.getState().setConnected(true)
      useSession.getState().gameStarted('ready')
      render(<InputBar />)
    }
    const again = (server?: string) => { cleanup(); enter(server) }
    const offer = () => act(() => useInputSuggestion.getState().offer(line, 'lost_words'))

    it.each([
      ['a turn given up', () => useInputSuggestion.getState().offer(line, 'lost_words'), true],
      ['a lost connection', () => useUnsentLine.getState().report(line), false],
      ['free play used up', () => useAllowance.setState({ refused: { input: line } }), false],
    ])('are in the box again after a way out: %s', (_name, giveBack, says) => {
      enter()
      act(giveBack)
      again()
      expect([box().value, hint()]).toEqual([line, says])
      expect(emitC).not.toHaveBeenCalled()
      // An edited line stays too; it is no longer the last action.
      fireEvent.change(box(), { target: { value: `${line} again` } })
      again()
      expect([box().value, hint()]).toEqual([`${line} again`, false])
    })

    it.each([
      ['sent', () => fireEvent.click(screen.getByText('Send'))],
      ['cleared', () => fireEvent.change(box(), { target: { value: '' } })],
      ['left behind by a Load, a Reset or a new game', () => act(() => useInputSuggestion.getState().forget())],
    ])('are gone once they are %s', (_name, end) => {
      enter()
      offer()
      end()
      again()
      expect(box().value).toBe('')
    })

    it('never go into the box of another hero', () => {
      const binding = vi.spyOn(heroes, 'binding').mockReturnValue({ active: 'mara', generation: 1 })
      enter()
      offer()
      binding.mockReturnValue({ active: 'oda', generation: 2 })
      again()
      expect(box().value).toBe('')
      binding.mockReturnValue({ active: 'mara', generation: 3 })
      cleanup()
      useSession.setState({ connected: false })
      render(<InputBar />)
      expect(box().value).toBe('')
      act(() => useSession.getState().setConnected(true))
      expect(box().value).toBe(line)
      binding.mockRestore()
    })

    it('belong to the server where the page is told no hero: never into another game at the same address', () => {
      enter('one')
      offer()
      again('two')
      expect([box().value, hint()]).toEqual(['', false])
      again('one')
      expect([box().value, hint()]).toEqual([line, true])
      // Not read before the page knows whose game this is.
      cleanup()
      useSession.setState({ inputServerInstance: undefined })
      render(<InputBar />)
      expect(box().value).toBe('')
      act(() => useSession.getState().bindInputServer('one', false))
      expect(box().value).toBe(line)
      // Another server on the same page takes nothing over.
      act(() => useSession.getState().bindInputServer('two', false))
      fireEvent.change(box(), { target: { value: `${line} again` } })
      again('two')
      expect(box().value).toBe('')
    })

    it('stay over a restart of a local game with its one hero', () => {
      const managed = vi.spyOn(heroes, 'managed').mockReturnValue(true)
      enter('one')
      offer()
      again('two')
      expect([box().value, hint()]).toEqual([line, true])
      managed.mockRestore()
    })

    it('leave words of the player\'s own alone: only what the game gave back is kept', () => {
      enter()
      fireEvent.change(box(), { target: { value: 'I think it over' } })
      act(() => useInputSuggestion.getState().offer('ignored', 'lost_words'))
      again()
      expect(box().value).toBe('')
    })
  })

  it('shows Send on the phone and keeps its short prompt', () => {
    function PhoneInput() {
      const phone = usePhoneLayout()
      return <PhoneContext.Provider value={{ ...phone, active: true }}><InputBar /></PhoneContext.Provider>
    }
    render(<PhoneInput />)
    expect(screen.getByRole('button', { name: 'Send' }).textContent).toBe('Send')
    expect(screen.getByPlaceholderText('What do you do?')).toBeTruthy()

    // While the hero is made there is nothing to do yet: the guide asks (#2577).
    act(() => useSession.setState({ mode: 'starting', startupStatus: 'in_progress' }))
    expect(screen.queryByPlaceholderText('What do you do?')).toBeNull()
    expect(screen.getByPlaceholderText('Type your answer...')).toBeTruthy()
    act(() => useWorld.setState({ location: { currentLocation: 'Cold Forge', currentArea: 'Three Forges', currentLocationId: 'A01', currentAreaId: 'TF001', time: '', day: '', month: '', year: '' } as never }))
    expect(screen.getByPlaceholderText('What do you do?')).toBeTruthy()
  })

  it('asks for an answer on the desktop too while the hero is made', () => {
    act(() => useSession.setState({ mode: 'starting', startupStatus: 'in_progress' }))
    render(<InputBar />)
    expect(screen.getByPlaceholderText('Type your answer...')).toBeTruthy()
    act(() => useWorld.setState({ location: { currentLocation: 'Cold Forge', currentArea: 'Three Forges', currentLocationId: 'A01', currentAreaId: 'TF001', time: '', day: '', month: '', year: '' } as never }))
    expect(screen.getByPlaceholderText('Enter your command...')).toBeTruthy()
  })

  it('emits user_input with the trimmed draft and clears the field', () => {
    useSession.getState().setConnected(true)
    useSession.getState().gameStarted('ready')
    render(<InputBar />)
    const input = screen.getByPlaceholderText('What do you say or do?') as HTMLInputElement
    fireEvent.change(input, { target: { value: '  look around  ' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(emitC).toHaveBeenCalledWith('user_input', { input: 'look around' })
    expect(input.value).toBe('')
  })

  it('keeps a live retry visible on the phone after backoff has ended', () => {
    function PhoneRetry() {
      const phone = usePhoneLayout()
      return <PhoneContext.Provider value={{ ...phone, active: true }}><InputBar /></PhoneContext.Provider>
    }
    useSession.setState({ connected: true, mode: 'play', startupStatus: 'ready' })
    useSession.getState().setStatus({ message: 'Trying again. Please wait.', is_processing: true, wait: {
      kind: 'provider_call', taskId: 'T067', purpose: 'turn', provider: 'openai', providerName: 'OpenAI',
      attempt: 2, maxAttempts: 3, phase: 'working', elapsedMs: 3000, retryInMs: null,
      lastActivityMs: 100, retryingTurn: true,
    } })
    render(<PhoneRetry />)
    expect(screen.getAllByText('Trying again. Please wait.')).toHaveLength(1)
    act(() => useSession.getState().setStatus({ message: '', is_processing: false }))
    expect(screen.queryByText('Trying again. Please wait.')).toBeNull()
  })

  it('does not emit when the draft is empty', () => {
    render(<InputBar />)
    fireEvent.click(screen.getByText('Send'))
    expect(emitC).not.toHaveBeenCalled()
  })

  it('locks while processing and shows the status ticker text', () => {
    useSession.getState().setStatus({ message: 'The DM is thinking...', is_processing: true })
    render(<InputBar />)
    const input = screen.getByLabelText('Player input') as HTMLInputElement
    expect(input.disabled).toBe(true)
    expect((screen.getByText('Send') as HTMLButtonElement).disabled).toBe(true)
    expect(screen.getByRole('status').textContent).toContain('The DM is thinking...')
    expect(input.placeholder).toBe('Enter your command...')
  })

  it('stays visible but locked during the startup handoff', () => {
    useSession.getState().setConnected(true)
    useSession.getState().startRequested()
    render(<InputBar />)

    expect((screen.getByPlaceholderText('Enter your command...') as HTMLInputElement).disabled).toBe(true)
    expect((screen.getByText('Send') as HTMLButtonElement).disabled).toBe(true)
  })

  it('accepts startup-wizard input after the server settles the prompt', () => {
    useSession.getState().setConnected(true)
    useSession.getState().startRequested()
    useSession.getState().setStartup('in_progress', 'Choose your character')
    render(<InputBar />)
    const input = screen.getByLabelText('Player input') as HTMLInputElement
    expect(input.disabled).toBe(true)

    act(() => useSession.getState().setStatus({ message: 'Ready', is_processing: false }))
    expect(input.disabled).toBe(false)
    fireEvent.change(input, { target: { value: 'Arden Vale' } })
    fireEvent.click(screen.getByText('Send'))
    expect(emitC).toHaveBeenCalledWith('user_input', { input: 'Arden Vale' })
  })

  it('matches the legacy visual unlock but rejects commands when startup fails', () => {
    useSession.setState({ connected: true, mode: 'starting', startupStatus: 'failed' })
    render(<InputBar />)

    const input = screen.getByPlaceholderText('Enter your command...') as HTMLInputElement
    expect(input.disabled).toBe(false)
    expect((screen.getByText('Send') as HTMLButtonElement).disabled).toBe(false)
    fireEvent.change(input, { target: { value: 'do not queue this' } })
    fireEvent.click(screen.getByText('Send'))
    expect(emitC).not.toHaveBeenCalled()
    expect(input.value).toBe('do not queue this')
  })

  it('locks while a confirmed campaign reset is pending', () => {
    useSession.getState().setConnected(true)
    useSession.getState().gameStarted('ready')
    useDialogs.setState({ actionResult: { kind: 'reset', message: 'Reset pending' } })
    render(<InputBar />)

    expect((screen.getByPlaceholderText('What do you say or do?') as HTMLInputElement).disabled).toBe(true)
    expect((screen.getByText('Send') as HTMLButtonElement).disabled).toBe(true)
  })

  it('locks after exit without replacing the play placeholder', () => {
    useSession.getState().setConnected(true)
    useSession.getState().gameStarted('ready')
    useDialogs.setState({ actionResult: { kind: 'exit', message: 'You can now safely close this browser tab.' } })
    render(<InputBar />)

    expect((screen.getByPlaceholderText('What do you say or do?') as HTMLInputElement).disabled).toBe(true)
    expect((screen.getByText('Send') as HTMLButtonElement).disabled).toBe(true)
  })
})

describe('DiceStrip', () => {
  it('rollDie stays within 1..sides for every die', () => {
    for (const sides of [20, 12, 10, 8, 6, 4]) {
      for (let i = 0; i < 200; i++) {
        const result = rollDie(sides)
        expect(result).toBeGreaterThanOrEqual(1)
        expect(result).toBeLessThanOrEqual(sides)
      }
    }
  })

  it('shows d20 results and damage totals, and clears them', () => {
    render(<DiceStrip />)
    fireEvent.click(screen.getByTitle('Roll D20'))
    fireEvent.click(screen.getByTitle('Roll D6'))
    fireEvent.click(screen.getByTitle('Roll D6'))
    const results = screen.getByTestId('dice-results')
    expect(results.textContent).toMatch(/d20: \d+/)
    expect(results.textContent).toMatch(/d6: \d+, d6: \d+/)
    expect(results.textContent).toMatch(/Total: \d+/)
    fireEvent.click(screen.getByTitle('Clear results'))
    expect(screen.queryByTestId('dice-results')).toBeNull()
  })
})

describe('TtsButton', () => {
  it('explains how to enable DM Voice when the feature is disabled', () => {
    useSettings.setState({ ttsEnabled: false })
    render(<TtsButton content="hello" />)
    fireEvent.click(screen.getByTitle('Play DM Voice'))
    expect(useLog.getState().messages.at(-1)?.content).toMatch(/Enable "DM Voice"/)
  })

  it('speaks on click and stops on the second click', () => {
    const speak = vi.fn()
    const cancel = vi.fn()
    class FakeUtterance {
      text: string
      onend: (() => void) | null = null
      onerror: (() => void) | null = null
      constructor(text: string) {
        this.text = text
      }
    }
    useSettings.setState({ ttsEnabled: true, engine: 'browser' })
    vi.stubGlobal('speechSynthesis', { speak, cancel, getVoices: () => [] })
    vi.stubGlobal('SpeechSynthesisUtterance', FakeUtterance)
    render(<TtsButton content="A cold wind rises." />)
    fireEvent.click(screen.getByTitle('Play DM Voice'))
    expect(speak).toHaveBeenCalledTimes(1)
    expect((speak.mock.calls[0]![0] as FakeUtterance).text).toBe('A cold wind rises.')
    fireEvent.click(screen.getByTitle('Stop playback'))
    expect(cancel).toHaveBeenCalled()
    expect(screen.getByTitle('Play DM Voice')).toBeTruthy()
  })

  it('does not let a stale playback callback clear the newer playback owner', () => {
    const utterances: FakeUtterance[] = []
    class FakeUtterance {
      onend: (() => void) | null = null
      onerror: (() => void) | null = null
      text: string
      constructor(text: string) { this.text = text; utterances.push(this) }
    }
    useSettings.setState({ ttsEnabled: true, engine: 'browser' })
    vi.stubGlobal('speechSynthesis', { speak: vi.fn(), cancel: vi.fn(), getVoices: () => [] })
    vi.stubGlobal('SpeechSynthesisUtterance', FakeUtterance)
    render(<><TtsButton content="first" /><TtsButton content="second" /></>)
    const playButtons = screen.getAllByTitle('Play DM Voice')
    fireEvent.click(playButtons[0]!)
    fireEvent.click(playButtons[1]!)
    expect(screen.getAllByTitle('Stop playback')).toHaveLength(1)
    act(() => utterances[0]?.onend?.())
    expect(screen.getAllByTitle('Stop playback')).toHaveLength(1)
    act(() => utterances[1]?.onend?.())
    expect(screen.queryByTitle('Stop playback')).toBeNull()
  })

  it('returns to idle after playback completes under React StrictMode', () => {
    let utterance: FakeUtterance | null = null
    class FakeUtterance {
      onend: (() => void) | null = null
      onerror: (() => void) | null = null
      text: string
      constructor(text: string) { this.text = text; utterance = this }
    }
    useSettings.setState({ ttsEnabled: true, engine: 'browser' })
    vi.stubGlobal('speechSynthesis', { speak: vi.fn(), cancel: vi.fn(), getVoices: () => [] })
    vi.stubGlobal('SpeechSynthesisUtterance', FakeUtterance)

    render(<StrictMode><TtsButton content="A strict tale." /></StrictMode>)
    fireEvent.click(screen.getByTitle('Play DM Voice'))
    expect(screen.getByTitle('Stop playback')).toBeTruthy()
    act(() => utterance?.onend?.())
    expect(screen.getByTitle('Play DM Voice')).toBeTruthy()
  })

  it('stops active playback when DM Voice is disabled', () => {
    const cancel = vi.fn()
    class FakeUtterance {
      onend: (() => void) | null = null
      onerror: (() => void) | null = null
      text: string
      constructor(text: string) { this.text = text }
    }
    useSettings.setState({ ttsEnabled: true, engine: 'browser' })
    vi.stubGlobal('speechSynthesis', { speak: vi.fn(), cancel, getVoices: () => [] })
    vi.stubGlobal('SpeechSynthesisUtterance', FakeUtterance)
    render(<TtsButton content="Silence falls." />)

    fireEvent.click(screen.getByTitle('Play DM Voice'))
    act(() => useSettings.getState().setTtsEnabled(false))

    expect(cancel).toHaveBeenCalled()
    expect(screen.getByTitle('Play DM Voice')).toBeTruthy()
  })
})

describe('GenerateImageButton', () => {
  it('emits generate_image with the message content and clears pending when the image arrives', () => {
    vi.mocked(emitC).mockReturnValue('image-request-1')
    render(<GenerateImageButton content="The dragon roars." />)
    fireEvent.click(screen.getByText('Generate Image'))
    expect(emitC).toHaveBeenCalledWith('generate_image', {
      prompt: 'The dragon roars.',
      source_message_id: undefined,
      layout: 'desktop',
    })
    expect((screen.getByText('Generating...') as HTMLButtonElement).disabled).toBe(true)
    act(() => {
      useLog.getState().addImage({ image_url: '/media/x.jpg', prompt: 'The dragon roars.', request_id: 'image-request-1' })
    })
    expect(screen.getByText('Generate Image')).toBeTruthy()
  })

  it('clears pending only when its correlated image error lands in the log', () => {
    vi.mocked(emitC).mockReturnValue('image-request-2')
    render(<GenerateImageButton content="A quiet village." />)
    fireEvent.click(screen.getByText('Generate Image'))
    expect(screen.getByText('Generating...')).toBeTruthy()
    act(() => {
      useLog.getState().imageFailed({ message: 'Image generation failed.', request_id: 'image-request-2' })
    })
    expect(screen.getByText('Generate Image')).toBeTruthy()
  })

  it('gives up after the page wait with a notice, so the button is never stuck', () => {
    vi.useFakeTimers()
    try {
      vi.mocked(emitC).mockReturnValue('image-request-3')
      render(<GenerateImageButton content="The bridge creaks." />)
      fireEvent.click(screen.getByText('Generate Image'))
      act(() => { vi.advanceTimersByTime(IMAGE_WAIT_MS - 1) })
      expect(screen.getByText('Generating...')).toBeTruthy()
      act(() => { vi.advanceTimersByTime(1) })
      expect(screen.getByText('Generate Image')).toBeTruthy()
      expect(useLog.getState().messages.at(-1)).toMatchObject({ type: 'error', content: IMAGE_LATE_MESSAGE })
    } finally {
      vi.useRealTimers()
    }
  })

  it('is disabled with the server tooltip while scene images are off, and pops the notice once', () => {
    render(<GenerateImageButton content="The bridge creaks." />)
    act(() => {
      useSceneImages.getState().receive({ available: false, reason: 'unsupported', tooltip: 'Scene images are not available on this account.', notify: true, message: 'Scene images are not available. Your OpenAI account does not support image generation.' })
    })
    const button = screen.getByText('Generate Image') as HTMLButtonElement
    expect(button.disabled).toBe(true)
    expect(button.title).toBe('Scene images are not available on this account.')
    fireEvent.click(button)
    expect(emitC).not.toHaveBeenCalled()
    expect(useSceneImages.getState().notice).toBe('Scene images are not available. Your OpenAI account does not support image generation.')
    act(() => { useSceneImages.getState().dismissNotice() })
    act(() => { useSceneImages.getState().receive({ available: false, reason: 'unsupported', tooltip: 'Scene images are not available on this account.' }) })
    expect(useSceneImages.getState().notice).toBeNull()
    act(() => { useSceneImages.getState().receive({ available: true }) })
    expect((screen.getByText('Generate Image') as HTMLButtonElement).disabled).toBe(false)
  })
})
