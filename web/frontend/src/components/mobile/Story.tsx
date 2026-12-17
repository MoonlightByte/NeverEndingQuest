import { usePhone } from './phoneContext'
import { familiarName, speech } from './speech'
import { useEffect, useState } from 'react'
import { useWorld } from '../../stores'
import { NarrationText } from '../log/NarrationText'
import { npcThumbCandidates, resolveFirstImage, useMediaRevision } from '../party/media'

function Speaker({ name }: { name: string }) {
  const [image, set] = useState<string | null>(null)
  const revision = useMediaRevision()
  useEffect(() => {
    let active = true
    void resolveFirstImage(npcThumbCandidates(name)).then((url) => {
      if (active) set(url)
    })
    return () => {
      active = false
    }
  }, [name, revision])
  return (
    <span className="mq-face" aria-hidden="true">
      {image ? <img alt="" src={image} /> : name.slice(0, 1)}
    </span>
  )
}

export function StoryText({ text }: { text: string }) {
  const party = useWorld((s) => s.party)
  const nearby = useWorld((s) => s.locationNpcs)
  const phone = usePhone()
  if (phone?.reading.original || !/["”]/.test(text)) return <NarrationText text={text} />
  const list = [...new Set([...party, ...nearby].flatMap((p) => (typeof p.name === 'string' ? [p.name] : [])))]
  const lines = text.split('\n').map((line) => ({ line, match: speech(line, list) }))
  if (!lines.some((l) => l.match)) return <NarrationText text={text} />
  return (
    <>
      {lines.map(({ line, match }, i) => (
        <span key={i} className="mq-line">
          {match ? (
            <>
              {match.before && <NarrationText text={match.before} />}
              <span className="mq-talk">
                <Speaker key={match.full} name={match.full} />
                <span>
                  <b>
                    {list.some((name) => name !== match.full && familiarName(name) === familiarName(match.full))
                      ? match.full
                      : familiarName(match.full)}
                  </b>
                  <NarrationText text={match.words} />
                  {match.continuation && (
                    <>
                      {' '}
                      <em>{match.continuation.tag}</em>{' '}
                      <NarrationText text={match.continuation.words} />
                    </>
                  )}
                </span>
              </span>
              {match.after && <NarrationText text={match.after} />}
            </>
          ) : (
            <NarrationText text={line || '\u00a0'} />
          )}
        </span>
      ))}
    </>
  )
}
