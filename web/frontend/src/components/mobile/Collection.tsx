import type { ReactNode } from 'react'
import { currencyOf, arr, rec, str, num } from '../sheet/characterData'

function Tile({ id }: { id: number }) {
  return (
    <i
      className="mq-tile"
      aria-hidden="true"
      style={{ backgroundPosition: ((id % 4) * 100) / 3 + '% ' + (Math.floor(id / 4) * 100) / 3 + '%' }}
    />
  )
}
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
  magic,
}: {
  name: string
  kind: string
  sub?: string
  children: ReactNode
  magic?: boolean
}) {
  const t = kind.toLowerCase()
  const art = magic
    ? /heal|cure/i.test(name)
      ? 9
      : /mark/i.test(name)
        ? 8
        : /feature/.test(t)
          ? 10
          : 11
    : /armor/.test(t)
      ? 0
      : /cloak/i.test(name)
        ? 1
        : /rope/i.test(name)
          ? 3
          : /torch/i.test(name)
            ? 4
            : /potion|consumable/.test(t)
              ? 2
              : /scroll|magic/.test(t)
                ? 11
                : 5
  return (
    <details className="mq-item">
      <summary>
        <Tile id={art} />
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
            ? [u.current + ' of ' + u.max + ' left', str(u.refreshOn)]
            : []
        return (
          <Item
            key={i}
            name={str(f.name, 'Class feature')}
            kind="feature"
            magic
            sub={[...count, str(f.duration)].filter(Boolean).join(' · ')}
          >
            {str(f.description, 'No description available.')}
          </Item>
        )
      })}
    </section>
  )
}
