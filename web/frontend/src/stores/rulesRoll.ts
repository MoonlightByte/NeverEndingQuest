import { create } from 'zustand'
import type { ClientEvents, CombatRollPrompt, RulesRollPrompt } from '../contract/events'

type TrayDice = NonNullable<ClientEvents['user_input']['dice']>

type TrayDraft = { text: string; dice?: TrayDice }
// Local metadata only. A card can retire the tray while Send awaits a receipt.
export type TrayOrigin = { typed: string; tray: TrayDraft; generation: number }

export const useRulesRoll = create<{
  prompt: RulesRollPrompt | null
  combat: CombatRollPrompt | null
  quickFaces: number[]
  trayHeld: boolean
  trayDraft: TrayDraft | null
  trayGeneration: number
  insertTray: (text: string, dice: TrayDice) => void
  clearTray: () => void
  setPrompt: (prompt: RulesRollPrompt | null, combat?: CombatRollPrompt) => void
  addQuickFace: (face: number) => void
  clearQuickFaces: () => void
}>((set) => ({
  prompt: null,
  combat: null,
  quickFaces: [],
  trayHeld: false,
  trayGeneration: 0,
  trayDraft: null,
  insertTray: (text, dice) => set(({ trayDraft }) => ({
    trayDraft: trayDraft ? { text: `${trayDraft.text} ${text}` } : { text, dice },
  })),
  clearTray: () => set({ trayDraft: null }),
  setPrompt: (prompt, combat) => set((state) => {
    const previous = state.combat ?? state.prompt
    const next = combat ?? prompt
    // A replacement can arrive without an intermediate submitted event.
    // A refusal reoffers the same pending token and keeps the tray draft.
    const spent = next?.submitted || (state.trayHeld && previous?.id !== next?.id)
    return {
      prompt, combat: combat ?? null,
      trayHeld: !!next?.submitted,
      trayGeneration: spent ? state.trayGeneration + 1 : state.trayGeneration,
      trayDraft: spent ? null : state.trayDraft,
      quickFaces: prompt && prompt.id === state.prompt?.id ? state.quickFaces : [],
    }
  }),
  addQuickFace: (face) => set((state) => state.prompt && !state.prompt.submitted
    && Number.isInteger(face) && face >= 1 && face <= 20
    ? { quickFaces: [...state.quickFaces, face].slice(-state.prompt.faces) } : {}),
  clearQuickFaces: () => set({ quickFaces: [] }),
}))
