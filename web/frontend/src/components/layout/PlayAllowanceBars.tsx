import { useAllowance } from '../../stores/allowance'
import { allowanceShown, barLine } from './allowanceText'
import type { PlayAllowancePeriod } from '../../contract/events'

/**
 * #2072: the day and week bars at the top of the play page, each filled to the share used. Driven by the data only: shown when a hosted
 * world's read says the player is limited; a player on their own key and every local page show nothing.
 * From 80 percent and from 95 percent the bar changes its colour, and also its stripes, its height and the weight of its
 * words, so that nobody has to tell the colours apart.
 */
const LOOK = {
  plenty: { height: 6, fill: '#4caf50', words: 'text-secondary' },
  low: { height: 8, fill: 'repeating-linear-gradient(135deg, var(--ember-brass, #ffd174) 0 8px, transparent 8px 10px)', words: 'text-primary' },
  last: { height: 10, fill: 'repeating-linear-gradient(135deg, var(--ember-status-fail, #ff957a) 0 4px, transparent 4px 6px)', words: 'font-bold text-primary' },
}

function Bar({ period, value }: { period: 'day' | 'week'; value: PlayAllowancePeriod }) {
  const line = barLine(period, value)
  const used = Math.round(Math.min(1, Math.max(0, value.used_fraction)) * 100)
  const level = value.used_fraction >= 0.95 ? 'last' : value.used_fraction >= 0.8 ? 'low' : 'plenty'
  const look = LOOK[level]
  return (
    <div data-level={level} className="neq-allowance-bar flex min-w-0 flex-1 flex-col gap-1">
      <span className={`font-chrome text-xs ${look.words}`}>{line}</span>
      <div role="progressbar" aria-label={line} aria-valuemin={0} aria-valuemax={100} aria-valuenow={used}
        className="w-full overflow-hidden rounded bg-[#444]" style={{ height: look.height }}>
        <div className="h-full rounded" style={{ width: `${used}%`, background: look.fill }} />
      </div>
    </div>
  )
}

export function PlayAllowanceBars() {
  const value = useAllowance((s) => s.value)
  if (!allowanceShown(value)) return null
  return (
    <div className="neq-allowance-bars flex flex-wrap gap-x-6 gap-y-2 border-b border-card bg-panel px-5 py-2" data-testid="play-allowance">
      <Bar period="day" value={value.day} />
      <Bar period="week" value={value.week} />
    </div>
  )
}
