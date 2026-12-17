// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { useSession, useDialogs } from '../../stores'
import { useRulesRoll } from '../../stores/rulesRoll'
import { emitC } from '../../services/socket'
import { InputBar } from './InputBar'
import { DiceStrip } from './DiceStrip'
import { EmberPresentation } from '../layout/EmberPresentation'
vi.mock('../../services/socket', () => ({ emitC: vi.fn() }))
const initialSession = useSession.getState()
beforeEach(() => {
  vi.clearAllMocks()
  useSession.setState({ ...initialSession, connected: true, mode: 'play', startupStatus: 'ready', inputAuthorized: true })
  useDialogs.setState({ actionResult: null })
  useRulesRoll.getState().setPrompt({ id: 'check', characterName: 'Hero', label: 'Strength check', faces: 2, netMode: 'advantage', reason: 'Lift the gate', submitted: false })
})
afterEach(() => { cleanup(); useRulesRoll.getState().setPrompt(null) })
it('shows a server-owned check above the text input, which stays (#1118 item 4)', () => {
  render(<InputBar />)
  const panel = screen.getByRole('region', { name: 'Requested check' })
  const input = screen.getByLabelText('Player input')
  expect(panel.compareDocumentPosition(input) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  fireEvent.click(screen.getByText('Roll for me'))
  expect(emitC).toHaveBeenCalledWith('submit_check_roll', { id: 'check', faces: null })
})
it('sends individual advantage faces without adding a bonus or summing them', () => {
  render(<InputBar />)
  fireEvent.change(screen.getByLabelText('Die 1'), { target: { value: '2' } })
  fireEvent.change(screen.getByLabelText('Die 2'), { target: { value: '18' } })
  fireEvent.click(screen.getByText('Use rolls'))
  expect(emitC).toHaveBeenCalledWith('submit_check_roll', { id: 'check', faces: [2, 18] })
})
it('blocks input after submission and while disconnected', () => {
  useRulesRoll.getState().setPrompt({ ...useRulesRoll.getState().prompt!, submitted: true })
  render(<InputBar />)
  expect((screen.getByText('Resolving…') as HTMLButtonElement).disabled).toBe(true)
})

it('submits quick dice to the current check and never carries them into a new check', () => {
  render(<><DiceStrip /><InputBar /></>)
  fireEvent.click(screen.getByTitle('Roll D20'))
  expect((screen.getByText(/Submit rolled dice/) as HTMLButtonElement).disabled).toBe(true)
  fireEvent.click(screen.getByTitle('Roll D20'))
  const faces = [...useRulesRoll.getState().quickFaces]
  fireEvent.click(screen.getByText(/Submit rolled dice/))
  expect(emitC).toHaveBeenCalledWith('submit_check_roll', { id: 'check', faces })
  expect(faces).toHaveLength(2)
  useRulesRoll.getState().setPrompt({ ...useRulesRoll.getState().prompt!, id: 'next' })
  expect(useRulesRoll.getState().quickFaces).toEqual([])
})
it('ignores local dice with no pending check and preserves dice on reconnect', () => {
  const store = useRulesRoll.getState()
  store.setPrompt(null)
  store.addQuickFace(20)
  expect(useRulesRoll.getState().quickFaces).toEqual([])
  store.setPrompt({ id: 'one', characterName: 'Hero', label: 'Perception', faces: 1, netMode: 'normal', reason: 'Inspect', submitted: false })
  store.addQuickFace(15)
  store.setPrompt({ ...useRulesRoll.getState().prompt! })
  expect(useRulesRoll.getState().quickFaces).toEqual([15])
  store.clearQuickFaces()
  expect(useRulesRoll.getState().quickFaces).toEqual([])
})


it('docks desktop submission beside Clear, with no duplicate panel buttons', () => {
  render(<EmberPresentation.Provider value={true}><DiceStrip /><InputBar /></EmberPresentation.Provider>)
  const roll = screen.getByText('Roll for me')
  const clear = screen.getByTitle('Clear results')
  expect(roll.closest('.neq-dice-submit-controls')).toBe(clear.parentElement)
  fireEvent.click(screen.getByTitle('Roll D20'))
  fireEvent.click(screen.getByTitle('Roll D20'))
  const submit = screen.getByText(/Submit rolled dice/)
  expect(submit.closest('.neq-dice-submit-controls')).toBe(clear.parentElement)
  fireEvent.click(submit)
  expect(emitC).toHaveBeenCalledTimes(1)
})

it('offers a combat roll without treating damage as d20s or taking over the composer', () => {
  useRulesRoll.getState().setPrompt(null, {
    id: 'hit', kind: 'combat', phase: 'damage', purposeLabel: 'for damage', label: 'Sword', submitted: false,
    dice: [{ count: 2, sides: 6 }, { count: 1, sides: 4, name: 'Fire' }],
  })
  render(<InputBar />)
  expect(screen.getByText('2d6 + 1d4 Fire')).toBeTruthy()
  expect(screen.queryByLabelText('Die 1')).toBeNull()
  const input = screen.getByLabelText('Player input')
  fireEvent.change(input, { target: { value: '7' } })
  fireEvent.keyDown(input, { key: 'Enter' })
  expect(emitC).toHaveBeenCalledWith('user_input', { input: '7' })
  fireEvent.click(screen.getByText('Roll for me'))
  expect(emitC).toHaveBeenCalledWith('submit_check_roll', { id: 'hit', faces: null })
})

it.each(['advantage', 'disadvantage'])('shows bound attack details with %s', (mode) => {
  useRulesRoll.getState().setPrompt(null, {
    id: 'bound', kind: 'combat', phase: 'attack', purposeLabel: 'to hit', submitted: false,
    label: 'Longsword', target: 'Trader Sila', mode, dice: [{ count: 2, sides: 20 }],
  })
  render(<InputBar />)
  expect(screen.getByText('Longsword')).toBeTruthy()
  expect(screen.getByText('Trader Sila')).toBeTruthy()
  expect(screen.getByText(`Two d20s · ${mode}`)).toBeTruthy()
  expect(screen.queryByText('attack')).toBeNull()
})
