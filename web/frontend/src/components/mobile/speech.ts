// Resolve a title to a familiar name for display only. Preserve the canonical
// roster entry for portraits, actions and duplicate-name checks.
export function familiarName(full: string) {
  const words = full.trim().split(/[ _]+/)
  return words.length > 1 &&
    /^(?:scout|captain|guard|sergeant|sir|lady|lord|dame|elder|father|sister|brother|master|ranger)$/i.test(
      words[0],
    )
    ? words[1]
    : words[0]
}

type Speech = { before: string; full: string; words: string; after?: string }

// Only style a complete quote with a single identifiable speaker. Recognize
// a nearby action beat, but never consume it or the text following the quote.
export function speech(line: string, roster: string[]): Speech | null {
  if (!line || line.length > 5000 || /^[\s#>*•-]|^\d+[.)]/u.test(line)) return null
  const quote = /“([^“”"]+)”|"([^“”"]+)"/u.exec(line)
  if (!quote) return null
  const prefix = line.slice(0, quote.index)
  const suffix = line.slice(quote.index + quote[0].length)
  if (/[“”"]/.test(prefix + suffix) || (suffix.trim() && !/^\s+[\p{Lu}\d]/u.test(suffix))) return null
  const words = quote[1] ?? quote[2]
  const result = (before: string, full: string) => ({
    before,
    full,
    words,
    ...(suffix.trim() ? { after: suffix.trimStart() } : {}),
  })
  const matches: Speech[] = []
  const beat = /(?:^|[.!?]\s+)([^.!?]{1,210})[.!?]\s*$/u.exec(prefix)?.[1]
  for (const full of roster) {
    if (!full.trim()) continue
    for (const name of new Set([full, familiarName(full)])) {
      const offset = prefix.lastIndexOf(name)
      if (offset < 0) continue
      const before = prefix.slice(0, offset)
      if (before && !/[.!?]\s+$/.test(before)) continue
      const tag = prefix.slice(offset + name.length)
      if (
        /^(?:\s*:|\s+(?:says|asks|replies|whispers|murmurs|calls|answers|adds|warns|shouts|mutters|said|asked|replied)[,:])\s*$/i.test(
          tag,
        )
      ) {
        matches.push(result(before, full))
      } else if (beat?.startsWith(name)) {
        const action = beat.slice(name.length)
        if (
          !/^(?:['’]s (?:gaze|eyes|voice|expression|hand|face)| (?:glances|looks|turns|nods|pauses|smiles|grins|frowns|sighs|shrugs|points|steps|leans|kneels|gestures|raises|lowers|shakes|watches|scans|speaks|takes|draws|stops|laughs|stares|glanced|looked|turned|nodded))\b/u.test(
            action,
          )
        )
          continue
        // A second named subject or a coordinated clause can change who speaks.
        if (/\b(?:and|but|while|as|then)\s+(?:he|she|they|you|\p{Lu})|\b\p{Lu}[\p{L}'’-]+/u.test(action))
          continue
        matches.push(result(prefix, full))
      }
    }
  }
  return matches.length === 1 ? matches[0] : null
}
