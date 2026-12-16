import { usePhone } from './phoneContext'
import { useEffect, useRef, useState } from 'react'
import { useComposerGating } from '../../modes/useComposerGating'
import { useRulesRoll } from '../../stores/rulesRoll'
import { useSession } from '../../stores'
import { emitC } from '../../services/socket'
import type { RulesRollPrompt } from '../../contract/events'
import { formatFreeRolls, freeRollDice, rollDie, type TrayDie, type useDiceRolls } from '../log/DiceStrip'
import { paintCheck, paintRoll } from './crystal'

function Table({
  dice,
  check = false,
  animate = false,
  onFinish,
}: {
  dice: TrayDie[]
  check?: boolean
  animate?: boolean
  onFinish?: () => void
}) {
  const ref = useRef<HTMLCanvasElement>(null)
  const signature = JSON.stringify(dice)
  const end = useRef(onFinish)
  useEffect(() => {
    end.current = onFinish
  })
  useEffect(() => {
    const canvas = ref.current
    if (!canvas?.getContext('2d')) {
      if (animate) end.current?.()
      return
    }
    const pool = (JSON.parse(signature) as TrayDie[]).map((d) => ({ s: d.sides, v: d.face || '✧' }))
    const values = pool.map((d) => Number(d.v))
    const skip = !animate || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
    const start = performance.now()
    let frame = 0
    function step(now: number) {
      if (!canvas) return
      const t = skip ? 1 : Math.min(1, Math.max(0, now - start) / 2450)
      if (check) paintCheck(canvas, values, t)
      else paintRoll(canvas, pool, t)
      if (t < 1) frame = requestAnimationFrame(step)
      else if (animate) end.current?.()
    }
    step(start)
    return () => cancelAnimationFrame(frame)
  }, [signature, animate, check])
  return <canvas ref={ref} aria-hidden="true" width={check ? 1200 : 840} height={check ? 282 : 520} />
}

const valid = (text: string) => /^\d{1,2}$/.test(text) && Number(text) >= 1 && Number(text) <= 20

export function MobileCheck({ prompt }: { prompt: RulesRollPrompt }) {
  const { canSend } = useComposerGating()
  const quick = useRulesRoll((s) => s.quickFaces)
  const [open, setOpen] = useState(false)
  const [manual, setManual] = useState(false)
  const [values, setValues] = useState<string[]>([])
  const [turn, setTurn] = useState(0)
  const [rolling, setRolling] = useState(false)
  const [sent, setSent] = useState(false)
  const guard = useRef(false)
  const connected = useSession((s) => s.connected)
  useEffect(() => {
    // A fresh server prompt can re-open a check after a rejected submission.
    guard.current = false
    setSent(false)
    if (!connected || prompt.submitted) setRolling(false)
  }, [connected, prompt])
  const locked = sent || !connected || !canSend || prompt.submitted || rolling
  const pair = prompt.faces === 2
  const entries = Array.from({ length: prompt.faces }, (_, i) => values[i] || '')
  const send = (faces: number[] | null) => {
    const current = useRulesRoll.getState().prompt
    if (
      locked ||
      guard.current ||
      current?.id !== prompt.id ||
      current.submitted ||
      !useSession.getState().connected
    )
      return
    if (faces && (faces.length !== current.faces || !faces.every((v) => valid(String(v))))) return
    guard.current = true
    setSent(true)
    emitC('submit_check_roll', { id: prompt.id, faces })
  }
  const roll = () => {
    if (locked) return
    const store = useRulesRoll.getState()
    store.clearQuickFaces()
    for (let i = 0; i < prompt.faces; ++i) store.addQuickFace(rollDie(20))
    setOpen(false)
    setRolling(true)
    setTurn((t) => t + 1)
  }
  if (sent || prompt.submitted)
    return (
      <div className="mq-check" role="status">
        {prompt.label} · Resolving…
      </div>
    )
  if (quick.length === prompt.faces && quick.length > 0)
    return (
      <div className="mq-check mq-result">
        <Table
          key={turn}
          dice={quick.map((face) => ({ sides: 20, face }))}
          check
          animate={rolling}
          onFinish={() => setRolling(false)}
        />
        {rolling ? (
          <span className="sr-only" role="status">
            Rolling…
          </span>
        ) : (
          <div>
            <button
              className="mq-inline"
              aria-label={prompt.label + ' · ' + quick.join(' and ') + '. Discard and show other roll options'}
              onClick={() => {
                useRulesRoll.getState().clearQuickFaces()
                setOpen(true)
              }}
            >
              <span>{prompt.label} ⌄</span>
              <strong aria-live="polite">{quick.join(' & ')}</strong>
            </button>
            <div className="mq-pair">
              <button disabled={locked} onClick={roll}>
                Reroll
              </button>
              <button className="mq-gold" disabled={locked} onClick={() => send(quick)}>
                Use {pair ? 'rolls' : 'roll'}
              </button>
            </div>
          </div>
        )}
      </div>
    )
  return (
    <section className="mq-check" aria-label="Requested check">
      <div className="mq-inline">
        <button className="mq-request" aria-expanded={open} onClick={() => setOpen(!open)}>
          <Table dice={[{ sides: 20, face: 0 }]} />
          <span>
            {prompt.label} ⌄
            <small>
              {prompt.characterName} · {pair ? prompt.netMode : 'd20'}
              {prompt.dc != null && ' · DC ' + prompt.dc}
            </small>
          </span>
        </button>
        <button disabled={locked} className="mq-gold" onClick={roll}>
          Roll {pair ? '2' : ''}d20
        </button>
      </div>
      {open && (
        <div className="mq-options">
          {prompt.reason && <p>{prompt.reason}</p>}
          <small>
            Bonuses apply automatically.
            {(Array.isArray(prompt.dice) ? prompt.dice : []).map(
              (d, i) =>
                Number.isInteger(d?.count) &&
                d.count > 0 &&
                Number.isInteger(d?.sides) &&
                d.sides > 0 &&
                typeof d.name === 'string' && (
                  <span key={i}>
                    {' '}
                    The game rolls {d.count}d{d.sides} for {d.name}.
                  </span>
                ),
            )}
          </small>
          {manual && (
            <form
              onSubmit={(e) => {
                e.preventDefault()
                send(entries.map(Number))
              }}
            >
              <div className="mq-pair">
                {entries.map((v, i) => (
                  <input
                    key={i}
                    disabled={locked}
                    inputMode="numeric"
                    value={v}
                    maxLength={2}
                    placeholder="1–20"
                    aria-label={'Die ' + (i + 1)}
                    aria-invalid={!!v && !valid(v)}
                    onChange={(e) => setValues(entries.map((n, j) => (j === i ? e.target.value : n)))}
                  />
                ))}
                <button className="mq-gold" disabled={locked || !entries.every(valid)}>
                  Submit
                </button>
              </div>
              <small role="status">
                {entries.some((v) => v && !valid(v)) && 'Each die must be a whole number from 1 to 20.'}
              </small>
            </form>
          )}
          <div className="mq-pair">
            <button disabled={locked} onClick={() => send(null)}>
              Roll for me
            </button>
            <button aria-expanded={manual} onClick={() => setManual(!manual)}>
              {manual ? 'Hide inputs' : 'Use my dice'}
            </button>
          </div>
          <small>Roll for me sends the check to the game immediately.</small>
        </div>
      )}
    </section>
  )
}

function Step({
  label,
  value,
  change,
  low,
  high,
}: {
  label: string
  value: number
  change: (value: number) => void
  low: number
  high: number
}) {
  return (
    <div className="mq-step">
      <span>{label}</span>
      <button aria-label={'Decrease ' + label} disabled={value <= low} onClick={() => change(value - 1)}>
        −
      </button>
      <output>{value}</output>
      <button aria-label={'Increase ' + label} disabled={value >= high} onClick={() => change(value + 1)}>
        +
      </button>
    </div>
  )
}

// Keep individual faces in tray order, without repeating the die type on every roll.
function faceList(dice: TrayDie[]) {
  return dice
    .map(({ sides, face }, i) => (sides === dice[i - 1]?.sides ? '' : 'd' + sides + ' · ') + face)
    .join(' / ')
}

export function MobileDice({
  state,
  insert,
}: {
  state: ReturnType<typeof useDiceRolls>
  insert: (text: string, dice: TrayDie[]) => void
}) {
  const { go, page } = usePhone()!
  const { canSend } = useComposerGating()
  const ask = useRulesRoll((s) => s.prompt)
  const { d20Rolls, damageRolls, setD20Rolls, setDamageRolls } = state
  const [sides, choose] = useState(20)
  const [count, setCount] = useState(1)
  const [modifier, setModifier] = useState(0)
  const [lastMod, setLastMod] = useState(0)
  const [turn, setTurn] = useState(0)
  const [rolling, spin] = useState(false)
  const [percent, setPercent] = useState<number | null>(null)
  const previousCheck = useRef(ask?.id)
  const instance = useSession((s) => s.serverInstanceId)
  useEffect(() => {
    if (previousCheck.current && previousCheck.current !== ask?.id) {
      setD20Rolls([])
      setDamageRolls([])
    }
    previousCheck.current = ask?.id
  }, [ask?.id, setD20Rolls, setDamageRolls])
  useEffect(() => {
    setPercent(null)
    spin(false)
    setLastMod(0)
  }, [instance])
  useEffect(() => {
    if (page !== 'dice') spin(false)
  }, [page])
  if (page !== 'dice') return null
  const pool = freeRollDice(d20Rolls, damageRolls)
  const percentile = sides === 100
  const shown = percentile ? (percent === null ? [] : [{ sides: 100, face: percent }]) : pool
  const mixed = !percentile && d20Rolls.length > 0 && damageRolls.length > 0
  const damage = damageRolls.reduce((sum, r) => sum + r.result, 0)
  const total = shown.reduce((sum, d) => sum + d.face, 0)
  const roll = (append: boolean) => {
    if (rolling || (append && pool.length + count > 12)) return
    if (percentile) setPercent(rollDie(100))
    else {
      const dice = [
        ...(append ? pool : []),
        ...Array.from({ length: count }, () => ({ sides, face: rollDie(sides) })),
      ]
      setD20Rolls(dice.filter((d) => d.sides === 20).map((d) => d.face))
      setDamageRolls(dice.filter((d) => d.sides !== 20).map((d) => ({ sides: d.sides, result: d.face })))
      setLastMod(modifier)
    }
    spin(true)
    setTurn((t) => t + 1)
  }
  const clear = () => {
    if (percentile) setPercent(null)
    else {
      setD20Rolls([])
      setDamageRolls([])
    }
  }
  const label = (mod: number) => (mod ? (mod > 0 ? ' + ' : ' − ') + Math.abs(mod) : '')
  return (
    <div className="mq-dice">
      <Table
        key={turn}
        dice={shown.length ? shown : [{ sides: percentile ? 10 : sides, face: 0 }]}
        animate={rolling}
        onFinish={() => spin(false)}
      />
      <div className="mq-score" aria-live="polite">
        {rolling ? (
          'Rolling…'
        ) : shown.length ? (
          <>
            {mixed ? (
              <>
                <span>d20 · {d20Rolls.join(' / ')}</span>
                <strong>Damage {damage + lastMod}</strong>
                <small>
                  {faceList(shown.filter((d) => d.sides !== 20))}
                  {label(lastMod)}
                </small>
              </>
            ) : (
              <>
                {(shown.length > 1 || (!percentile && lastMod !== 0)) && <strong>{total + lastMod}</strong>}
                <span>
                  {faceList(shown)}
                  {!percentile && label(lastMod)}
                </span>
              </>
            )}
          </>
        ) : (
          'Choose a die'
        )}
      </div>
      <div className="mq-kinds">
        {[4, 6, 8, 10, 12, 20, 100].map((n) => (
          <button key={n} disabled={rolling} aria-pressed={sides === n} onClick={() => choose(n)}>
            d{n}
          </button>
        ))}
      </div>
      {!percentile && (
        <div className="mq-steppers">
          <Step label="Number of dice" value={count} change={setCount} low={1} high={12} />
          <Step label="Modifier" value={modifier} change={setModifier} low={-99} high={99} />
        </div>
      )}
      <div className="mq-tray-actions">
        <div className="mq-pair">
          <button disabled={rolling} className="mq-gold" onClick={() => roll(false)}>
            {shown.length ? 'Replace' : 'Roll'} {percentile ? 'd100' : count + 'd' + sides + label(modifier)}
          </button>
          {!percentile && pool.length > 0 && (
            <button disabled={rolling || pool.length + count > 12} onClick={() => roll(true)}>
              Add dice
            </button>
          )}
        </div>
        <div className="mq-pair">
          {percentile ? null : ask ? (
            <button onClick={() => go('story')}>Return to requested check</button>
          ) : (
            <button
              className="mq-insert"
              disabled={!pool.length || pool.length > 12 || !canSend || rolling}
              onClick={() => insert(formatFreeRolls(d20Rolls, damageRolls), pool)}
            >
              Add to Story
            </button>
          )}
          {!!shown.length && (
            <button className="mq-clear" disabled={rolling} onClick={clear} aria-label="Clear results">
              Clear
            </button>
          )}
        </div>
      </div>
      <small className="mq-tray-note">
        {percentile
          ? 'Local roll only. Your other dice stay in the tray.'
          : mixed
            ? 'Raw rolls only · Damage modifier stays local'
            : 'Raw rolls only · Modifiers stay local'}
      </small>
    </div>
  )
}
