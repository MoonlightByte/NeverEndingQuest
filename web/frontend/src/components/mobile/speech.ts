// Only an unambiguous, complete speech line is safe to restyle. This operates on
// the displayed text alone. The stored message, audio and scene inputs are unchanged.
export function speech(line: string, roster: string[]) {
  if (!line || line.length > 5000 || /^[\s#>*•-]|^\d+[.)]/u.test(line)) return null
  const quote = /(?:“([^“”"]+)”|"([^“”"]+)")$/u.exec(line)
  if (!quote) return null
  const prefix = line.slice(0, quote.index)
  if (/[“”"]/.test(prefix)) return null
  const matches = []
  for (const full of roster) {
    if (!full.trim()) continue
    for (const name of new Set([full, full.split(' ')[0]])) {
      for (const tag of [': ', ' says, ', ' asks, ', ' replies, ']) {
        if (!prefix.endsWith(name + tag)) continue
        const before = prefix.slice(0, -name.length - tag.length)
        if (before && !/[.!?] $/.test(before)) continue
        matches.push({ before, full, words: quote[1] ?? quote[2] })
      }
    }
  }
  return matches.length === 1 ? matches[0] : null
}
