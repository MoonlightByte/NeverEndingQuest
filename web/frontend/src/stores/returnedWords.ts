/**
 * #2577: a line the game gave back stands only in the box, so a reload or a way out of the game lost it.
 * This tab keeps it (sessionStorage) until it is sent or cleared, or until a Load, a Reset or a new game.
 * It goes back only into a box of its owner, and is never sent by itself. The owner is the hero; without one,
 * a local game has only the one ('') and any other page belongs to its server, as several games can share one
 * address. Undefined while the page does not know it: nothing is kept or read then.
 */
const KEY = 'neq_returned_words'

/** `last`: still exactly the player's last action, so the box may say so. */
export type KeptWords = { text: string; last: boolean }

export const returnedWords = {
  keep(owner: string, words: KeptWords): void {
    try { window.sessionStorage.setItem(KEY, JSON.stringify({ owner, ...words })) } catch { /* storage may be blocked */ }
  },
  read(owner: string): KeptWords | null {
    try {
      const kept = JSON.parse(window.sessionStorage.getItem(KEY) || 'null')
      return kept && kept.owner === owner && typeof kept.text === 'string' ? { text: kept.text, last: kept.last === true } : null
    } catch { return null }
  },
  drop(): void {
    try { window.sessionStorage.removeItem(KEY) } catch { /* storage may be blocked */ }
  },
}
