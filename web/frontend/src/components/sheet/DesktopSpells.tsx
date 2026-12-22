import { useRef, type ReactNode } from 'react'
import { EmberInspection } from './EmberInspection'
import { CatalogIcon } from '../mobile/CatalogIcon'
import { type ArtKind } from '../mobile/artwork'
import { ItemDetails, SheetOwner, type SpellReference } from './DesktopPack'
import { SpellDetails } from './spellDetails'
import { spellKey } from './spellKey'
import { SpellcastingSummary } from './SpellcastingSummary'
import { arr, num, rec, str, type EquipmentItem, type SpellcastingView } from './characterData'

type Entry = { name: string; kind: ArtKind; sub: string; note: string; details: ReactNode; type?: string }
type Group = { id: string; title: string; entries: Entry[] }

export function DesktopSpells({ data, view, magic, reference, retry }: {
  data: Record<string, unknown>
  view: SpellcastingView | null
  magic: EquipmentItem[]
  reference: SpellReference
  retry?: () => void
}) {
  const dock = useRef<HTMLElement>(null)
  const groups: Group[] = (view?.levels ?? []).map(level => ({
    id: 'mq-level-' + level.levelIndex,
    title: level.levelName,
    entries: level.spells.map(name => {
      const detail = reference[spellKey(name)] ?? reference[name.toLowerCase().replace(/['\s/-]+/g, '_')]
      return {
        name, kind: 'spell',
        sub: [view?.prepared.includes(name) && 'Prepared', str(detail?.casting_time)].filter(Boolean).join(' · '),
        note: detail?.concentration ? 'Concentration' : str(detail?.duration),
        details: <SpellDetails detail={detail} fallbackName={name} />,
      }
    }),
  }))
  const features = arr(data.classFeatures).map(rec).filter(f => !!f)
  if (features.length) groups.push({
    id: 'class-abilities', title: 'Class abilities',
    entries: features.map(f => {
      const usage = rec(f.usage)
      const limited = usage && num(usage.max) > 0 && typeof usage.current === 'number'
      const sub = limited ? usage.current + ' of ' + usage.max + ' left' : str(f.duration)
      const note = str(usage?.refreshOn).replace(/([a-z])([A-Z])/g, '$1 $2').toLowerCase()
      return {
        name: str(f.name, 'Class feature'), kind: 'feature', sub, note,
        details: <><small>{[sub, note].filter(Boolean).join(' · ')}</small><p>{str(f.description, 'No description available.')}</p></>,
      }
    }),
  })
  if (magic.length) groups.push({
    id: 'magic-items', title: 'Magic items',
    entries: magic.map(item => ({
      name: item.name, kind: 'item', type: item.type, sub: item.quantity + ' carried',
      note: item.charges ? item.charges.current + '/' + item.charges.max + ' charges' : item.subtype || item.type,
      details: <ItemDetails item={item} reference={reference} />,
    })),
  })
  const rows = groups.map(group => ({ ...group, entries: group.entries.map((entry, i) => ({
    ...entry, id: group.id + ':' + entry.name + ':' + i,
  })) }))
  const entries = rows.flatMap(group => group.entries)
  const current = entries[0]
  function jump(id: string) {
    const header = document.getElementById(id)
    header?.focus({ preventScroll: true })
    header?.scrollIntoView({ block: 'start' })
  }
  return <>
    <div className="desk-index">
      <SheetOwner data={data} />
      {view && <><h4>Spellcasting</h4><SpellcastingSummary compact data={data} casting={view} /></>}
      <h4>Spellbook</h4>
      {groups.map(group => <button key={group.id} onClick={() => jump(group.id)}>{group.title}<span>{group.entries.length}</span></button>)}
    </div>
    <div className="desk-list desk-book">
      {retry && <p role="status">Spell reference unavailable. <button onClick={retry}>Retry details</button></p>}
      {!view && <p className="neq-no-spells" role="status">This character does not have spellcasting abilities.</p>}
      {rows.map(group => <section key={group.id}>
        <h4 tabIndex={-1} id={group.id}>{group.title}</h4>
        {group.entries.map(entry => <EmberInspection key={entry.id} dock={dock} label={entry.name} triggerContent={<>
          <CatalogIcon name={entry.name} kind={entry.kind} type={entry.type} />
          <span>{entry.name}<small>{entry.sub}</small></span>
          <span>{entry.note}</span>›
        </>}><CatalogIcon name={entry.name} kind={entry.kind} type={entry.type} />{entry.details}</EmberInspection>)}
      </section>)}
      {!magic.length && <p>No magical items found</p>}
    </div>
    <aside ref={dock} className="desk-detail desk-inspector">
      <h2>{current?.kind === 'feature' ? 'Ability' : current?.kind === 'item' ? 'Item' : 'Spell'} details</h2>
      {current && <>
        <CatalogIcon name={current.name} kind={current.kind} type={current.type} />
        {current.kind !== 'spell' && <h3>{current.name}</h3>}
        {current.details}
      </>}
    </aside>
  </>
}
