import { capitalizeWords, formatModifier, type SpellcastingView } from '../sheet/characterData'

export function SpellResources({
  casting,
  slots,
  spellCount,
}: {
  casting: SpellcastingView
  slots: { level: number; current: number; max: number }[]
  spellCount: number
}) {
  const availableLevels = slots.filter((slot) => slot.max > 0)
  const jump = (level: number) => {
    const heading = document.getElementById('mq-level-' + level)
    heading?.focus({ preventScroll: true })
    heading?.scrollIntoView({ block: 'start' })
  }
  return (
    <section className="mq-casting" aria-label="Spellcasting resources">
      <div className="mq-caster">
        <strong>{casting.ability ? capitalizeWords(casting.ability) : 'Spellcaster'}</strong>
        {casting.saveDC !== null && (
          <span>
            Save DC <b>{casting.saveDC}</b>
          </span>
        )}
        {casting.attackBonus !== null && (
          <span>
            Attack <b>{formatModifier(casting.attackBonus)}</b>
          </span>
        )}
      </div>
      <p>
        {spellCount} {spellCount === 1 ? 'spell' : 'spells'}
        {casting.prepared.length > 0 && ' · ' + new Set(casting.prepared).size + ' prepared'}
      </p>
      {availableLevels.length > 0 && (
        <div className="mq-slots">
          {availableLevels.map(({ level, current, max }) => {
            const linked = casting.levels.some((group) => group.levelIndex === level)
            const count = (
              <>
                <span>Level {level}</span>
                <b>
                  {current}/{max}
                </b>
                {max <= 9 && Number.isInteger(max) && (
                  <span className="mq-pips" aria-hidden="true">
                    {Array.from({ length: max }, (_, i) => (
                      <i key={i} data-filled={i < current} />
                    ))}
                  </span>
                )}
              </>
            )
            const label = 'Level ' + level + ' spell slots: ' + current + ' of ' + max + ' available'
            return linked ? (
              <button
                type="button"
                key={level}
                aria-label={label + '. Show spells'}
                aria-controls={'mq-level-' + level}
                onClick={() => jump(level)}
              >
                {count}
                <span aria-hidden="true">↓</span>
              </button>
            ) : (
              <span role="group" aria-label={label} key={level}>
                {count}
              </span>
            )
          })}
        </div>
      )}
    </section>
  )
}
