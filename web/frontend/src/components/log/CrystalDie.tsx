import { useEffect, useRef } from 'react'
import type { TrayDie } from './DiceStrip'
import { paintCheck, paintRoll } from '../mobile/crystal'

export function Table({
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
    const variant = skip ? 0 : Math.random()
    const start = performance.now()
    let frame = 0
    function step(now: number) {
      if (!canvas) return
      const t = skip ? 1 : Math.min(1, Math.max(0, now - start) / 2450)
      if (check) paintCheck(canvas, values, t, variant)
      else paintRoll(canvas, pool, t, 0, variant)
      if (t < 1) frame = requestAnimationFrame(step)
      else if (animate) end.current?.()
    }
    step(start)
    return () => cancelAnimationFrame(frame)
  }, [signature, animate, check])
  return <canvas ref={ref} aria-hidden="true" width={check ? 1200 : 1260} height={check ? 282 : 780} />
}

/** Static previews use the same faces and geometry as the animated tray. */
export function CrystalDie({ sides }: { sides: number }) {
  return <Table dice={[{ sides, face: sides === 100 ? 83 : sides }]} />
}
