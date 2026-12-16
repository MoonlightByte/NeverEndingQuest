// @vitest-environment jsdom
import { describe, expect, it } from 'vitest'
import { speech } from './speech'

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
