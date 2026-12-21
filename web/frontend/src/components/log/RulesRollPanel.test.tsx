// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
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

it.each([
  { count: 2, sides: 4, name: 'Fire' },
  { count: 1, sides: 6, name: 'Sneak Attack' },
])('offers a combat roll with $name without taking over the composer', ({ count, sides, name }) => {
  useRulesRoll.getState().setPrompt(null, {
    id: 'hit', kind: 'combat', phase: 'damage', purposeLabel: 'for damage', label: 'Sword', submitted: false,
    dice: [{ count, sides: 6 }, { count: 1, sides, name }],
  })
  render(<InputBar />)
  expect(screen.getByText(`${count}d6 + 1d${sides} ${name}`)).toBeTruthy()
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

const attack = {
  id: 'attack', kind: 'combat' as const, phase: 'attack' as const, purposeLabel: 'to hit', submitted: false,
  dice: [{ count: 1, sides: 20 }],
}
const trayText = 'I rolled a 12 on a d20.'
const trayDice = [{ sides: 20, face: 12 }]

it.each(['attack', 'check', 'replacement', 'clear'])('retires only the tray suffix after %s', kind => {
  const store = useRulesRoll.getState()
  if (kind !== 'check') store.setPrompt(null, attack)
  render(<InputBar />)
  const input = screen.getByLabelText('Player input') as HTMLInputElement
  act(() => store.insertTray(trayText, trayDice))
  expect(input.value).toBe(trayText)
  fireEvent.click(screen.getByText('Roll for me'))
  act(() => {
    useRulesRoll.setState({ trayHeld: true }) // submit_check_roll is mocked here
    if (kind === 'check') store.setPrompt({ ...store.prompt!, submitted: true })
    else if (kind === 'attack') store.setPrompt(null, { ...attack, submitted: true })
    else if (kind === 'clear') store.setPrompt(null)
    else store.setPrompt(null, { ...attack, id: 'damage', phase: 'damage' })
  })
  expect(input.value).toBe('')
  fireEvent.click(screen.getByLabelText('Send'))
  fireEvent.keyDown(input, { key: 'Enter' })
  expect(emitC).toHaveBeenCalledTimes(1)
  expect(emitC).toHaveBeenCalledWith('submit_check_roll', { id: kind === 'check' ? 'check' : 'attack', faces: null })
})

it('preserves typed words under repeated insertions and a same-token reoffer', () => {
  const store = useRulesRoll.getState()
  store.setPrompt(null, attack)
  render(<InputBar />)
  const input = screen.getByLabelText('Player input') as HTMLInputElement
  fireEvent.change(input, { target: { value: 'Hold on  ' } })
  act(() => {
    store.insertTray(trayText, trayDice)
    store.insertTray(trayText, trayDice)
    store.setPrompt(null, { ...attack })
  })
  expect(input.value).toBe(`Hold on ${trayText} ${trayText}`)
  act(() => store.setPrompt(null, { ...attack, submitted: true }))
  expect(input.value).toBe('Hold on  ')
})

it('preserves edits even when the player retypes exactly the tray sentence', () => {
  const store = useRulesRoll.getState()
  store.setPrompt(null, attack)
  store.insertTray(trayText, trayDice)
  render(<InputBar />)
  const input = screen.getByLabelText('Player input') as HTMLInputElement
  fireEvent.change(input, { target: { value: 'Wait' } })
  fireEvent.change(input, { target: { value: trayText } })
  act(() => store.setPrompt(null, { ...attack, submitted: true }))
  expect(input.value).toBe(trayText)
  fireEvent.click(screen.getByLabelText('Send'))
  expect(emitC).toHaveBeenCalledWith('user_input', { input: trayText })
})

it('sends an unchanged free tray line with typed dice while no roll is outstanding', () => {
  const store = useRulesRoll.getState()
  store.setPrompt(null)
  store.insertTray(trayText, trayDice)
  render(<InputBar />)
  fireEvent.click(screen.getByLabelText('Send'))
  expect(emitC).toHaveBeenCalledWith('user_input', { input: trayText, dice: trayDice },
    { typed: '', tray: { text: trayText, dice: trayDice }, generation: store.trayGeneration })
})

it('keeps named combat checks on the combat roll route', () => {
  useRulesRoll.getState().setPrompt(null, {
    id: 'balance', kind: 'combat', phase: 'check', purposeLabel: 'for your check', submitted: false,
    label: 'Dexterity (Acrobatics)', dice: [{ count: 1, sides: 20 }],
  })
  render(<InputBar />)
  expect(screen.getByText('Dexterity (Acrobatics)')).toBeTruthy()
  expect(screen.getByText('for your check')).toBeTruthy()
  expect(screen.queryByLabelText('Die 1')).toBeNull()
  fireEvent.click(screen.getByText('Roll for me'))
  expect(emitC).toHaveBeenCalledWith('submit_check_roll', { id: 'balance', faces: null })
})

it.each([1, 2])('offers an unnamed combat check with %i d20 and leaves typing available', count => {
  const prompt = {
    id: 'unnamed', kind: 'combat' as const, phase: 'check' as const, purposeLabel: 'for your check',
    submitted: false, dice: [{ count, sides: 20 }],
  }
  useRulesRoll.getState().setPrompt(null, prompt)
  render(<InputBar />)
  const panel = screen.getByRole('region', { name: 'Requested check' })
  expect(panel.textContent).toBe('for your check' + (count === 1 ? 'One d20' : 'Two d20s') + 'Roll for me')
  expect(screen.getByLabelText('Player input').hasAttribute('disabled')).toBe(false)
  expect(screen.queryByLabelText('Die 1')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Roll for me' }))
  expect(emitC).toHaveBeenCalledWith('submit_check_roll', { id: 'unnamed', faces: null })
  act(() => useRulesRoll.getState().setPrompt(null, { ...prompt, submitted: true }))
  expect(screen.getByRole('button', { name: 'Resolving…' }).hasAttribute('disabled')).toBe(true)
})
