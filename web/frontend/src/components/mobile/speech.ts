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

type Speech = {
  before: string
  full: string
  words: string
  continuation?: { tag: string; words: string }
  after?: string
}

const actionCues = [
  /^['’]s (?:gaze|eyes|voice|expression|hand|face)\b/u,
  /^ (?:glances|looks|turns|nods|pauses|smiles|grins|frowns|sighs|shrugs|points|steps|leans|kneels|gestures|raises|lowers|shakes|watches|scans|speaks|takes|draws|stops|laughs|stares|glanced|looked|turned|nodded|crouches)\b/u,
  /^ (?:keeps low|gives an? (?:\p{Ll}+ )?nod)\b/u,
  /^ studies (?:the )?(?:clearing|terrain|ground|tracks|trail|horizon|path|area|room|surroundings)\b/u,
]
const reportedSpeech =
  /\b(?:says?|said|asks?|asked|replies|replied|answers?|calls?|whispers?|murmurs?|shouts?|speaks?|cries|yells?|voices?|hears?|warns?|mutters?)\b/i
const writtenText = /\b(?:reads?|reading|written|sign|inscription|letter|note|scroll|message|plaque)\b/i

// Only infer a speaker from a nearby action when the subject stays unambiguous.
function isSpeakerAction(action: string) {
  const cue = actionCues.map((pattern) => pattern.exec(action)).find(Boolean)
  if (!cue) return false
  const rest = action.slice(cue[0].length)
  if (/\b(?:he|she)\b|\b(?:and|but|while|as|then)\s+(?:they|you)\b|\p{Lu}/u.test(rest)) return false
  // Reported speech, writing and sounds from other sources stay with the DM.
  return !reportedSpeech.test(rest) && !writtenText.test(rest)
}

// Only style a complete quote with a single identifiable speaker. Recognize
// a nearby action beat, but never consume it or the text following the quote.
export function speech(line: string, roster: string[]): Speech | null {
  if (!line || line.length > 5000 || /^[\s#>*•-]|^\d+[.)]/u.test(line)) return null
  const quote = /“([^“”"]+)”|"([^“”"]+)"/u.exec(line)
  if (!quote) return null
  const prefix = line.slice(0, quote.index)
  let suffix = line.slice(quote.index + quote[0].length)
  const words = quote[1] ?? quote[2]
  // A short, lowercase speech tag may interrupt a single speaker. Don't join
  // adjacent quotes or switch speakers based on a name inside the quote.
  const link = words.endsWith(',')
    ? /^\s+((?:she|he|they) (?:murmurs?|whispers?|says?|adds?|replies|answers?)\.)\s+(?:“([^“”"]+)”|"([^“”"]+)")/u.exec(suffix)
    : null
  if (link) suffix = suffix.slice(link[0].length)
  if (/[“”"]/.test(prefix + suffix) || (suffix.trim() && !/^\s+[\p{Lu}\d]/u.test(suffix))) return null
  if ((link?.[2] ?? link?.[3] ?? words).endsWith(',')) return null
  // Don't credit a nearby action if the quote is followed by another speaker.
  const attribution = /^\s+\p{Lu}[\p{L}’'-]*(?:\s+[\p{L}’'-]+){0,3}/u.exec(suffix)
  if (attribution && reportedSpeech.test(attribution[0])) return null
  const result = (before: string, full: string) => ({
    before,
    full,
    words,
    ...(link ? { continuation: { tag: link[1], words: link[2] ?? link[3] } } : {}),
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
      } else if (beat?.startsWith(name) && isSpeakerAction(beat.slice(name.length))) {
        matches.push(result(prefix, full))
      }
    }
  }
  return matches.length === 1 ? matches[0] : null
}
