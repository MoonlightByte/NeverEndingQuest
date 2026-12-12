import { useState } from 'react'
import { artwork, type ArtKind } from './artwork'

export function Tile({ id }: { id: number }) {
  return (
    <i
      className="mq-tile"
      aria-hidden="true"
      style={{ backgroundPosition: ((id % 4) * 100) / 3 + '% ' + (Math.floor(id / 4) * 100) / 3 + '%' }}
    />
  )
}

function fallback(kind: ArtKind, type: string) {
  if (kind === 'spell') return 11
  if (kind === 'feature') return 10
  if (/armor/i.test(type)) return 0
  if (/potion|consumable/i.test(type)) return 2
  if (/scroll|magic/i.test(type)) return 11
  return 5
}

export function CatalogIcon({
  name,
  kind = 'item',
  type = '',
}: {
  name: string
  kind?: ArtKind
  type?: string
}) {
  const src = artwork(name, kind)
  const [broken, setBroken] = useState<string>()
  if (!src || src === broken) return <Tile id={fallback(kind, type)} />
  return (
    <img
      className="mq-tile"
      src={src}
      alt=""
      width="48"
      height="48"
      loading="lazy"
      decoding="async"
      onError={() => setBroken(src)}
    />
  )
}
