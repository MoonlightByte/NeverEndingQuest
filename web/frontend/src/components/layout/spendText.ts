import type { ServerEvents } from '../../contract/events'

/** #1388: the session cost line's text, shared by the header and Settings. */
export type Spend = NonNullable<ServerEvents['token_update']['spend']>

/** The approved disclaimer (#1388), verbatim; <priced_at> is the catalog's list-price date.
 * #1289: the Claude form names Claude and the Claude Console (the owner's words). */
export function spendDisclaimer(pricedAt: string, providerKind: Spend['provider_kind'] = 'openai'): string {
  if (providerKind === 'claude') {
    return `Estimate only: worked out from the token usage Claude reports with each response, at Claude's list prices dated ${pricedAt}. Your Claude Console bill is the authority.`
  }
  if (providerKind === 'gemini') {
    return `Estimate only: worked out from the token usage Gemini reports with each response, at Gemini's list prices dated ${pricedAt}. Your Google AI Studio bill is the authority.`
  }
  return `Estimate only: worked out from the token usage OpenAI reports with each response, at OpenAI's list prices dated ${pricedAt}. Your OpenAI bill is the authority.`
}

/** #1289: the provider kinds whose dollars are shown (OpenAI and Claude are priced). Gemini's show only while
 * every call this session was priced: some ids the game uses have no list price, and a sum without them would
 * understate the cost. */
function priced(spend: Spend): boolean {
  if (spend.provider_kind === 'gemini') return spend.unpriced === 0
  return spend.provider_kind === 'openai' || spend.provider_kind === 'claude'
}

function dollars(usd: number): string {
  return usd < 0.01 ? 'under $0.01' : `about $${usd.toFixed(2)}`
}

/** The header text for one spend snapshot. */
export function spendLineText(spend: Spend): string {
  if (!spend.available) return 'This session: estimate unavailable'
  const calls = `This session: ${spend.calls} AI ${spend.calls === 1 ? 'call' : 'calls'}`
  if (spend.provider_kind === 'local') return `${calls}, local model`
  if (!priced(spend)) return calls
  const other = spend.portraits + spend.voice > 0 ? '; images and voice not included' : ''
  return `${calls}, ${dollars(spend.usd)} for AI text${other}`
}

/** The hover breakdown: this turn, the new adventure's build (when any), tokens, the unpriced counts, billed retries, the disclaimer. */
export function spendHoverText(spend: Spend): string {
  const lines = [
    `This turn: ${spend.turn_calls} AI ${spend.turn_calls === 1 ? 'call' : 'calls'}` +
      (priced(spend) ? `, ${dollars(spend.turn_usd)}` : ''),
    `Tokens: ${spend.prompt.toLocaleString()} in (${spend.cached.toLocaleString()} cached), ${spend.completion.toLocaleString()} out`,
  ]
  // #2033 (D-SPEND-LINE-1): a module build's own share, already inside the session figures; dollars as the turn line shows them.
  if (spend.build_calls > 0) {
    lines.push(
      `New adventure being built: ${spend.build_calls} AI ${spend.build_calls === 1 ? 'call' : 'calls'}` +
        (priced(spend) ? `, ${dollars(spend.build_usd)}` : '') +
        ' (included in this session)',
    )
  }
  if (spend.portraits + spend.voice > 0) lines.push(`Images: ${spend.portraits}, voice clips: ${spend.voice} (not priced)`)
  if (spend.possibly_billed > 0) lines.push(`${spend.possibly_billed} ${spend.possibly_billed === 1 ? 'retry' : 'retries'} that failed part-way may also have been billed.`)
  if (priced(spend)) lines.push(spendDisclaimer(spend.priced_at, spend.provider_kind))
  return lines.join('\n')
}
