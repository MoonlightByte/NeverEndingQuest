import { usePhone } from './phoneContext'
import { exchange, familiarName } from './speech'
import { Fragment, useEffect, useState } from 'react'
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
  function spoken(full: string, words: string) {
    const duplicate = list.some((name) => name !== full && familiarName(name) === familiarName(full))
    return (
      <span className="mq-talk">
        <Speaker key={full} name={full} />
        <span>
          <b>{duplicate ? full : familiarName(full)}</b>
          <NarrationText text={words} />
        </span>
      </span>
    )
  }
  const lines = text.split('\n').map((line) => ({ line, match: exchange(line, list) }))
  if (!lines.some((l) => l.match)) return <NarrationText text={text} />
  return (
    <>
      {lines.map(({ line, match }, i) => (
        <span key={i} className="mq-line">
          {match ? (
            match.map(({ before, full, words, continuation, after }, index) => (
              <Fragment key={index}>
                {before && <NarrationText text={before} />}
                {spoken(full, words)}
                {continuation && (
                  <>
                    <NarrationText text={continuation.tag} />
                    {spoken(full, continuation.words)}
                  </>
                )}
                {after && <NarrationText text={after} />}
              </Fragment>
            ))
          ) : (
            <NarrationText text={line || '\u00a0'} />
          )}
        </span>
      ))}
    </>
  )
}
