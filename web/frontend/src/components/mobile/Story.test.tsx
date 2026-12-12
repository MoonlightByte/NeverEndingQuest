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
