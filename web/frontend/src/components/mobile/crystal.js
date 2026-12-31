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
function orient([x, y, z], [a, b, c, w]) {
  const u = 2 * (b * z - c * y), v = 2 * (c * x - a * z), k = 2 * (a * y - b * x)
  return [x + w * u + b * k - c * v, y + w * v + c * u - a * k, z + w * k + a * v - b * u]
}

function gem(ctx, s, value, x, y, r, rotation, elapsed) {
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
  const move = 1 - elapsed
  const q = v.map((w) => orient(rot(w, ...end), rotation)),
    xy = q.map(([i, j, k]) => [i / (1 - 0.1 * k), j / (1 - 0.1 * k), k])
  ctx.save()
  ctx.translate(x, y)
  ctx.scale(r, r)
  const glow = stops(ctx.createRadialGradient(0, 0, 0, 0, 0, 1.1), ['#0483dfa8', '#0065a741', '#009fff00'])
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
    ctx.save()
    ctx.rotate(i * 2.51 + move * 2)
    ctx.drawImage(glass(), -1.45, -1.45, 2.9, 2.9)
    ctx.restore()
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
    if (nv[2] > 0.23 && value !== '✧') {
      const tens = s === 10 && typeof value === 'string'
      const number = tens ? Number(value) / 10 : Number(value)
      const index = (number + i * (s === 20 ? 7 : 1)) % s
      const label = tens ? String(index) + '0' : index || (s === 10 && number === 0 ? 0 : s)
      const amount = main || s !== 20 ? clamp((0.89 - elapsed) * 9, 0, 1) : 1
      if (amount > 0) cutNumber(ctx, pts, label, amount * clamp((nv[2] - 0.1) * 0.65, 0, 0.65))
    }
    ctx.lineWidth = 0.008
    ctx.strokeStyle = '#abeaff8e'
    paint(ctx, inner)
    ctx.stroke()
    for (let j = 0; j < pts.length; j++) {
      let start = pts[j],
        stop = pts[(j + 1) % pts.length]
      ctx.beginPath()
      ctx.moveTo(...start.slice(0, 2))
      ctx.lineTo(...stop.slice(0, 2))
      ctx.lineCap = 'round'
      ctx.strokeStyle = '#362012'
      ctx.lineWidth = 0.046
      ctx.stroke()
      ctx.strokeStyle = stops(ctx.createLinearGradient(start[0], start[1], stop[0], stop[1]), [
        '#ffea9e',
        '#985420',
        '#ffde84',
        '#fffde4',
        '#b97d2f',
        '#ffd77b',
      ])
      ctx.lineWidth = 0.031
      ctx.stroke()
      ctx.lineWidth = 0.006
      ctx.strokeStyle = '#fffbe0'
      ctx.stroke()
    }
  }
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
  if (elapsed > 0.8) {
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
  const triangle = points.length === 3
  const edge = triangle ? 1.22 : 1.04
  let ax = (b[0] - c[0]) / edge, ay = (b[1] - c[1]) / edge
  const bx = triangle ? (a[0] - mid[0]) / .68 : b[0] + c[0] - 2 * mid[0]
  const by = triangle ? (a[1] - mid[1]) / .68 : b[1] + c[1] - 2 * mid[1]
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

// A faint, stationary nap makes the travel readable even on a small screen.
// Cache the texture once. Neither the draw loop nor the surface uses game RNG.
let felt
function surface() {
  if (felt) return felt
  felt = document.createElement('canvas')
  felt.width = 756
  felt.height = 468
  const ctx = felt.getContext('2d')
  const pixels = ctx.createImageData(felt.width, felt.height)
  let seed = 1234
  for (let y = 0; y < felt.height; y++) {
    for (let x = 0; x < felt.width; x++) {
      const i = (y * felt.width + x) * 4
      seed = (seed * 16807) % 2147483647
      const grain = (seed / 2147483647 - .5) * 42
      const u = 2 * x / felt.width - 1, v = 2 * y / felt.height - 1
      pixels.data[i] = 35 + grain
      pixels.data[i + 1] = 59 + grain
      pixels.data[i + 2] = 60 + grain
      pixels.data[i + 3] = 186 * (1 - u ** 4) * (1 - v ** 4)
    }
  }
  ctx.putImageData(pixels, 0, 0)
  return felt
}

// The shadow remains on the table during a hop. Its separation and softness
// shrink together at contact, independently of the rolling mesh.
function shadow(ctx, x, y, radius, lift) {
  ctx.save()
  ctx.translate(x + radius * (.08 + lift * .21), y + radius * .15)
  ctx.scale(radius * (1 + .25 * lift), radius * (.87 + .23 * lift))
  ctx.globalAlpha = .98 - lift
  ctx.fillStyle = stops(ctx.createRadialGradient(0, 0, .52, 0, 0, 1.15),
    ['#000412f0', '#000412dd', '#01040a70', '#00041200'])
  ctx.fillRect(-1.15, -1.15, 2.3, 2.3)
  ctx.translate(-.08, .74)
  ctx.scale(1.38, .33)
  ctx.fillStyle = stops(ctx.createRadialGradient(0, 0, 0, 0, 0, 1),
    ['#4ebfffcc', '#0084db68', '#00458000'])
  ctx.fillRect(-1, -1, 2, 2)
  ctx.restore()
}

export function paintTable(canvas, frame, elapsed) {
  const ctx = canvas.getContext('2d')
  ctx.clearRect(0, 0, canvas.width, canvas.height)
  if (canvas.parentElement?.classList.contains('mq-dice')) ctx.drawImage(surface(), 0, 0, canvas.width, canvas.height)
  for (const { x, y, radius, lift } of frame) shadow(ctx, x, y, radius, lift)
  for (const { x, y, radius, lift, sides, face, rotation } of frame) {
    const cy = y - Math.min(lift * radius * .48, Math.max(0, y - radius * 1.04))
    gem(ctx, sides, face, x, cy, radius, rotation, elapsed)
  }
}
