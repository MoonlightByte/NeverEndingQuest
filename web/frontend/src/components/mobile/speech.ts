// Resolve a title to a familiar name for display only. Preserve the canonical
// roster entry for portraits, actions and duplicate-name checks.
export function familiarName(full: string) {
  const words = full.trim().split(/[ _]+/)
  return words.length > 1 &&
    /^(?:scout|commander|captain|guard|sergeant|sir|lady|lord|dame|elder|father|sister|brother|master|ranger|messenger)$/i.test(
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
  /^['’]s (?:gaze|eyes|voice|expression|hands?|face|fingers?|thumb)\b/u,
  /^ (?:taps|rubs|gives|draws|runs|drags)\b(?=[^.!?]*\b(?:fingers?|thumb|knuckles?|palm|tug)\b)/u,
  /^ (?:glances|looks|turns|nods|pauses|smiles|grins|frowns|sighs|shrugs|points|steps|leans|kneels|gestures|raises|lowers|shakes|watches|scans|speaks|takes|draws|stops|laughs|stares|glanced|looked|turned|nodded|crouches)\b/u,
  /^ (?:shifts|shifted|flinches|winces|straightens|hesitates|blinks|scowls|smirks|snorts|scoffs|chuckles|swallows|squints|grimaces|hesitated|flinched|winced|sighed|shrugged)\b/u,
  /^ (?:rolls|rolled|squares|squared|rubs|rubbed|tilts|tilted|bows|bowed) (?:his|her|their) (?:shoulders?|eyes|head|chin|hands?|neck|brow)\b/u,
  /^ (?:keeps low|gives an? (?:\p{Ll}+ )?nod)\b/u,
  /^ (?:traces|traced) (?:the |a )?(?:routes?|trails?|lines?|paths?|roads?)\b/u,
  /^ studies (?:the )?(?:clearing|terrain|ground|tracks|trail|horizon|path|area|room|surroundings)\b/u,
]
const reportedSpeech =
  /\b(?:says?|said|asks?|asked|replies|replied|answers?|calls?|whispers?|murmurs?|shouts?|speaks?|cries|yells?|voices?|hears?|warns?|mutters?)\b/i
const writtenText = /\b(?:reads?|reading|written|sign|inscription|letter|note|scroll|message|plaque|label|writing|engraving|words|text)\b/i

// Only infer a speaker from a nearby action when the subject stays unambiguous.
function isSpeakerAction(action: string) {
  const cue = actionCues.map((pattern) => pattern.exec(action)).find(Boolean)
  if (!cue) return false
  return unambiguousBeat(action.slice(cue[0].length))
}

function unambiguousBeat(rest: string) {
  if (/\b(?:he|she)\b|\b(?:and|but|while|as|then)\s+(?:they|you|an?|the)\b|\p{Lu}/u.test(rest)) return false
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
  // A speech tag can interrupt a sentence. Between complete sentences
  // accept only a short gesture without another actor or speech source.
  const link = /^\s+([^.!?"“”]{1,120}\.)\s+(?:“([^“”"]+)”|"([^“”"]+)")/u.exec(suffix)
  if (link) {
    const tag = link[1]
    const speechTag =
      words.endsWith(',') &&
      /^(?:she|he|they) (?:murmurs?|whispers?|says?|adds?|replies|answers?)\.$/u.test(tag)
    const gesture =
      /[.!?]$/.test(words) &&
      (/^(?:His|Her|Their) (?:eyes|gaze|expression|face|jaw|brow|shoulders?|hands?) (?:flick|shift|move|narrow|tighten|fall|rise|soften|harden|drift|dart|return|wander)s?\b/u.test(tag) ||
        /^(?:He|She|They) (?:leans? (?:back|forward|closer)|meets? your (?:eyes|gaze)|nods?|shrugs?|sighs?|winces?|blinks?)\b/u.test(tag)) &&
      unambiguousBeat(tag.slice(tag.indexOf(' ') + 1))
    if (!speechTag && !gesture) return null
    suffix = suffix.slice(link[0].length)
  }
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
        matches.push(result(prefix, full))
      } else if (beat?.startsWith(name) && isSpeakerAction(beat.slice(name.length))) {
        matches.push(result(prefix, full))
      }
    }
  }
  return matches.length === 1 ? matches[0] : null
}

// A paragraph can switch speakers. Each new speaker needs independent
// evidence in the prose between quotes. Leave uncertain exchanges intact.
export function exchange(line: string, roster: string[]): Speech[] | null {
  if (line.length > 5000) return null
  const single = speech(line, roster)
  if (single) return [single]
  const quotes = [...line.matchAll(/“[^“”"]+”|"[^“”"]+"/gu)]
  if (quotes.length < 2) return null
  const parts: Speech[] = []
  let start = 0
  for (const quote of quotes) {
    const end = quote.index + quote[0].length
    const chunk = line.slice(start, quote === quotes.at(-1) ? undefined : end)
    if (start && !/^\s+\p{Lu}/u.test(chunk)) return null
    const part = speech(start ? chunk.trimStart() : chunk, roster)
    if (!part) return null
    // A trailing credit may identify the previous speaker instead.
    if (start && reportedSpeech.test(part.before.split(/[.!?]/, 1)[0]) && /[.!?]/.test(part.before)) return null
    parts.push(part)
    start = end
  }
  return parts
}
