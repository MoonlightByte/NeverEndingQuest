import { create } from 'zustand'

import type { TrayOrigin } from './rulesRoll'

export type ReturnedLine = { input: string; origin?: TrayOrigin }

/**
 * #1732: a player line the server never acknowledged (the connection dropped,
 * or its transport died unseen). The composer takes it back into the box once,
 * with a note; it is never sent again by itself.
 * #2577: until the game has taken a line, or it comes back, it stands in
 * `waiting`, so the composer can keep its words on the screen.
 */
export const useUnsentLine = create<{
  lines: ReturnedLine[]
  stale: boolean
  waiting: { id: string; input: string }[]
  hold: (id: string, input: string) => void
  release: (id: string) => void
  report: (input: string, stale?: boolean, origin?: TrayOrigin) => void
  take: () => ReturnedLine[]
}>((set, get) => ({
  lines: [],
  stale: false,
  waiting: [],
  hold: (id, input) => set(s => ({ waiting: [...s.waiting, { id, input }] })),
  release: (id) => set(s => ({ waiting: s.waiting.filter(line => line.id !== id) })),
  report: (input, stale = false, origin) => set(s => ({ stale, lines: [...s.lines, { input, origin }] })),
  take: () => {
    const lines = get().lines
    if (lines.length) set({ lines: [] })
    return lines
  },
}))
