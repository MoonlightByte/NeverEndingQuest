// @vitest-environment jsdom
import { readFileSync } from 'node:fs'
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { JournalModal } from './JournalModal'
import { useDialogs, useWorld } from '../../stores'
import { emitC } from '../../services/socket'
const viewport = vi.hoisted(() => ({ desktop: true }))
vi.mock('../layout/useEmberViewport', () => ({ useEmberViewport: () => viewport.desktop }))
vi.mock('../../services/socket', () => ({ emitC: vi.fn() }))
const initialDialogs = useDialogs.getState()
const initialWorld = useWorld.getState()
beforeEach(() => {
  vi.clearAllMocks()
  viewport.desktop = true
  useDialogs.setState(initialDialogs, true)
  useWorld.setState(initialWorld, true)
})
afterEach(cleanup)
function openJournal() {
  const result = render(<><button onClick={() => useDialogs.getState().openDialog('journal')}>Open journal</button><JournalModal /></>)
  const opener = screen.getByRole('button', { name: 'Open journal' })
  opener.focus(); fireEvent.click(opener)
  return { ...result, opener }
}

type Quest = { id: string; title: string; description: string; status: string; sideQuests?: Quest[] }
const quest = (title: string, status: string, sideQuests: Quest[] = []): Quest => ({ id: title, title, description: '', status, sideQuests })
const nested = [
  quest('Closed main', 'completed', [quest('Open side of closed', 'in progress'), quest('Closed side of closed', 'completed')]),
  quest('Open main', 'in progress', [quest('Closed side of open', 'completed'), quest('Open side of open', 'in progress')]),
]
const ownStatus = {
  'Closed main': true, 'Open side of closed': false, 'Closed side of closed': true,
  'Open main': false, 'Closed side of open': true, 'Open side of open': false,
}

/** Each title: struck through and ticked, or neither, by the real stylesheet's rules in their order. */
function shownAsDone(css: string, titles: Element[]) {
  const style = document.createElement('style')
  style.textContent = css
  document.head.append(style)
  const rules = [...style.sheet!.cssRules].filter((rule): rule is CSSStyleRule => 'selectorText' in rule)
  const last = (el: Element, pseudo: string, property: string) => rules
    .filter(rule => rule.selectorText.endsWith('::before') === !!pseudo && rule.style.getPropertyValue(property)
      && el.matches(rule.selectorText.replace('::before', '')))
    .at(-1)?.style.getPropertyValue(property) ?? ''
  const shown = titles.map(el => {
    const struck = last(el, '', 'text-decoration') === 'line-through'
    expect(last(el, '::before', 'content').includes('\u2713')).toBe(struck)
    return [el.textContent, struck]
  })
  style.remove()
  return Object.fromEntries(shown)
}
/** The stylesheet lines whose selector names the journal's titles. */
const titleRules = (css: string, name: string) => (css.match(new RegExp(`^[ .\\w>-]*\\.${name}(::before)? \\{[^}]*\\}`, 'gm')) ?? []).join('\n')

describe('each quest shows its own status only', () => {
  it.each([true, false])('in the React journal (desktop %s)', desktop => {
    viewport.desktop = desktop
    useWorld.setState({ plot: { plotPoints: nested }, plotError: null })
    openJournal()
    const css = titleRules(readFileSync('src/theme/tokens.css', 'utf8'), 'neq-journal-quest-title')
    expect(shownAsDone(css, [...document.querySelectorAll('.neq-journal-quest-title')])).toEqual(ownStatus)
  })

  it('in the legacy journal', () => {
    const page = readFileSync('../templates/game_interface.html', 'utf8').replaceAll('\r\n', '\n')
    const start = page.indexOf('function renderQuestsToHTML(quests) {')
    const source = page.slice(start, page.indexOf('// --- Populate the pages ---', start))
    const render = new Function('escapeLegacyHtml', `${source}; return renderQuestsToHTML`)(String) as (quests: Quest[]) => string
    const book = document.createElement('div')
    book.innerHTML = render(nested)
    document.body.append(book)
    expect(shownAsDone(titleRules(page, 'quest-title'), [...book.querySelectorAll('.quest-title')])).toEqual(ownStatus)
    book.remove()
  })
})

describe('restored parchment journal', () => {
  it('uses the open book with separate discovered/finished pages and shared modal ownership', () => {
    useWorld.setState({ plot: { plotPoints: [
      { id: 'active', title: 'Known trail', description: 'Follow the trail.', status: 'in progress', sideQuests: [{ title: 'Hidden detail', status: 'not started' }] },
      { id: 'done', title: 'Completed trail', description: 'Returned safely.', status: 'completed' },
      { id: 'hidden', title: 'Hidden trail', description: 'Unrevealed', status: 'not started' },
    ] }, plotError: null })
    const { container, opener } = openJournal()
    const dialog = screen.getByRole('dialog', { name: 'Adventure Journal' })
    expect(dialog.classList.contains('neq-journal-desktop')).toBe(true)
    expect(dialog.querySelector('.ember-dialog-card')).toBeNull()
    expect(dialog.querySelectorAll('.neq-journal-page')).toHaveLength(2)
    expect(within(screen.getByRole('region', { name: 'Current Objectives' })).getByText('Known trail')).toBeTruthy()
    expect(within(screen.getByRole('region', { name: 'A Chronicle of Deeds' })).getByText('Completed trail')).toBeTruthy()
    expect(screen.queryByText('Hidden trail')).toBeNull()
    expect(screen.queryByText('Hidden detail')).toBeNull()
    expect(emitC).toHaveBeenCalledWith('request_plot_data', undefined)
    expect(container.hasAttribute('inert')).toBe(true)
    expect(document.activeElement).toBe(within(dialog).getByRole('button', { name: 'Close' }))
    fireEvent.keyDown(document.activeElement!, { key: 'Escape' })
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(container.hasAttribute('inert')).toBe(false)
    expect(document.activeElement).toBe(opener)
  })

  it.each(['loading', 'empty', 'error'])('retains both parchment pages for %s', state => {
    useWorld.setState({ plot: state === 'empty' ? { plotPoints: [] } : null, plotError: state === 'error' ? 'Read failed' : null })
    openJournal()
    expect(screen.getByRole('dialog').querySelectorAll('.neq-journal-page')).toHaveLength(2)
    if (state === 'loading') expect(screen.getByRole('status').textContent).toContain('Fetching your journal')
    if (state === 'error') expect(screen.getByRole('alert').textContent).toContain('Could not load quest data')
    if (state === 'empty') expect(screen.getByText('No discovered quests have been recorded yet.')).toBeTruthy()
  })

  it.each([true, false])('shows the Leads note on the left page, and none without lines (desktop %s)', desktop => {
    viewport.desktop = desktop
    const line = "Main quest: Into the Thornwood. Head toward <b>Ambush Site</b> via Trader's Rest."
    useWorld.setState({ plot: { plotPoints: [], leads: [line] }, plotError: null })
    openJournal()
    const left = screen.getByRole('region', { name: 'Current Objectives' })
    const note = within(left).getByRole('region', { name: 'Leads' })
    expect(within(note).getByText(line)).toBeTruthy()
    expect(note.querySelector('b')).toBeNull()
    act(() => useWorld.setState({ plot: { plotPoints: [] } }))
    expect(screen.queryByRole('region', { name: 'Leads' })).toBeNull()
    act(() => useWorld.setState({ plot: { plotPoints: [], leads: [line] }, plotError: 'Read failed' }))
    expect(screen.queryByRole('region', { name: 'Leads' })).toBeNull()
  })

  it.each([true, false])('ticks the parts of a quest that are done (desktop %s)', desktop => {
    viewport.desktop = desktop
    const side = { ...quest('Three Cold Forges', 'in progress'), parts: [
      { label: 'Mend the upper forge', state: 'done' as const }, { label: 'Mend the <b>river</b> forge', state: 'open' as const },
      { label: 'Mend the gate forge', state: 'failed' as const }] }
    useWorld.setState({ plot: { plotPoints: [quest('Cold Iron', 'in progress', [side, quest('The Blue Goat', 'in progress')])] }, plotError: null })
    openJournal()
    const left = screen.getByRole('region', { name: 'Current Objectives' })
    expect(within(left).getByText('1 of 3 done')).toBeTruthy()
    expect(within(left).getAllByRole('listitem').map(row => [row.textContent, row.dataset['state']])).toEqual([
      ['Mend the upper forge (done)', 'done'], ['Mend the <b>river</b> forge', 'open'], ['Mend the gate forge (failed)', 'failed']])
    expect(left.querySelector('b')).toBeNull()
    expect(left.querySelectorAll('.neq-journal-parts')).toHaveLength(1)
  })

  it('preserves the existing phone book and blank loading pages', () => {
    viewport.desktop = false
    openJournal()
    const dialog = screen.getByRole('dialog')
    expect(dialog.classList.contains('neq-journal-desktop')).toBe(false)
    expect(dialog.querySelectorAll('.neq-journal-page')).toHaveLength(2)
    expect(screen.queryByRole('status')).toBeNull()
    act(() => useDialogs.getState().closeDialog())
  })
})
