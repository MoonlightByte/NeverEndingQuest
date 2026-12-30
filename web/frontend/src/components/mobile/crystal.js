// Convex dice meshes projected onto the table. Rendering never chooses or changes a roll.
// Coordinates are in die radii until the canvas transform. The last pose faces the reader.
const PI = Math.PI,
  cos = Math.cos,
  sin = Math.sin,
  root = Math.sqrt,
  clamp = (x, a, b) => Math.max(a, Math.min(b, x))
const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2],
  cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]],
  sub = (a, b) => a.map((v, i) => v - b[i]),
  mult = (a, v) => a.map((i) => i * v),
  norm = (a) => mult(a, 1 / Math.hypot(...a)),
  mean = (vs) => [0, 1, 2].map((i) => vs.reduce((s, p) => s + p[i], 0) / vs.length)
function hull(v) {
  let faces = new Map()
  for (let i = 0; i < v.length - 2; i++)
    for (let j = i + 1; j < v.length - 1; j++)
      for (let k = j + 1; k < v.length; k++) {
        let n = cross(sub(v[i], v[j]), sub(v[k], v[j]))
        if (Math.hypot(...n) < 1e-6) continue
        n = norm(n)
        if (dot(n, v[i]) < 0) n = mult(n, -1)
        let id = [],
          ok = true
        for (let q = 0; q < v.length; q++) {
          let d = dot(n, sub(v[q], v[i]))
          if (d > 1e-5) {
            ok = false
            break
          }
          if (d > -1e-5) id.push(q)
        }
        if (!ok || faces.has(id.join())) continue
        let key = id.join(),
          c = mean(id.map((q) => v[q])),
          a = norm(sub(v[i], c)),
          b = cross(n, a),
          angle = (q) => Math.atan2(dot(b, sub(v[q], c)), dot(a, sub(v[q], c)))
        faces.set(key, { n, id: id.sort((l, r) => angle(l) - angle(r)) })
      }
  return [...faces.values()]
}
let meshes = {}
function dieMesh(s) {
  if (meshes[s]) return meshes[s]
  let v = [],
    g = (1 + root(5)) / 2
  if (s === 4 || s === 6) {
    for (let x of [-1, 1])
      for (let y of [-1, 1]) for (let z of [-1, 1]) if (s === 6 || x * y * z === 1) v.push([x, y, z])
  }
  if (s === 8)
    for (let i = 0; i < 3; i++)
      for (let k of [-1, 1]) {
        let a = [0, 0, 0]
        a[i] = k
        v.push(a)
      }
  if (s === 20 || s === 12) {
    for (let i of [-1, 1]) for (let j of [-g, g]) v.push([0, i, j], [i, j, 0], [j, 0, i])
    if (s === 12) v = hull(v).map((f) => f.n)
  }
  if (s === 10) {
    v = [
      [0, 0, 1.15],
      [0, 0, -1.15],
    ]
    for (let i = 0; i < 10; i++)
      v.push([
        cos((PI * i) / 5),
        sin((PI * i) / 5),
        ((i % 2 ? -1 : 1) * 1.15 * (1 - cos(PI / 5))) / (1 + cos(PI / 5)),
      ])
  }
  let f = hull(v),
    z = f[0].n,
    h = f[0].id.map((i) => v[i]).sort((a, b) => Math.hypot(...b) - Math.hypot(...a))[0],
    x = norm(cross(z, h)),
    y = cross(z, x),
    r = Math.max(...v.map((t) => Math.hypot(...t)))
  v = v.map((q) => [dot(q, x) / r, dot(q, y) / r, dot(q, z) / r])
  if (s === 6) v = v.map(([a, b, c]) => [(a - b) / Math.SQRT2, (a + b) / Math.SQRT2, c])
  return (meshes[s] = { v, f })
}
function rot([x, y, z], a, b, c) {
  let u = y * cos(a) - z * sin(a),
    w = y * sin(a) + z * cos(a),
    h = x * cos(b) + w * sin(b)
  return [h * cos(c) - u * sin(c), h * sin(c) + u * cos(c), w * cos(b) - x * sin(b)]
}
function paint(ctx, pt) {
  ctx.beginPath()
  pt.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)))
  ctx.closePath()
}
function stops(g, colors) {
  colors.forEach((v, i) => g.addColorStop(i / (colors.length - 1), v))
  return g
}
let tex
function glass() {
  if (tex) return tex
  tex = document.createElement('canvas')
  tex.width = tex.height = 384
  let t = tex.getContext('2d')
  let seed = 733
  let rand = () => (seed = (seed * 16807) % 2147483647) / 2147483647
  for (let j = 0; j < 270; j++) {
    let x = rand() * 384,
      y = rand() * 384,
      u = x + rand() * 150 - 65,
      w = y + rand() * 150 - 65
    let gr = t.createLinearGradient(x, y, u, w)
    gr.addColorStop(0, '#5aced900')
    gr.addColorStop(1, 'rgba(94,205,255,' + rand() * 0.38 + ')')
    t.fillStyle = gr
    t.beginPath()
    t.moveTo(x, y)
    t.lineTo(u, w)
    t.lineTo(u + rand() * 55 - 25, w + rand() * 55 - 25)
    t.fill()
  }
  for (let j = 0; j < 900; j++) {
    t.fillStyle = 'rgba(201,245,255,' + rand() * 0.65 + ')'
    t.fillRect(rand() * 384, rand() * 384, rand() * 1.6, 1)
  }
  return tex
}
function gem(ctx, s, value, x, y, r, t, slot, mini = false, elapsed = t) {
  const { v, f } = dieMesh(s),
    end =
      s === 6
        ? [-0.21, -0.27, 0.03]
        : s === 4
          ? [0.55, 0, 0]
          : s === 10
            ? [-0.22, 0.1, 0]
            : s === 8
              ? [0.23, -0.17, 0]
              : [0.03, -0.035, 0]
  let move = 1 - t,
    a = end[0] + move * (3.65 + slot),
    b = end[1] - move * (6.5 + slot),
    c = end[2] + move * (8.5 + slot * 1.4)
  const q = v.map((w) => rot(w, a, b, c)),
    xy = q.map(([i, j, k]) => [i / (1 - 0.1 * k), j / (1 - 0.1 * k), k])
  ctx.save()
  ctx.translate(x, y)
  ctx.scale(r, r)
  let glow = stops(ctx.createRadialGradient(0, 0.19, 0, 0, 0.19, 1.21), ['#0483dfa8', '#0065a741', '#009fff00'])
  ctx.fillStyle = glow
  ctx.fillRect(-1.25, -1.15, 2.5, 2.6)
  const sorted = f
    .map(({ id }, i) => {
      let pts = id.map((k) => xy[k]),
        ctr = mean(pts)
      return { pts, i, ctr }
    })
    .sort((u, v) => u.ctr[2] - v.ctr[2])
  for (let {
    pts,
    i,
    ctr: [cx, cy],
  } of sorted) {
    const nv = norm(cross(sub(pts[1], pts[0]), sub(pts[2], pts[0])))
    if (nv[2] < -0.015) continue
    const light = dot(nv, [-0.5, -0.75, 0.29]),
      main = i === 0
    let [u, w] = pts[0]
    let col = ctx.createLinearGradient(u, w, cx + (cx - u) * 0.85, cy + (cy - w) * 0.85)
    let colors = main
      ? ['#0686c7', '#001d35', '#031934', '#002759', '#017dc6']
      : light > 0.6
        ? ['#0671d1', '#8fe5ff', '#0467b6', '#05284a', '#44caff']
        : light > 0
          ? ['#0c528e', '#048ac0', '#083c80', '#041f44', '#50c0e8']
          : ['#138ada', '#061735', '#062953', '#064994', '#0a86cd']
    ctx.fillStyle = stops(col, colors)
    paint(ctx, pts)
    ctx.fill()
    ctx.save()
    ctx.clip()
    ctx.globalCompositeOperation = 'screen'
    ctx.globalAlpha = main ? 0.51 : 0.74
    if (!mini) {
      ctx.save()
      ctx.rotate(i * 2.51 + move * 2)
      ctx.drawImage(glass(), -1.45, -1.45, 2.9, 2.9)
      ctx.restore()
    }
    ctx.globalAlpha = 1
    const inner = pts.map(([l, k]) => [l * 0.89 + cx * 0.11, k * 0.89 + cy * 0.11])
    for (let j = 0; j < pts.length; j++) {
      let next = (j + 1) % pts.length,
        [X, Y] = pts[j],
        [xx, yy] = pts[next],
        dx = (X + xx) * 0.5,
        dy = (Y + yy) * 0.5
      let fade = ctx.createLinearGradient(dx, dy, cx, cy)
      ctx.fillStyle = stops(fade, ['#8de6ffee', '#1f8cf943', '#037bff00', '#ffffff00'])
      paint(ctx, [pts[j], pts[next], [cx, cy]])
      ctx.fill()
      ctx.fillStyle = (j + i) % 2 ? '#52baff2b' : '#9cdeff63'
      paint(ctx, [pts[j], inner[j], inner[next], pts[next]])
      ctx.fill()
    }
    ctx.restore()
    if (s === 20 && nv[2] > 0.23 && value !== '✧') {
      const faceLabel = ((Number(value) - 1 + i * 7) % 20) + 1
      const amount = i === 0 ? clamp((0.88 - elapsed) * 8, 0, 1) : 1
      if (amount > 0) cutNumber(ctx, pts, faceLabel, amount * clamp((nv[2] - 0.1) * 0.65, 0, 0.65))
    }
    if (!mini) {
      ctx.lineWidth = 0.008
      ctx.strokeStyle = '#abeaff8e'
      paint(ctx, inner)
      ctx.stroke()
    }
    for (let j = 0; j < pts.length; j++) {
      let start = pts[j],
        stop = pts[(j + 1) % pts.length]
      ctx.beginPath()
      ctx.moveTo(...start.slice(0, 2))
      ctx.lineTo(...stop.slice(0, 2))
      ctx.lineCap = 'round'
      ctx.strokeStyle = '#362012'
      ctx.lineWidth = mini ? 0.07 : 0.046
      ctx.stroke()
      ctx.strokeStyle = stops(ctx.createLinearGradient(start[0], start[1], stop[0], stop[1]), [
        '#ffea9e',
        '#985420',
        '#ffde84',
        '#fffde4',
        '#b97d2f',
        '#ffd77b',
      ])
      ctx.lineWidth = mini ? 0.052 : 0.031
      ctx.stroke()
      ctx.lineWidth = 0.006
      ctx.strokeStyle = '#fffbe0'
      ctx.stroke()
    }
  }
  if (!mini) {
    ctx.save()
    ctx.globalCompositeOperation = 'screen'
    for (let [tx, ty, tz] of xy) {
      if (tz < 0.05 || ty > 0.5) continue
      let r0 = 0.09 + 0.05 * sin(tx * 4 + move * 16)
      let gr = stops(ctx.createRadialGradient(tx, ty, 0, tx, ty, r0), ['#fffbd5', '#95dfffaa', '#008cff00'])
      ctx.fillStyle = gr
      ctx.fillRect(tx - r0, ty - r0, 2 * r0, 2 * r0)
    }
    ctx.restore()
  }
  if (!mini && elapsed > 0.8) {
    const size =
      { 4: 0.625, 6: 0.82, 8: 0.65, 10: 0.56, 12: 0.61, 20: 0.715 }[s] * (String(value).length > 1 ? 0.82 : 1)
    ctx.globalAlpha = clamp((elapsed - 0.8) / 0.14, 0, 1)
    resultNumber(
      ctx,
      f[0].id.map((k) => xy[k]),
      value,
      size,
      r,
    )
  }
  ctx.restore()
}

// Screen-space area centroid. Averaging the corners biases the kite on a d10
// toward its short end. The die's origin also drifts off tilted faces.
function faceCenter(points) {
  let area = 0,
    x = 0,
    y = 0
  for (let i = 0; i < points.length; i++) {
    const [a, b] = points[i],
      [c, d] = points[(i + 1) % points.length]
    const w = a * d - b * c
    area += w
    x += (a + c) * w
    y += (b + d) * w
  }
  // Skip a face which is facing away or still edge-on during the roll.
  return area > 1e-6 ? [x / (3 * area), y / (3 * area)] : null
}

// Center visible ink rather than the advance width and font line box.
function numberInk(ctx, label) {
  ctx.textAlign = 'center'
  ctx.textBaseline = 'alphabetic'
  const {
    actualBoundingBoxLeft: l,
    actualBoundingBoxRight: r,
    actualBoundingBoxAscent: a,
    actualBoundingBoxDescent: d,
  } = ctx.measureText(label)
  return { x: (l - r) / 2, y: (a - d) / 2, halfWidth: (l + r) / 2, halfHeight: (a + d) / 2 }
}

function resultNumber(ctx, points, value, size, radius) {
  const center = faceCenter(points)
  if (!center) return
  const [cx, cy] = center
  ctx.translate(cx, cy)
  ctx.scale(0.01, 0.01)
  ctx.font = '600 ' + size * 100 + 'px MQSerif,Georgia'
  const ink = numberInk(ctx, value)
  // Fit wide results inside all edges, leaving the metal rim clear.
  let scale = 1
  for (let i = 0; i < points.length; i++) {
    const [ax, ay] = points[i],
      [bx, by] = points[(i + 1) % points.length]
    const dx = bx - ax,
      dy = by - ay
    const room = 100 * (dx * (cy - ay) - dy * (cx - ax)) - 3.5 * Math.hypot(dx, dy)
    const extent = Math.abs(dy) * ink.halfWidth + Math.abs(dx) * ink.halfHeight
    if (extent > 0) scale = Math.min(scale, room / extent)
  }
  if (scale <= 0) return
  ctx.scale(scale, scale)
  ctx.shadowColor = '#000916'
  ctx.shadowBlur = radius * 0.07
  ctx.fillStyle = stops(ctx.createLinearGradient(0, -35, 0, 30), ['#ffdd80', '#fff4cf', '#ffda84'])
  ctx.fillText(value, ink.x, ink.y)
}

function cutNumber(ctx, points, label, opacity) {
  const [a, b, c] = points,
    mid = mean(points)
  let ax = (b[0] - c[0]) / 1.22,
    ay = (b[1] - c[1]) / 1.22,
    bx = (a[0] - mid[0]) / 0.68,
    by = (a[1] - mid[1]) / 0.68
  if (ax * by - ay * bx < 0) {
    ax *= -1
    ay *= -1
  }
  ctx.save()
  ctx.globalAlpha = opacity
  ctx.transform(ax, ay, bx, by, mid[0], mid[1])
  ctx.scale(0.01, 0.01)
  ctx.font = '600 41px MQSerif,serif'
  const ink = numberInk(ctx, label)
  ctx.lineWidth = 3
  ctx.strokeStyle = '#041830'
  ctx.strokeText(label, ink.x, ink.y)
  ctx.fillStyle = '#fff0b6'
  ctx.fillText(label, ink.x, ink.y)
  ctx.restore()
}
// Pick a throw once per animation. Faces are already final and never feed
// back into this motion. The edge impact reverses lateral travel, then
// friction brakes it to the exact slot at rest.
export function throwPath(t, start, target, rail, variant) {
  const impact = 0.38 + variant * 0.18
  const incoming = Math.min(t / impact, 1)
  const recoil = Math.max((t - impact) / (1 - impact), 0)
  const x = start + (rail - start) * incoming * (1.2 - .2 * incoming)
    + (target - rail) * recoil * (2 - recoil)
  let lift = 0
  // Successive flights have the same gravity and lose energy at contact.
  const restitution = 0.52 + 0.15 * variant
  let flight = (1 - restitution) / (1 - restitution ** 5)
  let elapsed = t
  for (let bounce = 0; bounce < 5; bounce++) {
    if (elapsed <= flight) {
      lift = 15 * elapsed * (flight - elapsed)
      break
    }
    elapsed -= flight
    flight *= restitution
  }
  const spin = (rail > start ? 1 : -1) * (1 - recoil) ** 2
    * (1 - incoming * 1.4) * (0.95 + variant * 0.52)
  return { x, lift, spin }
}

export function paintRoll(canvas, pool, t = 1, newStart = 0, variant = 0.5) {
  let C = canvas.getContext('2d'),
    w = canvas.width,
    h = canvas.height
  C.clearRect(0, 0, w, h)
  if (!pool.length) return
  const per = pool.length === 1 && pool[0].s === 100
  const arr = per
    ? [
        { s: 10, v: String(Math.floor((pool[0].v % 100) / 10) * 10).padStart(2, '0') },
        { s: 10, v: pool[0].v % 10 },
      ]
    : pool
  let n = arr.length,
    cols = n <= 3 ? n : n <= 4 ? 2 : n <= 6 ? 3 : 4,
    rows = Math.ceil(n / cols),
    ww = w / cols,
    hh = h / rows,
    r = 0.442 * Math.min(ww, hh)
  arr.forEach(({ s, v }, i) => {
    let row = Math.floor(i / cols),
      inrow = Math.min(cols, n - row * cols),
      slot = i % cols,
      endX = w / 2 + (slot - (inrow - 1) / 2) * ww,
      endY = hh * (row + 0.49) + (s === 4 ? 0.2 * r : 0),
      z = i < newStart ? 1 : clamp((t - (i % 4) * 0.028) / 0.91, 0, 1),
      progress = 1 - (1 - z) ** 2.35
    // A handful fans out from a smaller spread. Keep the ordering of
    // adjacent dice, including when some are already resting on the tray.
    const style = (variant + i * .37) % 1
    const right = inrow === 1 ? variant > .5 : slot >= inrow / 2
    const start = inrow === 1 ? (right ? r : w - r)
      : newStart ? endX + (right ? -1 : 1) * ww * .18 : w / 2 + (endX - w / 2) * .49
    const rail = inrow === 1 ? (right ? w - r * 1.07 : r * 1.07)
      : endX + (right ? 1 : -1) * (ww / 2 - r * 1.07)
    const { x, lift, spin } = throwPath(z, start, endX, rail, style)
    const spread = Math.min(1, z / (.38 + .18 * style))
    const radius = inrow === 1 ? r : r * (.49 + .51 * spread)
    const y = endY + (1 - progress) * hh * (n === 1 ? .08 : .24) + lift * radius * .12
    C.save()
    C.translate(x, y + radius * 0.86)
    C.scale(radius, radius * 0.16)
    C.globalAlpha = 1 - lift * 0.83
    C.fillStyle = stops(C.createRadialGradient(0, 0, 0, 0, 0, 1.4), ['#7fddff', '#007bcc77', '#012e5b00'])
    C.fillRect(-1.4, -1.4, 2.8, 2.8)
    C.restore()
    gem(C, s, v, x, y - lift * radius * .22, radius * (1 + .04 * lift), 1 - spin, i, false, z)
  })
}

export function paintCheck(canvas, faces, elapsed, variant = 0.5) {
  const ctx = canvas.getContext('2d'),
    w = canvas.width,
    h = canvas.height,
    twice = faces.length === 2
  const drift = [0.25, 0.7]
  ctx.clearRect(0, 0, w, h)
  faces.forEach((val, i) => {
    let u = clamp((elapsed - i * 0.04) / 0.96, 0, 1)
    const R = twice ? 99 : 111,
      endX = twice ? (i ? 365 : 134) : 216,
      fromX = twice ? (i ? 1080 : 810) : 1060
    const local = (variant + i * .33) % 1
    const { x, lift, spin } = throwPath(u, fromX, endX, i ? 310 : 118, local)
    const y = h * .535 + (i ? 1 : -1) * sin(PI * u) * (5 + drift[i] * 6)
    ctx.save()
    ctx.translate(x, y + R * 0.86)
    ctx.scale(1, 0.159)
    ctx.globalAlpha = 0.92 - lift * 0.55
    let radius = R * (1.58 + 0.7 * lift)
    ctx.fillStyle = stops(ctx.createRadialGradient(0, 0, 0, 0, 0, radius), [
      '#a5efff',
      '#179ddbad',
      '#0d68b94a',
      '#02162900',
    ])
    ctx.fillRect(-radius, -radius, radius * 2, radius * 2)
    ctx.restore()
    ctx.save()
    ctx.translate(x, y + R * 0.74)
    ctx.scale(1, 0.13)
    ctx.fillStyle = stops(ctx.createRadialGradient(0, 0, 0, 0, 0, R * 0.9), ['#00020ccc', '#09112b00'])
    ctx.fillRect(-R, -R, 2 * R, 2 * R)
    ctx.restore()
    const cy = y - lift * R * 0.22
    gem(ctx, 20, val, x, cy, R * (1 + lift * 0.055), 1 - spin, i + drift[i], false, u)
    if (u > 0.75 && u < 1) {
      let glint = sin((u - 0.75) * 4 * PI) ** 2,
        px = x + R * 0.52,
        py = cy - R * 0.76
      ctx.save()
      ctx.globalCompositeOperation = 'screen'
      ctx.translate(px, py)
      ctx.globalAlpha = glint
      for (let j = 0; j < 2; j++) {
        let g = ctx.createRadialGradient(0, 0, 0, 0, 0, R * 0.47)
        g.addColorStop(0, '#fffce6')
        g.addColorStop(0.3, '#ffe08d77')
        g.addColorStop(1, '#ffc53400')
        ctx.save()
        ctx.scale(1, 0.08)
        ctx.fillStyle = g
        ctx.fillRect(-R, -R, 2 * R, 2 * R)
        ctx.restore()
        ctx.rotate(PI / 2)
      }
      ctx.restore()
    }
  })
}
