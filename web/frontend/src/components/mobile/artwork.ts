// Each shipped icon is its own hashed asset. Vite bundles the URLs only.
// Match display names, including typographic apostrophes, without changing game data.
export type ArtKind = 'item' | 'spell' | 'feature'

const filenames = import.meta.glob<string>('../../assets/mobile/icons/*/*.webp', {
  eager: true,
  query: '?url&no-inline',
  import: 'default',
})
const normalize = (s: string) => s.toLowerCase().replace(/[^a-z0-9]/g, '')
const images = new Map<string, string>()
for (const [path, url] of Object.entries(filenames)) {
  const [kind, file] = path.split('/').slice(-2)
  images.set(kind + '/' + normalize(file.slice(0, -5)), url)
}

// Named spell variants in spell_repository.json and common save-file labels.
const aliases: Record<ArtKind, Map<string, string>> = {
  spell: new Map(
    Object.entries({
      melfsacidarrow: 'acidarrow',
      bigbyshand: 'arcanehand',
      nystulsmagicaura: 'arcanistsmagicaura',
      evardsblacktentacles: 'blacktentacles',
      mordenkainensfaithfulhound: 'faithfulhound',
      tensersfloatingdisk: 'floatingdisk',
      tashashideouslaughter: 'hideouslaughter',
      mordenkainensprivatesanctum: 'privatesanctum',
      otilukesresilientsphere: 'resilientsphere',
      leomundssecretchest: 'secretchest',
      rarystelepathicbond: 'telepathicbond',
      leomundstinyhut: 'tinyhut',
    }),
  ),
  item: new Map(
    Object.entries({
      moonlightcompass: 'moonlitcompass',
      healingpotion: 'potionofhealing',
      greaterhealingpotion: 'potionofgreaterhealing',
      superiorhealingpotion: 'potionofsuperiorhealing',
      supremehealingpotion: 'potionofsupremehealing',
      potionofhealinggreater: 'potionofgreaterhealing',
      potionofhealingsuperior: 'potionofsuperiorhealing',
      potionofhealingsupreme: 'potionofsupremehealing',
      arrow: 'arrows',
      bolt: 'bolts',
      crossbowbolts: 'bolts',
      crossbowbolt: 'bolts',
      studdedleather: 'studdedleatherarmor',
      leather: 'leatherarmor',
      hide: 'hidearmor',
      halfplate: 'halfplatearmor',
      plate: 'platearmor',
      splint: 'splintarmor',
      padded: 'paddedarmor',
      travellerscloak: 'travelerscloak',
      travelersclothes: 'clothestravelers',
      fineclothes: 'clothesfine',
      ration: 'rations',
      rations1day: 'rations',
      hemprope: 'rope',
      rope50feet: 'rope',
      silkenrope: 'rope',
      glassbottle: 'bottleglass',
      ironpot: 'potiron',
      hoodedlantern: 'lanternhooded',
      bullseyelantern: 'lanternbullseye',
      basicpoison: 'poisonbasic',
      thieveskit: 'thievestools',
      holysymbol: 'holysymbolamulet',
    }),
  ),
  feature: new Map(
    Object.entries({
      actionsurge: 'actionsurgeoneuse',
      indomitable: 'indomitableoneuse',
      mysticarcanum: 'mysticarcanumlevel6spell',
      dueling: 'fightingstyledueling',
      protection: 'fightingstyleprotection',
      fightingstyledefense: 'defense',
      fightingstylearchery: 'archery',
      fightingstylegreatweaponfighting: 'greatweaponfighting',
      fightingstyletwoweaponfighting: 'twoweaponfighting',
    }),
  ),
}

function lookup(group: ArtKind, id: string) {
  return images.get(group + '/' + id) ?? images.get(group + '/' + aliases[group].get(id))
}

export function artwork(name: string, group: ArtKind) {
  const id = normalize(name)
  const exact = lookup(group, id)
  if (exact) return exact
  if (group === 'item') {
    // Use a named quest scroll's own art first. Ordinary scrolls show the contained spell.
    const scroll = name.trim().match(/^(?:spell\s+)?scroll\b[\s:(–-]*(?:of\s+)?(.+)$/i)
    if (scroll) return lookup('spell', normalize(scroll[1]))
    const base = name.replace(/^\s*\+[1-3]\s+|\s*\+[1-3]\s*$/g, '')
    if (base !== name) return lookup('item', normalize(base))
  }
  if (group === 'feature' && name.includes('(')) return lookup('feature', normalize(name.split('(')[0]))
  return undefined
}
