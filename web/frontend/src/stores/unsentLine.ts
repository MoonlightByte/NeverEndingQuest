import { create } from 'zustand'

import type { TrayOrigin } from './rulesRoll'

export type ReturnedLine = { input: string; origin?: TrayOrigin }

/**
 * #1732: a player line the server never acknowledged (the connection dropped,
 * or its transport died unseen). The composer takes it back into the box once,
 * with a note; it is never sent again by itself.
 */
export const useUnsentLine = create<{
  lines: ReturnedLine[]
  stale: boolean
  report: (input: string, stale?: boolean, origin?: TrayOrigin) => void
  take: () => ReturnedLine[]
}>((set, get) => ({
  lines: [],
  stale: false,
  report: (input, stale = false, origin) => set(s => ({ stale, lines: [...s.lines, { input, origin }] })),
  take: () => {
    const lines = get().lines
    if (lines.length) set({ lines: [] })
    return lines
  },
}))
