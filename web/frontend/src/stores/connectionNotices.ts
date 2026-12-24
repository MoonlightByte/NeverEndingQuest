import { create } from 'zustand'

export const CREATION_CANCELLED = 'Character creation was cancelled. Choose an adventure to start again.'
export const DISCONNECTED = 'Disconnected from the game server. Reconnecting...'
export function isTransientNotice(content: string): boolean {
  return [CREATION_CANCELLED, DISCONNECTED, 'Reconnected to your character setup.', 'Reconnected to your game in progress.'].includes(content)
}
// `closed` (#2577): the player closed the note while the line was down, so the box says why it is shut.
export const useConnectionNotice = create<{ text: string; revision: number; closed: boolean; show: (text: string) => void; clear: () => void; close: () => void }>((set) => ({
  text: '', revision: 0, closed: false,
  show: (text) => set((s) => ({ text, revision: s.revision + 1, closed: false })),
  clear: () => set({ text: '' }),
  close: () => set({ text: '', closed: true }),
}))
