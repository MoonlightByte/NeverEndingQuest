import { expect, test } from '@playwright/test'

/**
 * Task 9 Part 1: real Playwright coverage of the Map tab, run against the
 * lighter e2e path this repo already uses for player-shell.spec.ts -- the
 * built `dist/` app served by a mocked socket.io server (e2e/mock-server.mjs),
 * no Flask/Docker involved. mock-server.mjs answers `request_map_data`
 * (auto-emitted by the client's refreshAuthoritativeState() on connect) with
 * the canned, mid-reveal `map_data_response` fixture -- a checked-in,
 * hand-maintained, server-shaped spoiler-safe projection (see
 * src/components/sheet/__fixtures__/mapDataMidReveal.json).
 *
 * Component-level behavior (reveal/diff/pan-zoom/cache semantics) is already
 * covered exhaustively by MapTab.test.tsx (mocked mapper-lib) and
 * MapTab.integration.test.tsx (real mapper-lib, jsdom). This spec's job is
 * narrower and complementary: prove the whole stack wires together in an
 * actual browser -- the Map tab button exists, clicking it renders the real
 * SVG the vendored mapper produces from a genuine server-shaped payload, and
 * the fog-of-war spoiler boundary holds in that real DOM.
 */

const REDACTED_ROOM_REAL_NAME = 'Militia Barracks' // A04, deliberately unrevealed in the fixture

test('Map tab renders a real fog-of-war SVG from a server-shaped payload', async ({ page }, info) => {
  await page.goto('/play/')
  await expect(page.getByLabel('Connected')).toBeVisible({ timeout: 15_000 })

  await page.getByRole('tab', { name: 'Map' }).click()

  const svg = page.locator('svg[data-mapper]')
  await expect(svg).toBeVisible()

  const roomGroups = svg.locator('[data-room]')
  await expect(roomGroups).toHaveCount(6) // the fixture's 6 rooms (A01-A06)

  // Spoiler audit: an unrevealed room's real name must never reach the DOM.
  await expect(page.locator('svg[data-mapper]')).not.toContainText(REDACTED_ROOM_REAL_NAME)

  // Toolbar sanity: the Map tab's own fit/whole buttons are present and
  // enabled once a map exists. The glyph-prefixed labels ("⊙ fit", "▭ whole")
  // are unique in the shell, so a plain accessible-name match is unambiguous.
  await expect(page.getByRole('button', { name: '⊙ fit' })).toBeEnabled()
  await expect(page.getByRole('button', { name: '▭ whole' })).toBeEnabled()
  await page.screenshot({ path: info.outputPath('map.png') })
})

test('whole area exposes terrain at discoveries only, even if the fog texture fails', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto('/play/')
  await page.getByRole('tab', { name: 'Map' }).click()
  await page.getByTitle('Show landscape and floor plans').click()
  await page.getByTitle('Whole area').click()
  const world = page.locator('.atlas-paint')
  await expect(world.locator('.fog-clearing')).toHaveCount(3)
  await expect(world.locator('.fog-route')).toHaveCount(2)
  // A bright test surface under the mask makes leaks measurable without
  // depending on a particular illustration, font or reference screenshot.
  await page.addStyleTag({
    content: `
      .atlas-paint .atlas-ground { background: magenta !important; filter: none !important }
      .atlas-ground img, .atlas-fog image, .atlas-pin, .atlas-mist, .atlas-trails, .atlas-compass,
      .atlas-controls { visibility: hidden !important }
    `,
  })
  const image = await world.screenshot()
  const samples = await page.evaluate(async (base64) => {
    const img = new Image()
    img.src = 'data:image/png;base64,' + base64
    await img.decode()
    const ctx = document.createElement('canvas').getContext('2d')!
    ctx.canvas.width = img.width
    ctx.canvas.height = img.height
    ctx.drawImage(img, 0, 0)
    const red = (x: number, y: number) =>
      ctx.getImageData((x * img.width) / 1200, (y * img.height) / 900, 1, 1).data[0]
    const rooms = [...document.querySelectorAll<SVGGElement>('svg[data-mapper] [data-room][data-anchor]')]
    return {
      centers: rooms.map((group) => {
        const [x, y] = group.dataset.anchor!.split(',').map(Number)
        return { id: group.dataset.room!, red: red(x, y) }
      }),
      routes: [...document.querySelectorAll<SVGPathElement>('.atlas-track')].map((path) => {
        const mid = path.getPointAtLength(path.getTotalLength() / 2)
        return red(mid.x, mid.y)
      }),
    }
  }, image.toString('base64'))
  expect(samples.centers).toHaveLength(6)
  for (const { id, red } of samples.centers) {
    if (['A01', 'A02', 'A03'].includes(id)) expect(red, id).toBeGreaterThan(230)
    else expect(red, id).toBeLessThan(20)
  }
  expect(samples.routes).toHaveLength(2)
  for (const red of samples.routes) expect(red).toBeGreaterThan(200)
})

test('fog rolls over fixed discoveries and stays still with reduced motion', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'no-preference' })
  await page.goto('/play/')
  await page.getByRole('tab', { name: 'Map' }).click()
  const fog = page.locator('.atlas-fog')
  const banks = fog.locator('.atlas-fog-bank')
  await expect(banks).toHaveCount(2)
  // A running transform alone doesn't guarantee that the image has any
  // height, especially on the first desktop layout in Firefox.
  const height = await fog.evaluate((el) => el.clientHeight)
  expect(height).toBeGreaterThan(0)
  for (const bank of await banks.all()) {
    await expect.poll(() => bank.evaluate((el) => el.getBoundingClientRect().height)).toBeGreaterThanOrEqual(height)
  }
  const positions = () =>
    fog.locator('.fog-clearing').evaluateAll((spots) => spots.map((spot) => spot.getAttribute('transform')))
  const before = await positions()
  expect(before).toHaveLength(3)
  const wind = () => banks.first().evaluate((el) => getComputedStyle(el).transform)
  const start = await wind()
  await expect.poll(wind).not.toBe(start)
  expect(await positions()).toEqual(before)
  const grains = page.locator('.sand-wind svg').first()
  const glint = page.locator('.sand-wind i').first()
  await expect(grains).toHaveCSS('animation-name', 'sand-drift')
  await expect(glint).toHaveCSS('animation-name', 'sand-glint')
  await expect(grains).toHaveCSS('pointer-events', 'none')
  const still = () => page.locator('.atlas-pin').evaluateAll(pins => pins.map(pin => pin.getAttribute('style')))
  const pins = await still()
  const drift = () => grains.evaluate(el => getComputedStyle(el).transform)
  const initial = await drift()
  await expect.poll(drift).not.toBe(initial)
  expect(await still()).toEqual(pins)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await expect(page.locator('.sand-wind')).toBeHidden()
  await expect(banks.first()).toBeHidden()
  await expect(banks.last()).toBeHidden()
  await expect(fog.locator('image').first()).toBeVisible()
  expect(await positions()).toEqual(before)
})

test('theme toggle persists across reload and the expand view opens and closes', async ({ page }, info) => {
  await page.emulateMedia({ reducedMotion: 'no-preference' })
  await page.goto('/play/')
  await expect(page.getByLabel('Connected')).toBeVisible({ timeout: 15_000 })
  await page.getByRole('tab', { name: 'Map' }).click()
  await page.getByRole('button', { name: '☀ day' }).click()
  await expect(page.getByRole('button', { name: '☾ night' })).toHaveAttribute('aria-pressed', 'true')
  await expect(page.locator('.neq-map-tab')).toHaveAttribute('data-map-theme', 'night')
  await page.reload()
  await expect(page.getByLabel('Connected')).toBeVisible({ timeout: 15_000 })
  await page.getByRole('tab', { name: 'Map' }).click()
  await expect(page.getByRole('button', { name: '☾ night' })).toBeVisible()
  await page.getByRole('button', { name: '⤢ expand' }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.locator('svg[data-mapper]')).toBeVisible()
  await expect(page.locator('.neq-map-tab .atlas-fog-bank').first()).toHaveCSS('animation-play-state', 'paused')
  await expect(dialog.locator('.atlas-fog-bank').first()).toHaveCSS('animation-play-state', 'running')
  await expect(page.locator('.neq-map-tab .sand-wind i').first()).toHaveCSS('animation-play-state', 'paused')
  await expect(dialog.locator('.sand-wind i').first()).toHaveCSS('animation-play-state', 'running')
  await expect(dialog.getByText(/places discovered/)).toBeVisible()
  await page.screenshot({ path: info.outputPath('expanded-map.png') })
  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)
  await expect(page.locator('.neq-map-tab .atlas-fog-bank').first()).toHaveCSS('animation-play-state', 'running')
  await expect(page.locator('.neq-map-tab .sand-wind i').first()).toHaveCSS('animation-play-state', 'running')
  await expect(page.getByRole('button', { name: '⤢ expand' })).toBeFocused()
})

test('phone map can inspect, rotate, center and return to the unfinished turn', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/play/?ui=mobile')
  const draft = page.getByRole('textbox', { name: 'Player input' })
  await draft.fill('I check the map.')
  await page.getByRole('button', { name: 'Adventure menu' }).click()
  await page.locator('.mq-list').getByText('Map', { exact: true }).click()
  const world = page.locator('.atlas-paint')
  await expect(world.locator('.atlas-pin')).toHaveCount(3)
  await expect(world.locator('.fog-clearing')).toHaveCount(3)
  await expect(world.locator('.atlas-track')).toHaveCount(2)
  await expect(world.locator('.atlas-frontier')).toHaveCount(4)
  await expect(page.locator('.atlas-exits')).toHaveCount(2)
  await expect(page.locator('.atlas-exits').first()).toContainText('2 unexplored paths')
  const here = world.locator('[aria-current=location]')
  await expect(here).toHaveAccessibleName(/Town Square/)
  await world.getByRole('button', { name: /Focus .*General Store/ }).click()
  await expect(page.locator('.neq-notes-row.is-focused')).toContainText('General Store')
  await page.getByRole('button', { name: 'Center on party' }).click()
  await expect(here).toBeInViewport()
  const centered = await here.evaluate((el) => {
    const marker = el.getBoundingClientRect()
    const stage = el.parentElement!.getBoundingClientRect()
    return Math.abs(marker.left + marker.width / 2 - stage.left - stage.width / 2)
  })
  expect(centered).toBeLessThan(1)
  await page.getByTitle('Fit discoveries').click()
  await page.setViewportSize({ width: 568, height: 320 })
  await expect(page.locator('.atlas-controls:visible')).toHaveCount(1)
  await page.getByRole('button', { name: 'Zoom in' }).click()
  await page.getByRole('button', { name: 'Zoom out' }).click()
  await page.getByRole('button', { name: 'Map options' }).click()
  await page.getByTitle('Show original chart').click()
  await expect(world).toHaveCount(0)
  await expect(page.locator('.fog-clearing')).toHaveCount(3)
  await expect(page.locator('svg[data-mapper]')).toBeVisible()
  await page.getByRole('button', { name: 'Back to story' }).click()
  await expect(draft).toHaveValue('I check the map.')
})

test('the desktop map and expanded view follow movement and lose re-fogged places together', async ({
  page,
}) => {
  let publish: ((payload: unknown) => void) | undefined
  await page.routeWebSocket('**/socket.io/**', (socket) => {
    const server = socket.connectToServer()
    socket.onMessage((msg) => {
      server.send(msg)
      if (msg === '5' || msg === '40') {
        publish = (data) =>
          socket.send(
            '42' +
              JSON.stringify(['map_data_response', { data, error: data ? undefined : 'Refresh interrupted' }]),
          )
      }
    })
  })
  await page.goto('/play/')
  await page.getByRole('tab', { name: 'Map' }).click()
  await expect(page.locator('.atlas-pin')).toHaveCount(3)
  await expect(page.locator('.sand-place')).toHaveCount(3)
  await page.getByTitle('Show landscape and floor plans').click()
  await page.getByTitle('Expand map').click()
  await expect(page.locator('.atlas-pin')).toHaveCount(6)
  await expect(page.locator('.fog-clearing')).toHaveCount(6)
  const masks = await page.locator('.atlas-fog mask').evaluateAll((nodes) => nodes.map((el) => el.id))
  expect(new Set(masks).size).toBe(2)
  await expect.poll(() => !!publish).toBe(true)
  const { default: original } = await import('../src/components/sheet/__fixtures__/mapDataMidReveal.json', {
    with: { type: 'json' },
  })
  // The bundled town has three revealed landmarks. Only two pins have illustrations
  // because the current location is a beacon. Notes include the third.
  await expect(page.locator('.neq-notes-row img[data-bundled=true][data-ready=true]')).toHaveCount(6)
  await expect(page.locator('.atlas-pin img[data-bundled=true][data-ready=true]')).toHaveCount(4)
  const group = page.locator('.atlas-paint [aria-current=location]')
  const ok = 'a'.repeat(64) + '.webp'
  const missing = 'b'.repeat(64) + '.webp'
  const rejected = page.waitForResponse((r) => r.url().endsWith(missing) && r.status() === 404)
  await page.route('**/media/atlas/*', (route) =>
    route.request().url().endsWith(ok)
      ? route.fulfill({ path: 'src/assets/atlas/wood.webp', contentType: 'image/webp' })
      : route.fulfill({ status: 404 }),
  )
  publish!({
    ...original,
    areaName: 'Different adventure with the same ids',
    area: { ...original.area, art: ok },
    map: {
      ...original.map,
      rooms: original.map.rooms.map((r) => ({
        ...r,
        art: r.id === 'A01' ? ok : r.id === 'A03' ? missing : undefined,
      })),
    },
  })
  await expect(page.locator('.atlas-ground .atlas-custom[data-ready=true]')).toHaveCount(2)
  await expect(page.locator('.atlas-pin .atlas-custom[data-ready=true]')).toHaveCount(2)
  await rejected
  const fallback = page.locator('.atlas-pin .atlas-landmark:not(:has(img))')
  await expect(fallback).toHaveCount(2)
  await expect(fallback.first()).toHaveCSS('background-image', /sites-.*webp/)
  publish!({
    ...original,
    map: {
      ...original.map,
      rooms: original.map.rooms.map((r) => (r.id === 'A03' ? { ...r, art: missing } : r)),
    },
  })
  await expect(page.locator('.atlas-pin img[data-bundled=true][data-ready=true]')).toHaveCount(4)
  const next = { ...original, currentLocationId: 'A03' }
  publish!(next)
  await expect(group).toHaveCount(2)
  await expect(page.locator('.atlas-custom[data-bundled=false]')).toHaveCount(0)
  await expect(page.locator('.atlas-pin img[data-bundled=true][data-ready=true]')).toHaveCount(4)
  await expect(group.first()).toHaveAccessibleName(/East Gate/)
  await expect(group.last()).toHaveAccessibleName(/East Gate/)
  const shrunk = {
    ...original,
    revealed: ['A01'],
    currentLocationId: 'A01',
    undiscoveredCount: 5,
    map: {
      ...original.map,
      rooms: original.map.rooms.map((r) => (r.id === 'A01' ? r : { ...r, name: undefined, type: undefined })),
    },
  }
  publish!(shrunk)
  await expect(page.locator('.atlas-pin')).toHaveCount(2)
  await expect(page.locator('.fog-clearing')).toHaveCount(2)
  await expect(page.locator('.fog-route')).toHaveCount(0)
  await expect(page.locator('.atlas-track')).toHaveCount(0)
  await expect(page.locator('.neq-notes-row')).toHaveCount(2)
  await expect(page.locator('.neq-notes-row img[data-bundled=true]')).toHaveCount(2)
  await expect(page.locator('.atlas-pin img')).toHaveCount(0)
  await expect(page.locator('.neq-map-modal')).not.toContainText('Town Square')
  publish!(null)
  // As on desktop before the refactor, a failed read retains the last
  // confirmed map. Both views must show the failure without restoring rooms.
  await expect(page.locator('.atlas-warning')).toHaveCount(2)
  await expect(page.locator('.neq-map-modal')).toContainText('Refresh interrupted')
  await expect(page.locator('.atlas-pin')).toHaveCount(2)
  publish!(next)
  // The canned shell location is in a different area. Once the transport
  // error clears, the more specific cross-area warning returns in both views.
  await expect(page.locator('.atlas-warning').filter({ hasText: 'Refresh interrupted' })).toHaveCount(0)
  await expect(page.locator('.atlas-warning').filter({ hasText: 'showing HH001' })).toHaveCount(2)
  await expect(page.locator('.atlas-pin')).toHaveCount(6)
})

test('in-play map art is optional, scoped to the active build and stoppable after publication', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const choices: unknown[] = []
  let notify: ((payload: unknown) => void) | undefined
  await page.routeWebSocket('**/socket.io/**', (socket) => {
    const server = socket.connectToServer()
    socket.onMessage((msg) => {
      if (typeof msg === 'string' && msg.startsWith('42["set_build_art"')) {
        choices.push(JSON.parse(msg.slice(2))[1])
        return
      }
      server.send(msg)
      if (msg === '5' || msg === '40')
        notify = (payload) => socket.send('42' + JSON.stringify(['module_creation_progress', payload]))
    })
  })
  await page.goto('/play/?ui=mobile')
  await expect.poll(() => !!notify).toBe(true)
  const build = {
    build_id: 'fresh',
    stage: 3,
    total_stages: 9,
    stage_name: 'Locations',
    percentage: 32,
    message: 'Preparing',
    status: 'running',
    terminal: false,
    map_art: 'builtin',
  }
  notify!(build)
  await page.getByText('Map art · Built-in').click()
  const select = page.getByRole('combobox', { name: 'Map artwork for this adventure' })
  await expect(select).toHaveValue('builtin')
  expect(choices).toEqual([])
  await select.selectOption('terrain')
  await expect.poll(() => choices).toEqual([{ build_id: 'fresh', mode: 'terrain' }])
  notify!({ ...build, map_art: 'terrain' })
  await expect(select).toHaveValue('terrain')
  const done = {
    ...build,
    percentage: 100,
    status: 'published',
    terminal: true,
    success: true,
    map_art: 'terrain',
    art_status: 'Painting',
  }
  notify!(done)
  await page.getByRole('button', { name: 'Stop art' }).click()
  await expect.poll(() => choices.at(-1)).toEqual({ build_id: 'fresh', mode: 'builtin' })
  notify!({ ...done, map_art: null, art_status: 'Remaining images skipped.' })
  await expect(page.getByText('Remaining images skipped.')).toBeVisible()
  notify!({ ...build, build_id: 'next' })
  await expect(page.getByText('Map art · Built-in')).toBeVisible()
  expect(choices).toHaveLength(2)
})

test('a custom interior focuses only real doors and respects re-fogging on a phone', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  let publish: ((data: unknown) => void) | undefined
  await page.routeWebSocket('**/socket.io/**', (socket) => {
    const server = socket.connectToServer()
    // The tab requests a fresh map on open and every five seconds. Once we
    // publish the abbey, the fixture must serve it on those requests too.
    let activeMap: unknown
    server.onMessage((msg) => {
      if (activeMap && typeof msg === 'string' && msg.startsWith('42["map_data_response",')) {
        const [event, payload] = JSON.parse(msg.slice(2))
        socket.send('42' + JSON.stringify([event, { ...payload, data: activeMap }]))
      } else {
        socket.send(msg)
      }
    })
    socket.onMessage((msg) => {
      server.send(msg)
      if (msg === '5' || msg === '40') {
        publish = (data) => {
          activeMap = data
          socket.send('42' + JSON.stringify(['map_data_response', { data }]))
        }
      }
    })
  })
  await page.goto('/play/?ui=mobile')
  await page.getByRole('button', { name: 'Adventure menu' }).click()
  await page.locator('.mq-list').getByText('Map', { exact: true }).click()
  await expect(page.locator('.atlas-pin')).toHaveCount(3)
  await expect.poll(() => !!publish).toBe(true)
  const entry = { id: 'S', name: 'Study', type: 'study', coordinates: 'X1Y1', connections: ['H'] }
  const hall = { id: 'H', name: 'Hall', type: 'great_hall', coordinates: 'X2Y1', connections: ['S', 'C'] }
  const chapel = { id: 'C', name: 'Chapel', type: 'chapel', coordinates: 'X2Y2', connections: ['H'] }
  const base = {
    areaId: 'M001',
    areaName: 'West Abbey',
    area: { areaType: 'monastery' },
    map: {
      mapId: 'M001',
      mapName: 'West Abbey',
      rooms: [entry, hall, chapel],
      grid: { cols: 2, rows: 2, originX: 1, originY: 1 },
    },
    currentLocationId: 'S',
    revealed: ['S', 'H', 'C'],
    undiscoveredCount: 0,
  }
  publish!(base)
  await expect(page.locator('.sand-place')).toHaveCount(3)
  await expect(page.locator('.sand-place[data-symbol=hall]')).toHaveCount(1)
  await expect(page.locator('.sand-place[data-symbol=study]')).toHaveCount(1)
  await expect(page.locator('.sand-place[data-symbol=shrine]')).toHaveCount(1)
  await expect(page.locator('.atlas-track')).toHaveCount(2)
  await page.getByRole('button', { name: 'Map options' }).click()
  await page.getByTitle('Show landscape and floor plans').click()
  const floor = page.locator('.interior-map')
  await expect(floor.locator('.floor-chamber')).toHaveCount(3)
  await expect(floor.locator('.atlas-fog')).toHaveCount(0)
  await expect(floor.locator('.floor-passage')).toHaveCount(2)
  await expect(floor.getByRole('button', { name: 'Passage to Chapel' })).toHaveCount(0)
  await floor.getByRole('button', { name: 'Passage to Hall' }).click()
  await expect(floor.locator('[aria-current=location]')).toHaveText('Study')
  await expect(floor.getByRole('button', { name: 'Passage to Chapel' })).toBeVisible()
  await page.locator('.neq-notes-row-name').filter({ hasText: 'Chapel' }).click()
  await expect(floor.locator('.floor-label[data-focused=true]')).toHaveText('Chapel')
  publish!({
    ...base,
    revealed: ['S'],
    undiscoveredCount: 2,
    map: {
      ...base.map,
      rooms: [
        entry,
        { id: 'H', coordinates: 'X2Y1', connections: ['S'] },
        { id: 'C', coordinates: null, connections: [] },
      ],
    },
  })
  await expect(floor.locator('.floor-chamber')).toHaveCount(1)
  await expect(floor.locator('.fog-clearing')).toHaveCount(1)
  await expect(floor.locator('.floor-door')).toHaveCount(0)
  await expect(floor.locator('.floor-unknown')).toHaveAccessibleName('Unexplored exit from Study')
  await expect(floor).not.toContainText(/Hall|Chapel/)
})

test('the sand compass reveals only named discoveries, with real paths and frontier hints', async ({ page }) => {
  await page.goto('/play/')
  await page.getByRole('tab', { name: 'Map' }).click()
  for (const stage of ['.neq-map-tab', '.neq-map-modal']) {
    if (stage.endsWith('modal')) await page.getByTitle('Expand map').click()
    const compass = page.locator(stage + ' .atlas-paint[data-sand=true]')
    await expect(compass.locator('.sand-place')).toHaveCount(3)
    await expect(compass.locator('.atlas-track')).toHaveCount(2)
    await expect(compass.locator('.atlas-frontier')).toHaveCount(4)
    await expect(compass.locator('.atlas-beacon')).toHaveCount(1)
    await expect(compass).not.toContainText(REDACTED_ROOM_REAL_NAME)
    await expect(compass.locator('[aria-current=location]')).toHaveAccessibleName(/Town Square/)
  }
})
