// @vitest-environment jsdom
import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { speech } from './speech'
import { StoryText } from './Story'
import { useWorld } from '../../stores'

describe('display-only dialogue in the mobile story', () => {
  const roster = ['Scout Kira', 'Marcus Silverbrook']
  it('keeps surrounding narration while separating an identified speaker', () => {
    expect(speech('The light fades. Scout Kira says, “I can listen.”', roster)).toEqual({
      before: 'The light fades. ',
      full: 'Scout Kira',
      words: 'I can listen.',
    })
    expect(speech('Marcus: "Wait!"', roster)).toEqual({
      before: '',
      full: 'Marcus Silverbrook',
      words: 'Wait!',
    })
  })
  it.each([
    'Kira glances toward the paling edge of the sky.',
    'Scout Kira glances toward the paling sky.',
    "Kira's gaze flicks from the warning markers to the thornbushes around you.",
    'Kira’s gaze turns to the trees.',
  ])('resolves the short or titled speaker in %s and preserves both sides of the quote', (before) => {
    const line = before + ' "It’s close to dawn." The hours pass.'
    expect(speech(line, roster)).toEqual({
      before: before + ' ',
      full: 'Scout Kira',
      words: 'It’s close to dawn.',
      after: 'The hours pass.',
    })
  })
  it('leaves uncertain action beats in the narration', () => {
    expect(speech('Kira glances at Marcus. "Wait!"', roster)).toBeNull()
    expect(speech('Kira glances up. "Wait!"', [...roster, 'Kira the Elder'])).toBeNull()
    expect(speech('Kira finds a sign. "Danger!"', roster)).toBeNull()
    expect(speech('Kira glances up. "Wait!" she reads aloud.', roster)).toBeNull()
  })
  it.each([
    'Marcus crouches near the tracks, studying where they turn east.',
    'Marcus Silverbrook studies the trail, then traces the bend with his eyes.',
    'Marcus keeps low, his gaze moving from the ridge to the river.',
    'Marcus gives a quick nod and moves ahead, searching the path while keeping low.',
  ])('separates speech after %s without assigning it to the person mentioned inside', (beat) => {
    expect(speech(beat + ' “Kira is up ahead.” The wind rises.', roster)).toEqual({
      before: beat + ' ',
      full: 'Marcus Silverbrook',
      words: 'Kira is up ahead.',
      after: 'The wind rises.',
    })
  })
  it('renders an interrupted reply once and keeps the following check outside the speech', () => {
    const state = useWorld.getState()
    useWorld.setState({ party: [{ name: 'Scout Kira' }] })
    const before = 'Kira gives a quick nod and moves toward the gate.'
    const after = 'The mist thickens. Make a Survival check.'
    const text = before + ' "Stay back," she murmurs. "There are wolves." ' + after
    try {
      const { container, unmount } = render(<StoryText text={text} />)
      const blocks = container.querySelectorAll('.mq-talk')
      expect(blocks).toHaveLength(1)
      expect(blocks[0].querySelector('b')?.textContent).toBe('Kira')
      expect(blocks[0].querySelector('em')?.textContent).toBe('she murmurs.')
      expect(blocks[0].textContent).toContain('Stay back, she murmurs. There are wolves.')
      expect(blocks[0].textContent).not.toContain(after)
      expect(container.textContent?.startsWith(before)).toBe(true)
      expect(container.textContent?.endsWith(after)).toBe(true)
      unmount()
    } finally {
      useWorld.setState(state, true)
    }
  })
  it.each([
    'Kira crouches beside Marcus. "Go!"',
    'Kira crouches and a guard whispers. "Go!"',
    'Kira keeps low while he speaks. "Go!"',
    'Kira studies the inscription. "Go!"',
    'Kira looks at a sign. "Go!"',
    'Kira keeps low. "Go!" Marcus shouts.',
    'Kira crouches. “Go!” The guard calls.',
    'Kira crouches. "Go," Marcus whispers. "Now."',
    'Kira crouches. "Go," she whispers. "Now." "Why?"',
    'Kira gives a nod. "Go," she murmurs. "Unfinished',
    'Kira studies the clearing. "Go!" "Why?"',
    'Kira crouches. A guard approaches. "Go!"',
  ])('retains the original line when attribution is uncertain: %s', (line) => {
    expect(speech(line, roster)).toBeNull()
  })
  it('keeps ambiguous names and multi-speaker prose in the original voice', () => {
    expect(speech('Marcus: "Wait!"', [...roster, 'Marcus the Third'])).toBeNull()
    expect(speech('Scout Kira says, “Look.” Marcus asks, “Where?”', roster)).toBeNull()
    expect(speech('The rider turns. “Wait!”', roster)).toBeNull()
    expect(speech('Marcus: "An unfinished sentence', roster)).toBeNull()
  })
  it('leaves lists, headings and unmatched names for the normal narration renderer', () => {
    for (const prefix of ['1. ', '- ', '## ', '* ', 'Unknown ']) {
      expect(speech(prefix + 'Marcus: "Wait!"', roster)).toBeNull()
    }
  })
})

describe('outpost dialogue', () => {
  const nearby = ['Rusk', 'Ranger Elen', 'Scout Kira']
  it.each([
    ['Rusk shifts against the chain, his broken arm held tight to his ribs.', 'Rusk'],
    ['Elen nods toward the chained holding area.', 'Ranger Elen'],
    ['Elen traces the routes with one blunt fingernail.', 'Ranger Elen'],
    ['Kira winces.', 'Scout Kira'],
  ])('attributes only the words following %s', (beat, full) => {
    expect(speech(beat + ' "Nobody had to tell me." The wind rises.', nearby)).toMatchObject({
      full,
      before: beat + ' ', words: 'Nobody had to tell me.', after: 'The wind rises.',
    })
  })
  it.each([
    ["Rusk's gaze slides from you to the chain at his wrist.", 'He leans back against the post.'],
    ['Rusk shifts against the chain, his broken arm tucked close.', 'He meets your gaze.'],
  ])('preserves both parts of the live reply after %s', (beat, tag) => {
    const words = "I told you, I watched from wherever the brush gave me cover. I wasn't drawing maps for you."
    const last = 'Ask me something worth answering.'
    expect(speech(`${beat} "${words}" ${tag} "${last}"`, nearby)).toEqual({
      before: beat + ' ', full: 'Rusk', words, continuation: { tag, words: last },
    })
  })
  it.each([
    'Rusk shifts. "Go!" He leans back while Elen replies. "Why?"',
    'Rusk shifts beside Elen. "Go!"',
    'Rusk shifts and a guard speaks. "Go!"',
    'Rusk rolls his shoulder. "Go!" His eyes flick toward Elen. "Why?"',
    'Rusk shifts. "Go!" His eyes narrow as a guard replies. "Why?"',
    'Rusk shifts. "Go!" She turns. "Why?"',
    'Rusk shifts. "Go!" His eyes narrow. "Why?" Elen asks.',
    'Rusk shifts. "Go!" His eyes narrow. "Unfinished',
  ])('keeps the original text for ambiguous or incomplete exchanges: %s', line => {
    expect(speech(line, nearby)).toBeNull()
  })
})
