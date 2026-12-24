/**
 * #2577: a line the game gave back stands only in the box, so a reload or a way out of the game lost it.
 * This tab keeps it (sessionStorage) until it is sent or cleared, or until a Load, a Reset or a new game.
 * It goes back only into the box of the hero it was written for, and is never sent by itself.
 */
const KEY = 'neq_returned_words'

/** `last`: still exactly the player's last action, so the box may say so. */
export type KeptWords = { text: string; last: boolean }

export const returnedWords = {
  keep(hero: string | null, words: KeptWords): void {
    try { window.sessionStorage.setItem(KEY, JSON.stringify({ hero, ...words })) } catch { /* storage may be blocked */ }
  },
  read(hero: string | null): KeptWords | null {
    try {
      const kept = JSON.parse(window.sessionStorage.getItem(KEY) || 'null')
      return kept && kept.hero === hero && typeof kept.text === 'string' ? { text: kept.text, last: kept.last === true } : null
    } catch { return null }
  },
  drop(): void {
    try { window.sessionStorage.removeItem(KEY) } catch { /* storage may be blocked */ }
  },
}
