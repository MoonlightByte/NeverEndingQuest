import type { HeroBinding, HeroRow } from '../contract/events'
import '../../../static/js/heroGames.js'

type Screen = 'confirm' | 'list' | 'opening' | 'busy' | 'failed' | 'unavailable' | 'stale' | null
type Reply = { status?: string } | undefined
declare global {
  interface Window {
    neqHeroes: {
      words: Record<string, string>
      attach(client: unknown, enabled: boolean, current?: { active: string | null; generation: number; original?: string | null; can_create?: boolean }): void
      draftReader(read: () => string): () => void
      recover(row: HeroRow): string
      onPlay(): void
      subscribe(listener: () => void): () => void
      snapshot(): { canCreate: boolean; heroes: HeroRow[]; active: string | null; screen: Screen; recovery?: string; ready: boolean; blocked: boolean }
      binding(): HeroBinding | undefined
      /** The server has bound this page to one of this computer's games; never so on hosted. */
      managed(): boolean
      label(row: HeroRow, index: number): string
      show(screen: Screen): void
      change(target?: string): void
      takeStart(): boolean
      refresh(): void
      retry(): void
      write(event: string, payload: unknown, callback?: (reply: Reply) => void): boolean
      stale(reply: Reply): void
      post: typeof fetch
    }
  }
}

export const heroes = window.neqHeroes
