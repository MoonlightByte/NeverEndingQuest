// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useDialogs, useSession, useWorld } from '../../stores'

vi.mock('../../services/socket', () => ({ emitC: vi.fn() }))
vi.mock('../settings/SettingsMenu', () => ({ SettingsMenu: () => null }))
const uiModeMock = vi.hoisted(() => ({ mode: 'disconnected' }))
vi.mock('../../modes/useUiMode', () => ({ useUiMode: () => ({ mode: uiModeMock.mode }) }))

import { emitC } from '../../services/socket'
import { HeaderBar } from './HeaderBar'
import { PlayAllowanceBars } from './PlayAllowanceBars'
import { useAllowance } from '../../stores/allowance'

const initialSession = useSession.getState()
const initialWorld = useWorld.getState()

beforeEach(() => {
  useSession.setState(initialSession, true)
  useWorld.setState(initialWorld, true)
  useDialogs.setState({ actionResult: null })
  uiModeMock.mode = 'disconnected'
  localStorage.clear()
  vi.clearAllMocks()
  vi.spyOn(window, 'confirm').mockReturnValue(true)
  vi.spyOn(window, 'close').mockImplementation(() => undefined)
})

afterEach(cleanup)

describe('the free-play bars (#2577)', () => {
  it.each([
    [0.79, 30, 'plenty', 'Today: about 30 minutes of play left'],
    [0.8, 12.4, 'low', 'Today: about 12 minutes of play left'],
    [0.949, 1, 'low', 'Today: about 1 minute of play left'],
    [0.96, 0, 'last', 'Today: less than a minute of play left'],
    [0.96, null, 'last', 'Today: 96% of your free play used'],
    [1, 0, 'last', 'Today: 100% of your free play used'],
  ])('at %s of the day with %s minutes left', (used_fraction, minutes_left_estimate, level, words) => {
    const week = { used_fraction: 0.2, minutes_left_estimate: 90, resets_at: null }
    useAllowance.setState({ value: { limited: true, state: 'ok', day: { used_fraction, minutes_left_estimate, resets_at: null }, week } as never })
    render(<PlayAllowanceBars />)
    const bar = screen.getByRole('progressbar', { name: words })
    expect(bar.parentElement?.dataset.level).toBe(level)
    expect(screen.getByRole('progressbar', { name: 'This week: about 90 minutes of play left' }).parentElement?.dataset.level).toBe('plenty')
    useAllowance.getState().clear()
  })
})

describe('startup parity', () => {
  it('uses the announced caption without changing the reset action', () => {
    useSession.setState({ connected: true, mode: 'starting', startupStatus: 'failed', restartButtonLabel: 'Restart this adventure' })
    uiModeMock.mode = 'starting'
    render(<HeaderBar />)
    fireEvent.click(screen.getByRole('button', { name: 'Restart this adventure' }))
    expect(useDialogs.getState().open).toBe('reset')
    useDialogs.setState({ open: null })
  })

  it.each(['in_progress', 'failed'] as const)('keeps recovery lifecycle actions available during %s startup', (startupStatus) => {
    useSession.setState({ connected: true, mode: 'starting', startupStatus })
    uiModeMock.mode = 'starting'
    render(<HeaderBar />)
    for (const name of ['Save', 'Load', 'Reset']) expect((screen.getByRole('button', { name }) as HTMLButtonElement).disabled).toBe(false)
    fireEvent.click(screen.getByRole('button', { name: 'Load' }))
    expect(useDialogs.getState().open).toBe('load')
  })
  it('keeps the loading label but disables Start Game while disconnected', () => {
    render(<HeaderBar />)

    expect(screen.getByText('Loading location...')).toBeTruthy()
    expect((screen.getByRole('button', { name: 'Start Game' }) as HTMLButtonElement).disabled).toBe(true)
    fireEvent.click(screen.getByRole('button', { name: 'Start Game' }))
    expect(emitC).not.toHaveBeenCalledWith('start_game', undefined)
  })

  it('offers Continue only for a returning game and retires the hint on start', () => {
    useSession.setState({ connected: true, resumeGame: true, missingTranscript: true })
    render(<HeaderBar />)
    expect(screen.getByText(/Choose Continue/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(screen.queryByText(/Choose Continue/)).toBeNull()
  })

  it.skipIf((import.meta.env.VITE_EDITION ?? 'local') !== 'local')('explains the companion switch on desktop', () => {
    useDialogs.setState(s => ({ settings: { ...s.settings, companionVoicesEnabled: true } }))
    render(<HeaderBar />)
    expect(screen.getByRole('combobox', { name: 'Separate companion replies' })).toBeTruthy()
    expect(screen.getByText('Companions prepare their own replies. Turning this off uses fewer AI requests.')).toBeTruthy()
    useDialogs.setState(s => ({ settings: { ...s.settings, companionVoicesEnabled: null } }))
  })

  it('uses New Game for a connected first-run player', () => {
    useSession.getState().setConnected(true)
    render(<HeaderBar />)

    expect((screen.getByRole('button', { name: 'New Game' }) as HTMLButtonElement).disabled).toBe(false)
  })

  it('uses Start Game after the player has previously started a campaign', () => {
    localStorage.setItem('neq_hasPlayed', 'true')
    useSession.getState().setConnected(true)
    render(<HeaderBar />)

    expect((screen.getByRole('button', { name: 'Start Game' }) as HTMLButtonElement).disabled).toBe(false)
  })

  it('uses the legacy Starting label and disables the button during handoff', () => {
    useSession.setState({ connected: true, mode: 'starting' })
    render(<HeaderBar />)

    expect((screen.getByRole('button', { name: 'Starting...' }) as HTMLButtonElement).disabled).toBe(true)
  })

  it('hides blank location fields only during a live start', () => {
    useSession.setState({ connected: true, mode: 'starting', startupStatus: 'in_progress' })
    useWorld.setState({ location: { currentLocation: 'Unknown', currentArea: 'Unknown', currentLocationId: '', currentAreaId: '', time: '', day: '', month: '', year: '' } })
    render(<HeaderBar />)
    expect(screen.queryByText('Unknown (Unknown)')).toBeNull()
    expect(screen.queryByText('Time Unknown')).toBeNull()
    expect(screen.getByText('Getting your adventure ready…')).toBeTruthy()
  })

  it('shows no invented place while a new game stands nowhere yet', () => {
    useWorld.setState({ location: { currentLocation: '', currentArea: '', currentLocationId: '', currentAreaId: '', time: '', day: '', month: '', year: '' } as never })
    render(<HeaderBar />)

    expect(screen.getByText('Location Unknown')).toBeTruthy()
    expect(screen.queryByText('()')).toBeNull()
    expect(screen.queryByText('Time Unknown')).toBeNull()
  })

  it('shows the legacy terminal location fallback after hydration fails', () => {
    useWorld.setState({ location: null, locationError: 'unavailable' })
    render(<HeaderBar />)

    expect(screen.getByText('Location Unknown')).toBeTruthy()
  })

  it('shows the legacy time fallback for an incomplete location payload', () => {
    useWorld.setState({
      location: {
        currentLocation: 'Mosswatch Gate',
        currentArea: 'Emerald March',
        currentLocationId: 'MG01',
        currentAreaId: 'EM001',
        time: '',
        day: 3,
        month: 'Springmonth',
        year: 1492,
      },
    })
    render(<HeaderBar />)

    // #2067: the ids leave the visible line and sit in its title.
    expect(screen.getByText('Time Unknown').getAttribute('title')).toBe('EM001:MG01')
  })

  it('keeps Load, Reset and Save enabled throughout a retry', () => {
    useSession.setState({ connected: true, mode: 'play', startupStatus: 'ready', isProcessing: true,
      statusMessage: 'Trying again. Please wait.', wait: {
        kind: 'provider_call', taskId: 'T067', purpose: 'turn', provider: 'openai', providerName: 'OpenAI',
        attempt: 2, maxAttempts: 3, phase: 'working', elapsedMs: 3000, retryInMs: null,
        lastActivityMs: 100, retryingTurn: true,
      } })
    render(<HeaderBar />)
    for (const name of ['Save', 'Load', 'Reset']) {
      expect((screen.getByRole('button', { name }) as HTMLButtonElement).disabled).toBe(false)
    }
  })

  it('locks save, load, and reset while a confirmed campaign reset is pending', () => {
    uiModeMock.mode = 'play'
    useSession.setState({ connected: true, mode: 'play' })
    useDialogs.setState({ actionResult: { kind: 'reset', message: 'Reset pending' } })
    render(<HeaderBar />)

    for (const name of ['Save', 'Load', 'Reset']) {
      expect((screen.getByRole('button', { name }) as HTMLButtonElement).disabled).toBe(true)
    }
  })
})

describe('exit behavior', () => {
  it('does not queue user_exit while disconnected', () => {
    render(<HeaderBar />)
    fireEvent.click(screen.getByRole('button', { name: /Exit/ }))
    expect(emitC).not.toHaveBeenCalledWith('user_exit', undefined)
    expect(useDialogs.getState().actionResult?.kind).toBe('exit')
  })

  it('notifies the server when connected', () => {
    useSession.getState().setConnected(true)
    render(<HeaderBar />)
    fireEvent.click(screen.getByRole('button', { name: /Exit/ }))
    expect(emitC).toHaveBeenCalledWith('user_exit', undefined)
    expect(useSession.getState().isProcessing).toBe(false)
    expect(useDialogs.getState().actionResult).toEqual({
      kind: 'exit',
      message: 'You can now safely close this browser tab.',
    })
  })
})
