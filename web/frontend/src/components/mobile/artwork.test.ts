import { describe, expect, it } from 'vitest'
import { artwork, type ArtKind } from './artwork'

describe('mobile artwork', () => {
  it('gives every shipped file its own reachable icon, including repeated names in different groups', () => {
    const files = import.meta.glob<string>('../../assets/mobile/icons/*/*.webp', {
      eager: true,
      query: '?url&no-inline',
      import: 'default',
    })
    const urls = new Set<string>()
    for (const [path, url] of Object.entries(files)) {
      const [group, file] = path.split('/').slice(-2)
      expect(artwork(file.slice(0, -5).replaceAll('-', ' '), group as ArtKind), path).toBe(url)
      urls.add(url)
    }
    expect(urls.size).toBe(Object.keys(files).length)
    expect(artwork('Shield', 'item')).not.toBe(artwork('Shield', 'spell'))
    expect(artwork('Darkvision', 'feature')).not.toBe(artwork('Darkvision', 'spell'))
  })
  it('uses spell art for ordinary scrolls and respects named module objects', () => {
    const acid = artwork('Acid Arrow', 'spell')
    expect(acid).toBeTruthy()
    expect(artwork('Scroll of Melf’s Acid Arrow', 'item')).toBe(acid)
    expect(artwork("Melf's Acid Arrow", 'spell')).toBe(acid)
    expect(artwork('Scroll of Goodberry', 'item')).toBe(artwork('Goodberry', 'spell'))
    expect(artwork('Spell Scroll of Gentle Repose', 'item')).toBeTruthy()
    expect(artwork('Spell Scroll of Gentle Repose', 'item')).not.toBe(artwork('Gentle Repose', 'spell'))
    expect(artwork('Moonlight Compass', 'item')).toBeTruthy()
    expect(artwork('Moonlight Compass', 'item')).toBe(artwork('Moonlit Compass', 'item'))
  })
  it('preserves distinct potion strengths, equipment and abilities', () => {
    const items = [
      'Potion of Healing',
      'Potion of Greater Healing',
      'Potion of Superior Healing',
      'Potion of Supreme Healing',
      'Potion of Invisibility',
      'Maul',
      'Javelin',
      'Leather Armor',
      'Studded Leather Armor',
    ]
    const urls = items.map((name) => artwork(name, 'item'))
    expect(urls.every(Boolean)).toBe(true)
    expect(new Set(urls).size).toBe(items.length)
    expect(artwork('+1 Javelin', 'item')).toBe(artwork('Javelin', 'item'))
    expect(artwork('Rage', 'feature')).not.toBe(artwork('Unarmored Defense', 'feature'))
    expect(artwork('Action Surge', 'feature')).toBeTruthy()
    expect(artwork('Unknown Mark of Healing', 'item')).toBeUndefined()
  })
})
