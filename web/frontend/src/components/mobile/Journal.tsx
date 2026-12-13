import { useLayoutEffect, useRef, useState } from 'react'
import { Glyph, quill } from './Phone'

export type Entry = { id: string; title: string; description: string; done: boolean; parent?: string }

export function Journal({ entries }: { entries: Entry[] }) {
  const [done, complete] = useState(false)
  const [query, search] = useState('')
  const [group, filter] = useState('All')
  const [id, select] = useState<string | null>(null)
  const list = useRef<HTMLDivElement>(null)
  const offset = useRef(0)
  const q = query.trim().toLowerCase()
  const item = entries.find((e) => e.id === id)
  const matching = entries.filter((e) =>
    q ? (e.title + ' ' + e.description).toLowerCase().includes(q) : e.done === done,
  )
  const sections = ['Main', 'Side']
    .filter((key) => group === 'All' || key === group)
    .map((key) => ({
      key,
      results: matching.filter((e) => (key === 'Side' ? e.parent : !e.parent)),
    }))
  const visible = sections.flatMap((s) => s.results)
  useLayoutEffect(() => {
    if (list.current) list.current.scrollTop = id ? 0 : offset.current
  }, [id, done, query, group])
  const link = (e: Entry) => {
    const parent = entries.find((p) => p.id === e.parent)
    const count = e.parent ? 0 : entries.filter((p) => p.parent === e.id).length
    const info = [
      item || q ? (e.done ? 'Completed' : 'Active') : '',
      parent?.title,
      count ? count + ' side quest' + (count > 1 ? 's' : '') : '',
    ]
      .filter(Boolean)
      .join(' · ')
    return (
      <button
        className="mq-entry"
        key={e.id}
        onClick={() => {
          if (!item) offset.current = list.current?.scrollTop ?? 0
          select(e.id)
        }}
      >
        <Glyph
          d={e.done ? 'M4 12L10 18L20 6' : e.parent ? quill : 'M12 3A9 9 0 1 1 11.99 3ZM16 8L14 14L8 16L10 10Z'}
        />
        <span>
          {e.title}
          {info && <small>{info}</small>}
        </span>
        ›
      </button>
    )
  }
  if (item) {
    const i = visible.indexOf(item)
    const related = entries.filter((e) => e.id === item.parent || e.parent === id)
    return (
      <div className="mq-book">
        <button className="mq-back" onClick={() => select(null)}>
          ← Quest index
        </button>
        <div ref={list} className="mq-pages">
          <h4>
            {item.parent ? 'Side' : 'Main'} quest · {item.done ? 'Completed' : 'Active'}
          </h4>
          <h2>{item.title}</h2>
          <p>{item.description}</p>
          {!!related.length && <h4>{item.parent ? 'Main quest' : 'Side quests'}</h4>}
          {related.map(link)}
        </div>
        {i >= 0 && (
          <div className="mq-inline">
            <button disabled={!i} onClick={() => select(visible[i - 1].id)}>
              ‹ Previous
            </button>
            {i + 1} / {visible.length}
            <button disabled={i + 1 === visible.length} onClick={() => select(visible[i + 1].id)}>
              Next ›
            </button>
          </div>
        )}
      </div>
    )
  }
  return (
    <div className="mq-book">
      <div className="mq-pair">
        {[false, true].map((d) => (
          <button
            key={String(d)}
            aria-pressed={!q && d === done}
            onClick={() => {
              offset.current = 0
              complete(d)
              search('')
            }}
          >
            {d ? 'Completed' : 'Active'} {entries.filter((e) => e.done === d).length}
          </button>
        ))}
      </div>
      <input
        aria-label="Search journal"
        type="search"
        placeholder="Search all quests"
        value={query}
        onChange={(e) => {
          offset.current = 0
          search(e.target.value)
        }}
      />
      <div className="mq-inline">
        {['All', 'Main', 'Side'].map((k) => (
          <button
            key={k}
            aria-pressed={group === k}
            onClick={() => {
              offset.current = 0
              filter(k)
            }}
          >
            {group === k ? '◆ ' : ''}
            {k} quests
          </button>
        ))}
      </div>
      <div ref={list} className="mq-pages">
        {q && <small>{visible.length} results across both tabs</small>}
        {!visible.length && <p>{entries.length ? 'No matching quests.' : 'No discovered quests yet.'}</p>}
        {sections.map(
          ({ key, results }) =>
            results.length > 0 && (
              <section key={key}>
                <h4>
                  {key} quests · {results.length}
                </h4>
                {results.map(link)}
              </section>
            ),
        )}
      </div>
    </div>
  )
}
