// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'

const socketMock = vi.hoisted(() => ({
  handlers: new Map<string, (...args: unknown[]) => void>(),
  emit: vi.fn(),
  connected: false,
  timeout() { return this },
  on: vi.fn((event: string, handler: (...args: unknown[]) => void) => {
    socketMock.handlers.set(event, handler)
  }),
  io: vi.fn(),
}))

vi.mock('socket.io-client', () => ({
  io: (...args: unknown[]) => {
    socketMock.io(...args)
    return socketMock
  },
}))

import { createElement } from 'react'
import { act, cleanup, fireEvent, render } from '@testing-library/react'
import { InputBar } from '../components/log/InputBar'
import { ConnectionNotice } from '../components/layout/ConnectionNotice'
import { emitC } from './socket'
import { useDialogs, useLog, useSession, useSettings } from '../stores'
import { useRulesRoll } from '../stores/rulesRoll'
import { useSceneImages } from '../stores/sceneImages'
import { useConnectionNotice } from '../stores/connectionNotices'

const initialSession = useSession.getState()

describe('socket reconnect synchronization', () => {
  beforeEach(() => {
    socketMock.emit.mockClear()
    socketMock.connected = false
    useSession.setState(initialSession, true)
    useDialogs.setState({ moduleOperation: null, actionResult: null })
    useRulesRoll.getState().setPrompt(null)
  })

  it('never buffers a check answer while disconnected and restores the server prompt', () => {
    emitC('submit_check_roll', { id: 'old', faces: [15] })
    expect(socketMock.emit).not.toHaveBeenCalled()
    socketMock.connected = true
    socketMock.handlers.get('connect')?.()
    const prompt = { id: 'current', characterName: 'Hero', label: 'Perception', faces: 1 as const,
      netMode: 'normal', reason: 'Look', submitted: false }
    socketMock.handlers.get('ui_state_snapshot')?.({ revision: 20, game_running: true,
      is_processing: false, status_message: 'Ready', roll_prompt: prompt })
    expect(useRulesRoll.getState().prompt).toEqual(prompt)
    socketMock.handlers.get('ui_state_snapshot')?.({ revision: 19, game_running: true,
      is_processing: false, status_message: 'Ready', roll_prompt: null })
    expect(useRulesRoll.getState().prompt).toEqual(prompt)
    socketMock.connected = false
    socketMock.handlers.get('disconnect')?.()
    expect(useRulesRoll.getState().prompt).toBeNull()
  })

  it('restores a combat prompt on reconnect and ignores an older prompt after a clear', () => {
    socketMock.connected = true
    socketMock.handlers.get('connect')?.()
    const combat = { kind: 'combat', id: 'a', phase: 'attack', purposeLabel: 'to hit', label: 'Sword',
      submitted: false, dice: [{ count: 1, sides: 20 }] }
    socketMock.handlers.get('ui_state_snapshot')?.({ revision: 21, game_running: true,
      is_processing: false, status_message: 'Ready', roll_prompt: null, combat_roll: combat, roll_revision: 8 })
    expect(useRulesRoll.getState().combat).toEqual(combat)
    socketMock.handlers.get('roll_prompt')?.({ prompt: null, roll_revision: 9 })
    socketMock.handlers.get('roll_prompt')?.({ prompt: null, combat_roll: combat, roll_revision: 8 })
    expect(useRulesRoll.getState().combat).toBeNull()
    socketMock.connected = false
    socketMock.handlers.get('disconnect')?.()
  })

  it('holds a tray draft through a card send until a matching refusal or a new prompt', () => {
    socketMock.connected = true
    const fire = socketMock.handlers.get('roll_prompt')!
    socketMock.handlers.get('connected')?.({ server_instance_id: 'tray', capabilities: { roll_generations_and_receipts: true } })
    socketMock.handlers.get('connect')?.()
    const combat = { kind: 'combat', id: 'a', phase: 'attack', purposeLabel: 'to hit',
      submitted: false, dice: [{ count: 1, sides: 20 }] }
    const attack = { prompt: null, combat_roll: combat, roll_revision: 8 }
    fire(attack)
    const read = useRulesRoll.getState
    read().insertTray('A tray line', [{ sides: 20, face: 12 }])
    emitC('submit_check_roll', { id: 'a', faces: null })
    const submission = socketMock.emit.mock.calls.at(-1)![1].submission
    expect(submission).toBeTruthy()
    fire({ ...attack, refused_submission: 'stale' })
    expect(read().trayHeld).toBe(true)
    fire({ ...attack, refused_submission: submission })
    expect(read().trayHeld).toBe(false)
    expect(read().trayDraft?.text).toBe('A tray line')
    emitC('submit_check_roll', { id: 'a', faces: null })
    fire({ prompt: null, combat_roll: { ...combat, id: 'b', phase: 'damage' }, roll_revision: 10 })
    expect(read().trayDraft).toBeNull()
    socketMock.connected = false
    socketMock.handlers.get('disconnect')?.()
  })

  it('allows Socket.IO to fall back to HTTP polling when WebSocket is unavailable', () => {
    expect(socketMock.io).toHaveBeenCalledWith({ auth: { hero_bindings: true } })
  })
  it('queues authoritative hydration behind in-flight reads when startup becomes ready', () => {
    socketMock.connected = true
    socketMock.handlers.get('connect')?.()
    socketMock.emit.mockClear()
    socketMock.handlers.get('startup_status')?.({ status: 'ready', phase: 'complete', startupAttemptId: 'attempt-ready' })
    expect(useSession.getState()).toMatchObject({ startupStatus: 'ready', mode: 'play', inputAuthorized: true })
    // Connect already requested these resources. Ready must coalesce with those
    // reads, then issue a fresh read as each pre-ready response arrives.
    expect(socketMock.emit).not.toHaveBeenCalled()
    socketMock.handlers.get('location_data_response')?.({ data: null, error: 'not ready' })
    socketMock.handlers.get('party_data_response')?.({ members: [], error: 'not ready' })
    socketMock.handlers.get('player_data_response')?.({ dataType: 'stats', data: null, error: 'not ready' })
    socketMock.handlers.get('map_data_response')?.({ data: null, error: 'not ready' })
    const events = socketMock.emit.mock.calls.map(([event]) => event)
    expect(events).toContain('request_location_data')
    expect(events).toContain('request_party_data')
    expect(events).toContain('request_player_data')
    expect(events).toContain('request_map_data')
  })

  it('re-requests all volatile world state after every connection', () => {
    const connect = socketMock.handlers.get('connect')
    expect(connect).toBeTypeOf('function')

    socketMock.connected = true
    connect?.()
    connect?.()

    expect(socketMock.emit.mock.calls.map(([event]) => event)).toEqual([
      'request_location_data', 'request_party_data', 'request_initiative_data', 'request_ui_snapshot',
      'request_player_data', 'request_player_data', 'request_player_data', 'request_player_data',
      'request_plot_data', 'request_storage_data', 'request_map_data',
      'request_location_data', 'request_party_data', 'request_initiative_data', 'request_ui_snapshot',
      'request_player_data', 'request_player_data', 'request_player_data', 'request_player_data',
      'request_plot_data', 'request_storage_data', 'request_map_data',
    ])
    for (const [event, payload] of socketMock.emit.mock.calls) {
      if (event === 'request_player_data') expect(payload).toMatchObject({ dataType: expect.any(String) })
      else expect(payload).toBeUndefined()
    }
  })

  it('updates the reset caption on reconnect, including an older server', () => {
    socketMock.handlers.get('connected')?.({
      data: 'Connected', restart_button_label: 'Restart this adventure',
    })
    expect(useSession.getState().restartButtonLabel).toBe('Restart this adventure')
    socketMock.handlers.get('connected')?.({ data: 'Connected' })
    expect(useSession.getState().restartButtonLabel).toBeUndefined()
  })

  it('adds request metadata only after the current connection advertises support', () => {
    socketMock.connected = true
    socketMock.handlers.get('connect')?.()
    socketMock.handlers.get('location_data_response')?.({ data: null, error: 'not ready' })
    socketMock.handlers.get('connected')?.({
      data: 'Connected',
      capabilities: { protocol_version: 1, request_metadata: true },
      server_instance_id: 'server-a',
    })

    socketMock.emit.mockClear()
    const requestId = emitC('request_location_data', undefined)
    expect(requestId).toMatch(/^e\d+-request_location_data-\d+$/)
    expect(socketMock.emit).toHaveBeenCalledWith('request_location_data', { request_id: requestId })
  })

  it('does not buffer periodic hydration requests while disconnected', () => {
    socketMock.connected = true
    socketMock.handlers.get('connect')?.()
    socketMock.emit.mockClear()
    socketMock.connected = false
    socketMock.handlers.get('disconnect')?.()

    emitC('request_location_data', undefined)
    emitC('request_player_data', { dataType: 'stats' })

    expect(socketMock.emit).not.toHaveBeenCalled()
  })

  it('does not resurrect an old terminal module modal on a fresh page snapshot', () => {
    socketMock.connected = true
    socketMock.handlers.get('connect')?.()
    socketMock.handlers.get('connected')?.({ data: 'Connected', capabilities: { request_metadata: true }, server_instance_id: 'server-a' })
    socketMock.handlers.get('ui_state_snapshot')?.({
      revision: 1,
      server_instance_id: 'server-a',
      game_running: true,
      is_processing: false,
      status_message: 'Ready',
      operations: {
        compression: null,
        update: null,
        module: { build_id: 'finished-build', stage: 9, total_stages: 9, stage_name: 'Ready', percentage: 100, message: 'Done', status: 'published', terminal: true, success: true },
      },
    })
    expect(useDialogs.getState().moduleOperation).toBeNull()
  })

  it('uses a terminal module snapshot to heal a build this client saw running', () => {
    socketMock.handlers.get('module_creation_progress')?.({ build_id: 'active-build', stage: 4, total_stages: 9, stage_name: 'Building', percentage: 40, message: 'Working', status: 'running', terminal: false })
    socketMock.connected = true
    socketMock.handlers.get('connect')?.()
    socketMock.handlers.get('connected')?.({ data: 'Connected', capabilities: { request_metadata: true }, server_instance_id: 'server-a' })
    socketMock.handlers.get('ui_state_snapshot')?.({
      revision: 2,
      server_instance_id: 'server-a',
      game_running: true,
      is_processing: false,
      status_message: 'Ready',
      operations: {
        compression: null,
        update: null,
        module: { build_id: 'active-build', stage: 9, total_stages: 9, stage_name: 'Ready', percentage: 100, message: 'Done', status: 'published', terminal: true, success: true },
      },
    })
    expect(useDialogs.getState().moduleOperation).toMatchObject({ buildId: 'active-build', terminal: true, success: true })
  })

  it('rejects stale operation state with the rest of an old snapshot revision', () => {
    socketMock.connected = true
    socketMock.handlers.get('connect')?.()
    socketMock.handlers.get('connected')?.({ data: 'Connected', capabilities: { request_metadata: true }, server_instance_id: 'server-a' })
    socketMock.handlers.get('ui_state_snapshot')?.({
      revision: 2,
      server_instance_id: 'server-a',
      game_running: true,
      is_processing: false,
      status_message: 'Ready',
      operations: {
        compression: null,
        update: { status: 'complete', log: ['Done'], error: null, complete: 'Update complete!' },
        module: null,
      },
    })
    const staleRequestId = emitC('request_ui_snapshot', undefined)
    socketMock.handlers.get('ui_state_snapshot')?.({
      request_id: staleRequestId,
      revision: 1,
      server_instance_id: 'server-a',
      game_running: true,
      is_processing: false,
      status_message: 'Updating',
      operations: {
        compression: null,
        update: { status: 'running', log: ['Still working'], error: null, complete: null },
        module: null,
      },
    })

    expect(useDialogs.getState().update).toEqual({
      running: false,
      log: ['Done'],
      error: null,
      complete: 'Update complete!',
    })
  })

  it('keeps the fixed legacy-safe exit copy when the server acknowledges exit', () => {
    useDialogs.getState().setActionResult({
      kind: 'exit',
      message: 'You can now safely close this browser tab.',
    })

    socketMock.handlers.get('exit_acknowledged')?.({ message: 'Exit acknowledged' })

    expect(useDialogs.getState().actionResult).toEqual({
      kind: 'exit',
      message: 'You can now safely close this browser tab.',
    })
  })

  it('drops the old game\'s lines when setup resets another adventure\'s save (#1285)', () => {
    useLog.getState().append({ type: 'narration', content: 'The old game goes on.' })
    expect(useLog.getState().messages).toHaveLength(1)

    socketMock.handlers.get('message_log_cleared')?.({})

    expect(useLog.getState().messages).toEqual([])
    useLog.getState().append({ type: 'narration', content: 'A new game begins.' })
    expect(useLog.getState().messages.map((m) => m.content)).toEqual(['A new game begins.'])
  })

  it('greys scene images on every page but pops the notice only where AI Images is on', () => {
    const off = {
      available: false, reason: 'unsupported', tooltip: 'Scene images are not available on this account.',
      notify: true, message: 'Scene images are not available. Your OpenAI account does not support image generation.',
    }
    useSceneImages.setState({ available: true, tooltip: null, notice: null })
    useSettings.setState({ aiImages: false })
    socketMock.handlers.get('scene_images_state')?.(off)
    expect(useSceneImages.getState()).toMatchObject({ available: false, notice: null })

    useSceneImages.setState({ available: true, tooltip: null, notice: null })
    useSettings.setState({ aiImages: true })
    socketMock.handlers.get('scene_images_state')?.(off)
    expect(useSceneImages.getState()).toMatchObject({ available: false, notice: off.message })
  })

  it('orders compression independently when a snapshot is sampled before a live failure', () => {
    const fire = (event: string, data?: unknown) => socketMock.handlers.get(event)?.(data)
    socketMock.connected = true
    fire('connect')
    const server = { server_instance_id: 'compression-a' }
    fire('connected', server)
    fire('compression_error', { ...server, compression_sequence: 2, error: 'disk' })
    const snapshot = (revision: number, compression_sequence: number) => {
      fire('ui_state_snapshot', {
        ...server, revision, request_id: emitC('request_ui_snapshot', undefined),
        game_running: true, is_processing: false, status_message: 'Ready',
        operations: {
          compression: { ...server, compression_sequence, event: 'compression_complete' },
          update: { status: 'running', log: [String(revision)] },
        },
      })
      expect(useDialogs.getState().update.log).toEqual([String(revision)])
    }
    snapshot(10, 1)
    expect(useDialogs.getState().compression.error).toBe('disk')
    snapshot(11, 3)
    expect(useDialogs.getState().compression.error).toBeNull()
    fire('connected', { server_instance_id: 'compression-b' })
    fire('compression_error', { server_instance_id: 'compression-b', compression_sequence: 1, error: 'new' })
    fire('compression_complete', { ...server, compression_sequence: 4 })
    expect(useDialogs.getState().compression.error).toBe('new')
  })
})

it('retires only the answered opening offer, including during a history sync', () => {
  const log = useLog.getState()
  log.clear()
  const offer = { type: 'system', content: 'offer', opening_action: true, message_id: 'a' }
  const other = { type: 'system', content: 'offer', message_id: 'b' }
  socketMock.handlers.get('cached_messages')?.([offer, other])
  socketMock.handlers.get('opening_action_closed')?.({ message_id: 'old' })
  expect(useLog.getState().messages).toEqual([offer, other])
  socketMock.handlers.get('opening_action_closed')?.({ message_id: 'a' })
  expect(useLog.getState().messages).toEqual([other])
  expect(useLog.getState().previousSessionCount).toBe(1)
  log.beginHistorySync()
  socketMock.handlers.get('game_output')?.(offer)
  socketMock.handlers.get('opening_action_closed')?.({ message_id: 'a' })
  socketMock.handlers.get('cached_messages')?.([other])
  expect(useLog.getState().messages).toEqual([other])
  log.clear()
})

describe('tray handback through the composer', () => {
  it.each([
    { prefix: '', late: false, newer: '' },
    { prefix: 'Keep watch.', late: false, newer: '' },
    { prefix: 'Keep watch.', late: true, newer: '' },
    { prefix: '', late: true, newer: 'Wait here.' },
    { prefix: '', late: true, newer: '', freshDie: true },
  ])('retires returned dice before damage ($prefix, late=$late, $newer, fresh=$freshDie)', ({ prefix, late, newer, freshDie }) => {
    const attack = { id: 'a', kind: 'combat', phase: 'attack', purposeLabel: 'to hit',
      submitted: false, dice: [{ count: 1, sides: 20 }] }
    const fire = (event: string, payload?: unknown) => socketMock.handlers.get(event)!(payload)
    function attach() {
      socketMock.connected = true
      fire('connected', { server_instance_id: 'dice', queued_submissions: [],
        capabilities: { roll_generations_and_receipts: true } })
      fire('connect')
      fire('cached_messages', [])
      useSession.setState({ ...initialSession, connected: true, mode: 'play', inputAuthorized: true, startupStatus: 'ready' })
      fire('roll_prompt', { prompt: null, combat_roll: attack, roll_revision: 1 })
    }
    socketMock.emit.mockClear()
    attach()
    const view = render(createElement(InputBar))
    const input = view.getByLabelText('Player input') as HTMLInputElement
    const send = () => fireEvent.click(view.getByLabelText('Send'))
    const lines = () => socketMock.emit.mock.calls.filter(([event]) => event === 'user_input')
    const dice = [{ sides: 20, face: 12 }]
    const text = 'I rolled a 12 on a d20.'
    if (prefix) fireEvent.change(input, { target: { value: prefix } })
    act(() => useRulesRoll.getState().insertTray(text, dice))
    const original = input.value
    send()
    const [, packet, ack] = lines()[0]
    expect(packet.input).toBe(original)
    expect(packet.dice).toEqual(prefix ? undefined : dice)
    expect(packet).not.toHaveProperty('origin')
    if (newer) fireEvent.change(input, { target: { value: newer } })
    if (!late) {
      act(() => {
        socketMock.connected = false
        fire('disconnect')
        ack(new Error('disconnect'))
        attach()
      })
      expect(input.value).toBe(original)
      expect(useRulesRoll.getState().trayDraft?.dice).toEqual(dice)
    }
    fireEvent.click(view.getByText('Roll for me'))
    act(() => {
      fire('roll_prompt', { prompt: null, combat_roll: { ...attack, submitted: true }, roll_revision: 2 })
      fire('roll_prompt', { prompt: null, roll_revision: 3 })
      fire('roll_prompt', { prompt: null, combat_roll: { ...attack, id: 'd', phase: 'damage' }, roll_revision: 4 })
    })
    const damage = 'I rolled a 4 on a d8.'
    if (freshDie) act(() => useRulesRoll.getState().insertTray(damage, [{ sides: 8, face: 4 }]))
    if (late) act(() => ack(null, 'return_draft'))
    if (freshDie) expect(view.container.querySelector('.neq-input-unsent')).toBeNull()
    const remaining = freshDie ? damage : prefix || newer
    expect(input.value).toBe(remaining)
    send()
    expect(lines().slice(1).map(([, p]) => p.input)).toEqual(remaining ? [remaining] : [])
    if (remaining) act(() => lines()[1][2](null, 'queued'))
    view.unmount()
    socketMock.connected = false
    fire('disconnect')
  })
})

// #2577: a phone without signal. The page notices only at the next heartbeat.
describe('a line sent without a connection', () => {
  const down = 'Disconnected from the game server. Reconnecting...'
  const fire = (event: string, payload?: unknown) => act(() => { socketMock.handlers.get(event)!(payload) })
  function attach(receipts = true, queued: string[] = []) {
    socketMock.connected = true
    fire('connected', { server_instance_id: 'signal', queued_submissions: queued,
      capabilities: { roll_generations_and_receipts: receipts } })
    fire('connect')
    fire('cached_messages', [])
    act(() => useSession.setState({ ...initialSession, connected: true, mode: 'play', inputAuthorized: true, startupStatus: 'ready' }))
  }
  function drop() {
    socketMock.connected = false
    fire('disconnect')
  }
  function open(receipts?: boolean) {
    socketMock.emit.mockClear()
    attach(receipts)
    const view = render(createElement('div', null, createElement(ConnectionNotice), createElement(InputBar)))
    const box = view.getByLabelText('Player input') as HTMLInputElement
    return { view, box,
      say(text: string) {
        fireEvent.change(box, { target: { value: text } })
        fireEvent.click(view.getByLabelText('Send'))
        const [, line, ack] = socketMock.emit.mock.calls.filter(([event]) => event === 'user_input').at(-1)!
        return { line, ack: (...reply: unknown[]) => act(() => ack(...reply)) }
      },
      waiting: () => [...view.container.querySelectorAll('.neq-input-waiting p')].map(row => row.textContent) }
  }
  const later = (ms: number) => act(() => { vi.advanceTimersByTime(ms) })
  beforeEach(() => {
    vi.useFakeTimers()
    return () => { cleanup(); drop(); useConnectionNotice.getState().clear(); useDialogs.setState({ actionResult: null }); vi.useRealTimers() }
  })

  it.each([true, false])('keeps every line on the screen until the game has taken it (receipts=%s)', (receipts) => {
    const page = open(receipts)
    const first = page.say('I mend the first forge.')
    expect(page.box.value).toBe('')
    expect(page.waiting()).toEqual([]) // an ordinary receipt shows nothing
    later(400)
    const second = page.say('Then the second.')
    expect(page.waiting()).toEqual(['Sending: I mend the first forge.', 'Sending: Then the second.'])
    first.ack(null, receipts ? 'queued' : undefined)
    expect(page.waiting()).toEqual(['Sending: Then the second.'])
    second.ack(null, receipts ? 'queued' : undefined)
    expect(page.waiting()).toEqual([])
    expect(page.box.value).toBe('')
  })

  it('says that the line waits for the connection, then hands it back or drops it when it was received', () => {
    const page = open()
    const lost = page.say('I mend the first forge.')
    const taken = page.say('Then the second.')
    later(400)
    drop()
    lost.ack(new Error('disconnect'))
    taken.ack(new Error('disconnect'))
    expect(page.waiting()).toEqual(['Waiting for the connection: I mend the first forge.', 'Waiting for the connection: Then the second.'])
    attach(true, [taken.line.submission])
    expect(page.waiting()).toEqual([])
    expect(page.box.value).toBe('I mend the first forge.')
  })

  it('keeps the reconnecting note until the connection is back', () => {
    const page = open()
    drop()
    later(60_000)
    expect(page.view.queryByText(down)).not.toBeNull()
    attach()
    expect(page.view.queryByText(down)).toBeNull()
    drop()
    fireEvent.click(page.view.getByLabelText('Dismiss notification'))
    expect(page.view.queryByText(down)).toBeNull()
  })

  it('says why the box is shut when the player closed that note, until the connection is back', () => {
    const page = open()
    const why = () => page.view.queryByText('Waiting for the connection')
    drop()
    expect(why()).toBeNull() // the note says it
    fireEvent.click(page.view.getByLabelText('Dismiss notification'))
    expect(page.box.disabled).toBe(true)
    expect(why()).not.toBeNull()
    attach()
    expect(why()).toBeNull()
    drop()
    expect(why()).toBeNull() // the next loss has its own note
  })

  it('still takes other notes away after eight seconds, and this one after Exit', () => {
    const page = open()
    fire('system_message', { content: 'Reconnected to your game in progress.' })
    fire('system_message', { content: down }) // replayed while connected
    later(8000)
    expect(page.view.queryByRole('button', { name: 'Dismiss notification' })).toBeNull()
    act(() => useDialogs.setState({ actionResult: { kind: 'exit', message: '' } }))
    drop()
    later(8000)
    expect(page.view.queryByText(down)).toBeNull()
  })
})
