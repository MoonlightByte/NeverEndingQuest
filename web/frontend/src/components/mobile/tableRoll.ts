// Screen coordinates, with +z toward the viewer. Orientation is a unit quaternion.
type Rotation = [number, number, number, number]
type Pose = { x: number; y: number; rotation: Rotation }
type Body = { x: number; y: number; vx: number; vy: number }
export type TableDie = { sides: number; face: number | string }
export type ThrowFrame = Pose & TableDie & { radius: number; lift: number }

const steps = 240
const identity: Rotation = [0, 0, 0, 1]

// For travel (dx, dy) the axis through a rolling die is (-dy, dx, 0).
// Compose in table space so a rebound changes the axis, with no reset of the face.
function roll(q: Rotation, dx: number, dy: number, radius: number): Rotation {
  const distance = Math.hypot(dx, dy)
  if (!distance) return q
  const angle = distance / (2 * radius)
  const k = Math.sin(angle) / distance
  const a = -dy * k, b = dx * k, c = Math.cos(angle)
  const [x, y, z, w] = q
  return [c * x + a * w + b * z, c * y + b * w - a * z, c * z + a * y - b * x, c * w - a * x - b * y]
}

// Work back from the readable landing positions. That way every face is the
// original roll and the last few inches need no snap or corrective spin.
// The inverse impulses below lose energy when played forward.
function advance(bodies: Body[], dt: number, radius: number, width: number, height: number) {
  for (const b of bodies) {
    b.x += b.vx * dt
    b.y += b.vy * dt
  }
  const edge = radius * 1.04
  const limit = Math.min(width * 2.1, radius * steps / 6)
  for (let pass = 0; pass < 6; pass++) {
    let contact = false
    for (let i = 0; i < bodies.length; i++) {
      const a = bodies[i]
      for (let j = 0; j < i; j++) {
        const b = bodies[j]
        const dx = b.x - a.x, dy = b.y - a.y
        const dist = Math.hypot(dx, dy)
        if (dist >= edge * 2 || dist === 0) continue
        contact = true
        const nx = dx / dist, ny = dy / dist
        const overlap = edge - dist / 2
        a.x -= nx * overlap
        a.y -= ny * overlap
        b.x += nx * overlap
        b.y += ny * overlap
        const impulse = Math.max(0, nx * (a.vx - b.vx) + ny * (a.vy - b.vy))
        a.vx -= nx * impulse
        a.vy -= ny * impulse
        b.vx += nx * impulse
        b.vy += ny * impulse
      }
    }
    for (const a of bodies) {
      if ((a.x <= edge && a.vx < 0) || (a.x >= width - edge && a.vx > 0)) {
        a.vx /= -0.82
        contact = true
      }
      if ((a.y <= edge && a.vy < 0) || (a.y >= height - edge && a.vy > 0)) {
        a.vy /= -0.82
        contact = true
      }
      a.x = Math.max(edge, Math.min(width - edge, a.x))
      a.y = Math.max(edge, Math.min(height - edge, a.y))
      // Repeated banks in a crowded corner must never accelerate a small
      // die through its neighbour between two collision checks.
      const speed = Math.hypot(a.vx, a.vy)
      if (speed > limit) {
        a.vx *= limit / speed
        a.vy *= limit / speed
      }
    }
    if (!contact || bodies.length === 1) break
  }
}

// The throw never uses a face to choose its path. A percentile pair shares one result.
export function tableThrow(pool: TableDie[], width: number, height: number, check: boolean, variant: number, animate = true) {
  const percentile = pool.length === 1 && pool[0].sides === 100
  const dice = percentile ? [
    { sides: 10, face: String(Math.floor((Number(pool[0].face) % 100) / 10) * 10).padStart(2, '0') },
    { sides: 10, face: Number(pool[0].face) % 10 },
  ] : pool
  const n = dice.length
  const cols = n <= 3 ? n : n === 4 ? 2 : n <= 6 ? 3 : 4
  const cellW = width / cols, cellH = height / Math.ceil(n / cols)
  const finalRadius = check ? (n === 2 ? 99 : 111) : .442 * Math.min(cellW, cellH)
  // See the entire table during the throw, then ease in on the resting group.
  const zoom = check ? 1.28 : n === 1 ? 2.1 : n <= 4 ? 1.65 : 1.35
  const radius = finalRadius / zoom
  const cx = width / 2, cy = height / 2
  const bodies: Body[] = dice.map((_, i) => {
    const row = Math.floor(i / cols)
    const count = Math.min(cols, n - row * cols)
    const dx = (i % cols - (count - 1) / 2) * cellW
    const dy = (row + .49) * cellH - cy
    const x = check ? (n === 2 ? (i ? 365 : 134) : 216) : cx + dx
    const y = check ? height * .535 : cy + dy
    const style = (variant + i * .381966) % 1
    const angle = check ? (i ? -1 : 1) * (.16 + .26 * style)
      : n === 1 ? (style >= .5 ? Math.PI : 0) + (style * 2 % 1 < .5 ? -1 : 1) * (.32 + (style * 4 % 1) * .5)
      : Math.atan2(dy, dx) + (style - .5) * 1.45
    const travel = width * (check ? .91 + .09 * style : (n === 1 ? 1.19 : .88) + .47 * ((style * 3) % 1))
    return {
      x: cx + (x - cx) / zoom, y: cy + (y - cy) / zoom,
      vx: Math.cos(angle) * travel, vy: Math.sin(angle) * travel,
    }
  })
  const tracks: Pose[][] = [bodies.map(({ x, y }) => ({ x, y, rotation: identity }))]
  // Constant deceleration between impacts. Simulate once per throw at fixed
  // intervals so the contacts are the same even if the device misses frames.
  for (let j = 1; animate && j <= steps; j++) {
    advance(bodies, (2 * j - 1) / (steps * steps), radius, width, height)
    tracks.push(bodies.map(({ x, y }, i) => {
      const prev = tracks[j - 1][i]
      const rollingRadius = radius * (dice[i].sides === 6 ? .7 : .85)
      return { x, y, rotation: roll(prev.rotation, x - prev.x, y - prev.y, rollingRadius) }
    }))
  }

  return (progress: number): ThrowFrame[] => {
    const t = animate ? Math.max(0, Math.min(progress, 1)) : 1
    const frame = tracks[Math.round((1 - t) * steps)]
    const focus = n >= 4 ? .22 : .34
    const u = Math.max(0, 1 - (1 - t) / focus)
    const settle = u * u * (3 - 2 * u)
    const scale = 1 + (zoom - 1) * settle
    return frame.map(({ x, y, rotation }, i) => {
      // Short ballistic hops. After the last contact the die stays on the felt.
      let time = t
      let flight = .18 + .09 * ((variant + i * .31) % 1)
      for (let j = 0; j < 3 && time > flight; j++) {
        time -= flight
        flight *= .52
      }
      const lift = Math.max(0, 32 * time * (flight - time))
      // Center the triangular silhouette only once it turns face up.
      const offset = dice[i].sides === 4 ? settle * finalRadius * .2 : 0
      return {
        ...dice[i], rotation, x: cx + (x - cx) * scale, y: cy + (y - cy) * scale + offset,
        radius: radius * scale, lift,
      }
    })
  }
}
