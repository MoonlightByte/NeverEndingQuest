import { useRef, type RefObject } from 'react'
import { usePlayer } from '../../stores'
import { CatalogIcon } from '../mobile/CatalogIcon'
import { Portrait } from './CharacterSheet'
import { EmberInspection } from './EmberInspection'
import { EmberCurrency } from './EmberCurrency'
import { EquipmentDetails } from './EquipmentDetails'
import { useInventoryView } from './InventoryViewState'
import { SpellDetails } from './spellDetails'
import { spellKey } from './spellKey'
import { matchesCategory, str, type Currency, type EquipmentItem, type InventorySort } from './characterData'

const groups = [
  ['', 'All items'], ['equipped', 'Equipped'], ['weapon', 'Weapons'], ['armor', 'Armor'],
  ['consumable', 'Consumables'], ['magical', 'Magic items'], ['ammo', 'Ammunition'], ['gear', 'Gear'],
]

export function SheetOwner({ data }: { data: Record<string, unknown> }) {
  const name = str(data.name)
  if (!name) return null
  return <div className="desk-owner">
    <Portrait key={name} name={name} />
    <div><strong>{name}</strong>
      {[data.level ? 'Level ' + data.level : '', str(data.race), str(data.class)].filter(Boolean).join(' ')}
      <div>{[str(data.background), str(data.alignment)].filter(Boolean).join(' · ')}</div>
    </div>
  </div>
}

export type SpellReference = Record<string, Record<string, unknown>>
export function ItemDetails({ item, reference }: { item: EquipmentItem; reference: SpellReference }) {
  const scroll = /scroll/i.test(item.type + ' ' + item.subtype)
  return <>
    <EquipmentDetails item={item} />
    {scroll && <SpellDetails detail={reference[spellKey(item.name.replace(/^scroll\s+(of\s+)?/i, ''))]} fallbackName={item.name} />}
  </>
}

export function DesktopPack({ items, visible, currency, openStorage, reference, sorts, section }: {
  items: EquipmentItem[]
  visible: EquipmentItem[]
  currency: Currency
  openStorage: () => void
  reference: SpellReference
  sorts: ReadonlyArray<{ value: InventorySort; label: string }>
  section: RefObject<HTMLElement | null>
}) {
  const { view, setView } = useInventoryView()
  const owner = usePlayer(s => s.inventory)
  const dock = useRef<HTMLElement>(null)
  const ids = new Map(items.map((item, i) => [item, item.name + ':' + i]))
  const selected = visible[0]
  const update = (change: Partial<typeof view>) => {
    setView(previous => ({ ...previous, ...change, scrollTop: 0 }))
    if (section.current) section.current.scrollTop = 0
  }

  return <>
    <div className="desk-index">
      {owner && <SheetOwner data={owner} />}
      <EmberCurrency currency={currency} />
      <h4>Browse</h4>
      {groups.map(([key, label]) => <button key={key} aria-pressed={view.category === key} onClick={() => update({ category: key })}>
        {label}<span>{items.filter(item => matchesCategory(item, key)).length}</span>
      </button>)}
      <h4>Storage</h4>
      <button onClick={openStorage}>View Player Storage <span>›</span></button>
    </div>
    <div className="desk-list">
      <div className="desk-find">
        <input type="search" aria-label="Search items" placeholder="Find an item…" value={view.query} onChange={e => update({ query: e.target.value })} />
        <select aria-label="Sort inventory" value={view.sortTouched ? view.sort : ''} onChange={e => update({ sort: e.target.value as InventorySort, sortTouched: true })}>
          <option value="" disabled>Sort by</option>
          {sorts.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
        </select>
        <button onClick={() => update({ sort: 'name-asc', sortTouched: false, query: '', category: '' })}>Clear</button>
      </div>
      <section ref={section} className="desk-items" onScroll={e => {
        const scrollTop = e.currentTarget.scrollTop
        setView(previous => ({ ...previous, scrollTop }))
      }}>
        <div className="pack-row pack-head"><span>Item</span><span>Type</span><span>Qty</span><span>Status</span><span>Charges</span></div>
        {visible.map(item => <EmberInspection key={ids.get(item)} dock={dock} label={item.name} className="pack-row" triggerContent={<>
          <span><CatalogIcon name={item.name} type={item.type} />{item.name}</span>
          <span>{item.type}</span><span>{item.quantity}</span>
          <span data-equipped={item.equipped}>{item.equipped ? '✓ Equipped' : 'Carried'}</span>
          <span>{item.charges ? item.charges.current + '/' + item.charges.max : '—'}</span>
        </>}><CatalogIcon name={item.name} type={item.type} /><ItemDetails item={item} reference={reference} /></EmberInspection>)}
        {!selected && <p role="status">{items.length ? 'No items match the filter' : 'No equipment'}</p>}
      </section>
    </div>
    <aside ref={dock} className="desk-detail desk-inspector">
      <h2>Item details</h2>
      {selected && <>
        <CatalogIcon name={selected.name} type={selected.type} />
        <h3>{selected.name}</h3>
        <ItemDetails item={selected} reference={reference} />
      </>}
    </aside>
  </>
}
