import { create } from 'zustand'
import type { CombatRollPrompt, RulesRollPrompt } from '../contract/events'

export const useRulesRoll = create<{
  prompt: RulesRollPrompt | null
  combat: CombatRollPrompt | null
  quickFaces: number[]
  setPrompt: (prompt: RulesRollPrompt | null, combat?: CombatRollPrompt) => void
  addQuickFace: (face: number) => void
  clearQuickFaces: () => void
}>((set) => ({
  prompt: null,
  combat: null,
  quickFaces: [],
  setPrompt: (prompt, combat) => set((state) => ({
    prompt, combat: combat ?? null,
    quickFaces: prompt && prompt.id === state.prompt?.id ? state.quickFaces : [],
  })),
  addQuickFace: (face) => set((state) => state.prompt && !state.prompt.submitted
    && Number.isInteger(face) && face >= 1 && face <= 20
    ? { quickFaces: [...state.quickFaces, face].slice(-state.prompt.faces) } : {}),
  clearQuickFaces: () => set({ quickFaces: [] }),
}))
