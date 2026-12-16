import type { ReactNode } from 'react'
import { currencyOf, arr, rec, str, num } from '../sheet/characterData'

import { CatalogIcon, Tile } from './CatalogIcon'
import type { ArtKind } from './artwork'

export function Coins({ data }: { data: Record<string, unknown> }) {
  const currency = currencyOf(data)
  return (
    <div className="mq-coins">
      {(['gold', 'silver', 'copper'] as const).map((key, i) => (
        <div key={key}>
          <Tile id={12 + i} />
          <span>
            {currency[key]}
            <small>{key}</small>
          </span>
        </div>
      ))}
    </div>
  )
}

export function Item({
  name,
  kind,
  sub,
  children,
  type,
}: {
  name: string
  kind?: ArtKind
  sub?: string
  children: ReactNode
  type?: string
}) {
  return (
    <details className="mq-item">
      <summary>
        <CatalogIcon name={name} kind={kind} type={type} />
        <span>
          {name}
          {sub && <small>{sub}</small>}
        </span>
      </summary>
      <div className="mq-inside">{children}</div>
    </details>
  )
}

export function Features({ data }: { data: Record<string, unknown> }) {
  const list = arr(data.classFeatures)
    .map(rec)
    .filter((v) => !!v)
  if (!list.length) return null
  return (
    <section>
      <h4>Class abilities</h4>
      {list.map((f, i) => {
        const u = rec(f.usage)
        const count =
          u && num(u.max) > 0 && typeof u.current === 'number'
            ? [u.current + ' of ' + u.max + ' left', str(u.refreshOn).replace(/([a-z])([A-Z])/g, '$1 $2').toLowerCase()]
            : []
        return (
          <Item
            key={i}
            name={str(f.name, 'Class feature')}
            kind="feature"
            sub={[...count, str(f.duration)].filter(Boolean).join(' · ')}
          >
            {str(f.description, 'No description available.')}
          </Item>
        )
      })}
    </section>
  )
}
