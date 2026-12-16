// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { SpellcastingSummary } from '../sheet/SpellcastingSummary'
import { spellcastingView } from '../sheet/characterData'

vi.mock('./phoneContext', () => ({ usePhone: () => ({ active: true }) }))
afterEach(cleanup)

it('jumps to known spells, retains spent upcast slots and omits unavailable levels', () => {
  const data = {
    spellcasting: {
      ability: 'wisdom',
      spells: { level1: ['Cure Wounds'] },
      spellSlots: {
        level1: { current: 2, max: 2 },
        level2: { current: 0, max: 2 },
        level3: { current: 0, max: 0 },
      },
    },
  }
  render(
    <>
      <SpellcastingSummary data={data} casting={spellcastingView(data)!} />
      <div id="mq-level-1" tabIndex={-1}>
        First level
      </div>
    </>,
  )
  expect(screen.queryByText('Level 3')).toBeNull()
  expect(screen.getByRole('group', { name: /Level 2 spell slots: 0 of 2 available/ })).toBeTruthy()
  const heading = screen.getByText('First level')
  heading.scrollIntoView = vi.fn()
  fireEvent.click(screen.getByRole('button', { name: /Level 1 spell slots: 2 of 2 available/ }))
  expect(document.activeElement).toBe(heading)
  expect(heading.scrollIntoView).toHaveBeenCalledWith({ block: 'start' })
})
