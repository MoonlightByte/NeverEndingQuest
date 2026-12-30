import { createContext, useContext, useEffect, useLayoutEffect, useState, useSyncExternalStore } from 'react'
import type { SheetTab } from '../sheet/sheetRequests'
import { useSession } from '../../stores'

export type Page = SheetTab | 'story' | 'dice'
type Preferences = { size: number; sizeChosen: boolean; spacious: boolean; original: boolean }
export const defaults: Preferences = { size: 17, sizeChosen: false, spacious: false, original: false }
function readPrefs() {
  try {
    const p = JSON.parse(localStorage.getItem('neq.phone.reading') || '{}')
    // Older clients saved 16px even when the player never opened the settings.
    // Only a non-default legacy size is evidence of a prior choice.
    const sizeChosen = [15, 16, 17, 18, 20, 22].includes(p.size) &&
      (p.sizeChosen === true || (p.sizeChosen === undefined && p.size !== 16 && p.size !== 15))
    return {
      size: sizeChosen ? p.size : defaults.size,
      sizeChosen,
      spacious: !!p.spacious,
      original: !!p.original,
    }
  } catch {
    return defaults
  }
}
const query = '(max-width: 760px), (max-width: 1023px) and (max-height: 540px) and (orientation: landscape)'
const forced =
  typeof window !== 'undefined' && new URLSearchParams(window.location.search).get('ui') === 'mobile'
function snapshot() {
  return forced || !!window.matchMedia?.(query).matches
}
function subscribe(update: () => void) {
  const media = window.matchMedia?.(query)
  media?.addEventListener('change', update)
  return () => media?.removeEventListener('change', update)
}

export function usePhoneLayout() {
  const active = useSyncExternalStore(subscribe, snapshot, () => false)
  const [page, go] = useState<Page>('story')
  const [partyOpen, setPartyOpen] = useState(false)
  const [reading, setReading] = useState(readPrefs)
  const instance = useSession((s) => s.serverInstanceId)
  useEffect(() => {
    go('story')
    setPartyOpen(false)
  }, [instance, active])
  useLayoutEffect(() => {
    if (!active) return
    const body = document.body
    const theme = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]')
    const originalColor = theme?.content
    if (theme) theme.content = '#191819'
    body.dataset.phone = 'true'
    const fit = () => {
      const screen = window.visualViewport
      if (!screen || screen.scale !== 1) return
      body.style.setProperty('--mq-height', screen.height + 'px')
      body.style.setProperty('--mq-top', screen.offsetTop + 'px')
    }
    fit()
    window.visualViewport?.addEventListener('resize', fit)
    window.visualViewport?.addEventListener('scroll', fit)
    return () => {
      if (theme && originalColor) theme.content = originalColor
      delete body.dataset.phone
      window.visualViewport?.removeEventListener('resize', fit)
      window.visualViewport?.removeEventListener('scroll', fit)
      body.style.removeProperty('--mq-height')
      body.style.removeProperty('--mq-top')
    }
  }, [active])
  useLayoutEffect(() => {
    if (!active) return
    document.body.style.setProperty('--mq-text', reading.size + 'px')
    document.body.style.setProperty('--mq-leading', reading.spacious ? '1.68' : '1.4')
    try {
      localStorage.setItem('neq.phone.reading', JSON.stringify(reading))
    } catch {
      /* private storage */
    }
    return () => {
      document.body.style.removeProperty('--mq-text')
      document.body.style.removeProperty('--mq-leading')
    }
  }, [active, reading])
  return { active, page, go, reading, setReading, partyOpen, setPartyOpen }
}
export const PhoneContext = createContext<ReturnType<typeof usePhoneLayout> | null>(null)
export const usePhone = () => useContext(PhoneContext)
