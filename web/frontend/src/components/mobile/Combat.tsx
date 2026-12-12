import { useLayoutEffect, useRef, type ReactNode } from 'react'
import type { Combatant, InitiativeState } from '../../stores'
import { asNumber, asString } from '../party/media'
import { usePhone } from './phoneContext'

export function CombatStrip({
  state,
  current,
  processing,
  children,
}: {
  state: InitiativeState
  current?: Combatant
  processing: boolean
  children: ReactNode
}) {
  const round = state.round > 0 ? state.round : 1
  const enemies = state.combatants.filter((actor) => actor.type === 'enemy' && !actor.downed).length
  const name = asString(current?.name)?.replaceAll('_', ' ')
  const mine =
    !processing &&
    (current?.controller === 'human' || (current?.isCurrent === undefined && current?.type === 'player'))
  const turn = mine
    ? 'Your turn'
    : name
      ? name + '’s turn'
      : state.combatants.length
        ? 'Initiative order'
        : 'Awaiting initiative'
  const strip = useRef<HTMLElement>(null)
  const page = usePhone()?.page
  const order = state.combatants.map((actor) => actor.combatantId ?? actor.name).join('|')

  const position = current ? state.combatants.indexOf(current) : -1

  useLayoutEffect(() => {
    const rail = strip.current?.querySelector<HTMLElement>('.neq-chip-scroller')
    const actor = rail?.querySelector<HTMLElement>('[aria-current="step"]')
    if (!rail || !actor || page !== 'story') return
    // Never scroll Story or steal focus from the player's draft.
    let lastOffset = rail.scrollLeft
    const reveal = () => {
      const frame = rail.getBoundingClientRect()
      const chip = actor.getBoundingClientRect()
      if (chip.left < frame.left || chip.right > frame.right) {
        rail.scrollLeft += chip.left - frame.left + (chip.width - frame.width) / 2
      }
      lastOffset = rail.scrollLeft
    }
    reveal()
    // Arrow buttons can narrow the rail after the initial scroll. Adjust
    // again unless the reader has scrolled away to inspect another actor.
    const observer =
      typeof ResizeObserver === 'undefined'
        ? null
        : new ResizeObserver(() => {
            if (rail.scrollLeft === lastOffset) reveal()
          })
    observer?.observe(rail)
    window.addEventListener('resize', reveal)
    return () => {
      observer?.disconnect()
      window.removeEventListener('resize', reveal)
    }
  }, [page, order, position, round])

  return (
    <section className="mq-battle" aria-label={'Combat, round ' + round} ref={strip}>
      <div className="mq-turn-line">
        <strong>
          <svg
            viewBox="0 0 24 24"
            width="17"
            height="17"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.7"
            strokeLinejoin="round"
            aria-hidden="true"
          >
            <path d="M3 2l4 1 12 13-3 3L3 6Zm18 0-4 1-4 5 3 3 5-5ZM8 13l-3 3 3 3 3-3M3 14l7 7m4 0 7-7M3 21l3-3m12 0 3 3" />
          </svg>
          Round {round}
        </strong>
        <span role="status" aria-atomic="true" data-enemy={current?.type === 'enemy'}>
          {turn}
        </span>
        {state.combatants.length > 0 && (
          <span>
            {enemies} {enemies === 1 ? 'enemy' : 'enemies'}
          </span>
        )}
      </div>
      {children}
    </section>
  )
}

export function CombatPortrait({
  name,
  thumb,
  stats,
  score,
  down,
}: {
  name: string
  thumb: string | null
  stats: Combatant
  score?: number
  down: boolean
}) {
  const hp = asNumber(stats.currentHp) ?? asNumber(stats.hitPoints)
  const max = asNumber(stats.maxHp) ?? asNumber(stats.maxHitPoints)
  const ratio =
    hp !== undefined && max !== undefined && max > 0 ? Math.max(0, Math.min(1, hp / max)) : undefined
  // Keep identifying numbers visible even when the name needs truncating.
  const suffix = name.match(/\s*\d+$/)?.[0] ?? ''
  return (
    <>
      <span className="mq-token">
        <span className="mq-face">{thumb ? <img src={thumb} alt="" /> : name[0]}</span>
        {score !== undefined && <b>{score}</b>}
      </span>
      <span className="mq-turn-name">
        <span>{name.slice(0, name.length - suffix.length)}</span>
        {suffix}
      </span>
      {down ? (
        <span className="mq-downed">Down</span>
      ) : (
        ratio !== undefined && (
          <span className="mq-life" aria-hidden="true">
            <i style={{ width: ratio * 100 + '%' }} />
          </span>
        )
      )}
    </>
  )
}
