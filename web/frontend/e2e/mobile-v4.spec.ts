import { test, expect, type Page } from '@playwright/test'

test.skip(process.env.NEQ_E2E_EMBER_VISUAL !== '1', 'Scripted preview fixture only')
test.use({ viewport: { width: 360, height: 780 } })

const button = (page: Page, name: string) => page.getByRole('button', { name, exact: true })
const draft = (page: Page) => page.getByRole('textbox', { name: 'Player input' })
async function menu(page: Page, name: string) {
  await button(page, 'Adventure menu').click()
  await page.locator('.mq-list').getByText(name, { exact: true }).click()
}
async function ask(page: Page) {
  await draft(page).fill('Inspect the gate for a check')
  await button(page, 'Send').click()
  await expect(button(page, 'Roll d20')).toBeEnabled()
}

test.beforeEach(async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto('/play/')
  await expect(draft(page)).toBeEnabled()
})

test('Story starts at 17px and respects saved reading sizes until restored', async ({ page }) => {
  const story = page.locator('.neq-message-narration .neq-message-text').first()
  await expect(story).toHaveCSS('font-size', '17px')
  await button(page, 'Reading settings').click()
  await page.getByLabel('Text size').selectOption('16')
  await button(page, 'Close').click()
  await page.reload()
  await expect(story).toHaveCSS('font-size', '16px')
  await button(page, 'Reading settings').click()
  await button(page, 'Restore defaults').click()
  await button(page, 'Close').click()
  await expect(story).toHaveCSS('font-size', '17px')
})

test('old automatic 16px becomes 17px without losing reading preferences or later choices', async ({ page }) => {
  const key = 'neq.phone.reading'
  const story = page.locator('.neq-message-narration .neq-message-text').first()
  for (const size of [18, 20, 22, 16]) {
    await page.evaluate(({ key, size }) => {
      localStorage.setItem(key, JSON.stringify({ size, spacious: true, original: true }))
    }, { key, size })
    await page.reload()
    await expect(story).toHaveCSS('font-size', size === 16 ? '17px' : size + 'px')
  }
  await button(page, 'Reading settings').click()
  await expect(page.getByLabel('More line spacing')).toBeChecked()
  await expect(page.getByLabel('Original narration')).toBeChecked()
  await page.getByLabel('Text size').selectOption('16')
  await page.getByLabel('More line spacing').uncheck()
  await page.reload()
  await expect(story).toHaveCSS('font-size', '16px')
})

test('Party folds away and restores the roster without touching the draft', async ({ page }) => {
  const toggle = button(page, 'Party')
  const tray = page.locator('#mq-party-tray')
  await draft(page).fill('I wait for Kira.')
  await expect(tray).toBeHidden()
  await toggle.click()
  await expect(tray).toBeVisible()
  await toggle.click()
  await expect(toggle).toHaveAttribute('aria-expanded', 'false')
  await expect(tray).toBeHidden()
  await toggle.click()
  await expect(tray).toBeVisible()
  await expect(draft(page)).toHaveValue('I wait for Kira.')
})

test('a moving throw settles before the result can be sent or rerolled', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'no-preference' })
  await button(page, 'Dice').click()
  await button(page, 'Roll 1d20').click()
  const result = page.locator('.mq-score')
  await expect(result).toContainText('Rolling')
  await expect(button(page, 'Replace 1d20')).toBeDisabled()
  await expect(button(page, 'Add to Story')).toBeDisabled()
  await expect(result).toHaveText(/^d20 · ([1-9]|1\d|20)$/)
  await expect(button(page, 'Add to Story')).toBeEnabled()
  await expect(button(page, 'Replace 1d20')).toBeEnabled()
})

test('the tray fits above navigation even with twelve dice and browser chrome', async ({ page }) => {
  await button(page, 'Dice').click()
  await button(page, 'Roll 1d20').click()
  for (const full of [false, true]) {
    if (full) {
      await button(page, 'd6').click()
      for (let i = 0; i < 10; i++) await button(page, 'Increase Number of dice').click()
      await button(page, 'Add dice').click()
    }
    for (const [width, height] of [
      [384, 705],
      [320, 568],
      [568, 320],
      [844, 390],
    ]) {
      await page.setViewportSize({ width, height })
      await expect(button(page, 'Add to Story')).toBeEnabled()
      await expect(button(page, 'Add to Story')).toBeInViewport({ ratio: 1 })
      const layout = await page.locator('.mq-dice').evaluate((el) => {
        const bounds = (selector: string) => el.querySelector(selector)!.getBoundingClientRect()
        return {
          overflow: el.scrollHeight - el.clientHeight,
          bottom: bounds('.mq-insert').bottom,
          tabs: document.querySelector('.mq-tabs')!.getBoundingClientRect().top,
          note: bounds('.mq-tray-note').top,
          controls: bounds('.mq-steppers').bottom,
        }
      })
      expect(layout.overflow).toBeLessThanOrEqual(1)
      expect(layout.bottom).toBeLessThanOrEqual(layout.tabs)
      expect(layout.controls).toBeLessThanOrEqual(layout.note)
    }
  }
})

test('free rolls preserve the draft, exclude local arithmetic and travel across orientations', async ({
  page,
}) => {
  await draft(page).fill('I look around.')
  await button(page, 'Dice').click()
  await button(page, 'Increase Modifier').click()
  await button(page, 'Roll 1d20 + 1').click()
  await button(page, 'd6').click()
  await button(page, 'Add dice').click()
  await button(page, 'd100').click()
  await button(page, 'Roll d100').click()
  await expect(button(page, 'Add to Story')).toHaveCount(0)
  await page.setViewportSize({ width: 844, height: 390 })
  await button(page, 'd20').click()
  await button(page, 'Add to Story').click()
  await expect(draft(page)).toHaveValue(/^I look around\. I rolled a \d+ on a d20 and a \d on a d6\.$/)
  await page.setViewportSize({ width: 1366, height: 880 })
  await expect(page.locator('.mq-tabs')).toHaveCount(0)
  await expect(draft(page)).toHaveValue(/^I look around\./)
})

test('reroll stays local until accepted and submits the result on the face once', async ({ page }) => {
  await ask(page)
  await button(page, 'Roll d20').click()
  await button(page, 'Reroll').click()
  const result = await page.locator('.mq-result strong').innerText()
  await expect(page.getByText(/Your submitted dice/)).toHaveCount(0)
  await button(page, 'Use roll').click()
  await expect(page.getByText('Your submitted dice (' + result + ') reveal the concealed door.')).toHaveCount(1)
  await expect(page.locator('.mq-check')).toHaveCount(0)
})

test('unread action stays outside the story after a reroll and jumps to the response', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 568 })
  await ask(page)
  await button(page, 'Roll d20').click()
  await button(page, 'Reroll').click()
  await expect(button(page, 'Use roll')).toBeEnabled()
  const log = page.getByRole('log', { name: 'Game log' })
  await log.evaluate(el => { el.scrollTop = 0 })
  await expect.poll(() => log.evaluate(el => el.scrollTop)).toBe(0)
  await button(page, 'Use roll').click()
  const unread = page.getByRole('button', { name: /New from the DM/ })
  await expect(unread).toBeVisible()
  await draft(page).fill('I study the doorway.')
  for (const [width, height] of [[320, 568], [844, 390], [384, 705]]) {
    await page.setViewportSize({ width, height })
    await expect(unread).toBeInViewport({ ratio: 1 })
    const action = await unread.boundingBox()
    const story = await log.boundingBox()
    const input = await draft(page).boundingBox()
    expect(story!.y + story!.height).toBeLessThanOrEqual(action!.y + 1)
    expect(action!.y + action!.height).toBeLessThanOrEqual(input!.y + 1)
  }
  await unread.click()
  await expect(unread).toBeHidden()
  await expect(page.getByText(/Your submitted dice/)).toBeInViewport()
  await expect(draft(page)).toHaveValue('I study the doorway.')
})

test('manual rolls validate range, then an automatic check delegates to the game', async ({ page }) => {
  await ask(page)
  await page.locator('.mq-request').click()
  await button(page, 'Use my dice').click()
  await page.getByLabel('Die 1', { exact: true }).fill('21')
  await expect(button(page, 'Submit')).toBeDisabled()
  await page.getByLabel('Die 1', { exact: true }).fill('16')
  await button(page, 'Submit').click()
  await expect(page.getByText(/Your submitted dice \(16\)/)).toBeVisible()
  await ask(page)
  await page.locator('.mq-request').click()
  await button(page, 'Roll for me').click()
  await expect(page.getByText(/The engine rolled for you/)).toBeVisible()
})

test('journal and character navigation retain unsent text', async ({ page }) => {
  await draft(page).fill('Can we ask about the gate?')
  await page.locator('.mq-member').first().click()
  await button(page, 'Character details').click()
  await expect(page.locator('.mq-vitals')).toBeVisible()
  await menu(page, 'Journal')
  await page.getByLabel('Search journal').fill('Thornwood')
  await page.locator('.mq-entry').first().click()
  await page.locator('.mq-back').click()
  await expect(page.getByLabel('Search journal')).toHaveValue('Thornwood')
  await button(page, 'Close').click()
  await button(page, 'Story').click()
  await expect(draft(page)).toHaveValue('Can we ask about the gate?')
})

test('deleting a specific save and resetting a campaign each require their own typed confirmation', async ({
  page,
}) => {
  await menu(page, 'Settings')
  const provider = page.getByLabel('Provider', { exact: true })
  await expect(provider).toBeEnabled()
  const original = await provider.inputValue()
  if (original !== 'lmstudio') await provider.selectOption('lmstudio')
  await expect(provider).toBeEnabled()
  await button(page, 'Done').click()
  try {
    await menu(page, 'Load game')
    await expect(button(page, 'Delete selected save')).toBeDisabled()
    await page.locator('.mq-save-list button').first().click()
    await button(page, 'Load game').click()
    await expect(page.getByText('Load this game?')).toBeVisible()
    await button(page, 'Cancel').click()
    await button(page, 'Delete selected save').click()
    for (const action of ['Delete save', 'Reset campaign']) {
      if (action === 'Reset campaign') {
        await button(page, 'Close').click()
        await menu(page, action)
      }
      const code = await page.locator('.mq-warn output').innerText()
      const field = page.getByLabel('Type this code to confirm')
      await expect(field).toHaveValue('')
      await field.fill('00000')
      await expect(button(page, action)).toBeDisabled()
      await field.fill(code)
      await expect(button(page, action)).toBeEnabled()
      await button(page, 'Cancel').click()
      await expect(page.locator('.mq-warn')).toHaveCount(0)
    }
  } finally {
    if (original !== 'lmstudio') {
      await page.reload()
      await menu(page, 'Settings')
      await provider.selectOption(original)
      await expect(provider).toBeEnabled()
    }
  }
})

test('long party names, original DM text and a two-face check survive reformatting', async ({ page }, info) => {
  const longName = 'Valandrielle Winterthorn of the Northern Marches'
  const speaker = 'Seraphina Silverleaf'
  const words = 'I can hear someone on the road.'
  const narration =
    'A riderless horse emerges from the fog.\n' +
    speaker +
    ' says, “' +
    words +
    '”\nFresh tracks lead north into the pines.'
  // Change only the local sample data entering this test browser.
  const adapt = (message: string) => {
    if (message.startsWith('42')) {
      const [event, payload] = JSON.parse(message.slice(2))
      if (event === 'party_data_response') {
        payload.members[0].name = longName
        payload.members[1].name = speaker
      }
      if (event === 'game_output' && payload.message_id === 'ember-dm') payload.content = narration
      if (event === 'roll_prompt' && payload.prompt) {
        payload.prompt.faces = 2
        payload.prompt.netMode = 'advantage'
      }
      message = '42' + JSON.stringify([event, payload])
    }
    return message
  }
  // The initial narration can arrive over polling before the WebSocket upgrade.
  await page.route('**/socket.io/**', async (route) => {
    if (route.request().method() !== 'GET' || !route.request().url().includes('transport=polling')) {
      await route.continue()
      return
    }
    const response = await route.fetch()
    const body = (await response.text()).split('\x1e').map(adapt).join('\x1e')
    await route.fulfill({ response, body })
  })
  await page.routeWebSocket('**/socket.io/**', (socket) => {
    const server = socket.connectToServer()
    server.onMessage((message) => socket.send(typeof message === 'string' ? adapt(message) : message))
  })
  await page.setViewportSize({ width: 320, height: 568 })
  await page.reload()
  const quote = page.locator('.mq-talk')
  await expect(quote).toContainText(words)
  await expect(quote).not.toContainText('“')
  await expect(button(page, longName)).toBeVisible()
  await button(page, longName).click()
  await expect(page.getByRole('dialog')).toContainText(longName)
  await button(page, 'Close').click()
  await button(page, 'Reading settings').click()
  await page.getByLabel('Original narration').check()
  await button(page, 'Close').click()
  await expect(page.locator('.neq-message-narration .neq-message-text')).toHaveText(narration)
  await button(page, 'Reading settings').click()
  await page.getByLabel('Original narration').uncheck()
  await button(page, 'Close').click()
  await draft(page).fill('Inspect the gate for a check')
  await button(page, 'Send').click()
  await button(page, 'Roll 2d20').click()
  const result = await page.locator('.mq-result strong').innerText()
  expect(result).toMatch(/^\d+ & \d+$/)
  await page.setViewportSize({ width: 390, height: 844 })
  await page.screenshot({ path: info.outputPath('conversation.png') })
  await button(page, 'Use rolls').click()
  await expect(
    page.getByText('Your submitted dice (' + result.replace(' & ', ', ') + ') reveal the concealed door.'),
  ).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
})

test('current versions give information without offering an update', async ({ page }) => {
  await menu(page, 'Version & updates')
  await expect(page.getByRole('dialog')).toContainText('Installed version')
  await expect(button(page, 'Proceed with Update')).toHaveCount(0)
  await button(page, 'Done').click()
  await expect(draft(page)).toBeEnabled()
})

test('People keeps the six scores together and stacks the detail actions on phones', async ({ page }) => {
  await menu(page, 'Party & nearby')
  const sheet = page.locator('.neq-npc-character-sheet').first()
  for (const [width, height] of [
    [320, 568],
    [390, 844],
    [568, 320],
    [844, 390],
  ]) {
    await page.setViewportSize({ width, height })
    const scores = sheet.locator('.neq-npc-abilities .neq-npc-ability-score')
    await expect(scores).toHaveCount(6)
    const positions = await scores.evaluateAll((els) => els.map((el) => el.getBoundingClientRect().top))
    expect(new Set(positions).size).toBe(1)
    expect(await sheet.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)).toBe(true)
    const links = sheet.locator('.neq-npc-detail-button:visible')
    expect(
      new Set(await links.evaluateAll((els) => els.map((el) => el.getBoundingClientRect().left))).size,
    ).toBe(1)
  }
})

test('Pack, character sheet and companions share the same art as Spells and abilities', async ({ page }) => {
  const icon = async (selector: string, name: string) => {
    const img = page.locator(selector).filter({ hasText: name }).first().locator('img.mq-tile')
    await img.scrollIntoViewIfNeeded()
    await expect.poll(() => img.evaluate((e: HTMLImageElement) => e.naturalWidth)).toBe(128)
    return img.getAttribute('src')
  }
  await button(page, 'Pack').click()
  const maul = await icon('.mq-item summary', 'Maul')
  const potion = await icon('.mq-item summary', 'Potion of Healing')
  const compass = await icon('.mq-item summary', 'Moonlit Compass')
  const berry = await icon('.mq-item summary', 'Goodberry')
  const arrow = await icon('.mq-item summary', 'Acid Arrow')
  expect(new Set([maul, potion, compass, berry, arrow]).size).toBe(5)
  await button(page, 'Spells').click()
  const rage = await icon('.mq-item summary', 'Rage')
  expect(await icon('.mq-item summary', 'Unarmored Defense')).not.toBe(rage)
  expect(await icon('.mq-item summary', 'Potion of Healing')).toBe(potion)
  expect(await icon('.mq-item summary', 'Moonlit Compass')).toBe(compass)
  await button(page, 'Character').click()
  expect(await icon('.mq-entry-label', 'Maul')).toBe(maul)
  expect(await icon('.mq-entry-label', 'Rage')).toBe(rage)
  await menu(page, 'Party & nearby')
  await page
    .locator('.neq-npc-character-sheet')
    .first()
    .getByRole('button', { name: 'Spells', exact: true })
    .click()
  expect(await icon('.neq-npc-modal-spell-item', 'Goodberry')).toBe(berry)
  expect(await icon('.neq-npc-modal-spell-item', 'Acid Arrow')).toBe(arrow)
})

test('multi-die results clear the buttons when the phone turns sideways', async ({ page }) => {
  await button(page, 'Dice').click()
  await button(page, 'd6').click()
  for (let i = 1; i < 6; i++) await button(page, 'Increase Number of dice').click()
  await button(page, 'Roll 6d6').click()
  const faces = page.locator('.mq-score > span')
  await expect(faces).toContainText('d6')
  const result = await faces.innerText()
  for (const [width, height] of [
    [568, 320],
    [844, 390],
    [320, 568],
  ]) {
    await page.setViewportSize({ width, height })
    await expect(faces).toHaveText(result)
    const bottom = await faces.evaluate((el) => el.getBoundingClientRect().bottom)
    const top = await button(page, 'Replace 6d6').evaluate((el) => el.getBoundingClientRect().top)
    expect(bottom).toBeLessThanOrEqual(top)
  }
})

test('combat follows the server order above Story and returns to the party without losing the draft', async ({
  page,
}) => {
  let update: ((data: Record<string, unknown>) => void) | undefined
  let roster: Record<string, unknown> = { active: false, combatants: [] }
  await page.routeWebSocket('**/socket.io/**', (socket) => {
    const server = socket.connectToServer()
    server.onMessage((message) => {
      if (typeof message === 'string' && message.startsWith('42')) {
        const [event, payload] = JSON.parse(message.slice(2))
        if (event === 'initiative_data_response')
          message = '42' + JSON.stringify([event, { ...payload, ...roster }])
      }
      socket.send(message)
    })
    // A socket can open while Engine.IO is still receiving polling packets.
    // Wait for the client to upgrade or connect directly before injecting turns.
    socket.onMessage((message) => {
      server.send(message)
      if (message === '5' || message === '40') {
        update = (data) => {
          roster = data
          socket.send('42' + JSON.stringify(['initiative_data_response', data]))
        }
      }
    })
  })
  await page.reload()
  await expect(draft(page)).toBeEnabled()
  await expect.poll(() => !!update).toBe(true)
  await draft(page).fill('I check on Kira.')
  await button(page, 'Party').click()
  await expect(page.getByLabel('Party members')).toBeVisible()
  await button(page, 'Party').click()
  await expect(page.getByLabel('Party members')).toBeHidden()
  const party = [
    { name: 'Smashing Jack', type: 'player', controller: 'human', initiative: 17, currentHp: 9, maxHp: 14 },
    {
      name: 'Scout Kira',
      type: 'npc',
      controller: 'actor_agent',
      initiative: 18,
      currentHp: 0,
      maxHp: 12,
      downed: true,
    },
    ...Array.from({ length: 6 }, (_, i) => ({
      name: 'Wolf_' + (i + 1),
      type: 'enemy',
      monsterType: 'Wolf',
      controller: 'actor_agent',
      initiative: 15 - i,
      currentHp: 6,
      maxHp: 11,
    })),
  ]
  const turn = (id: number) => ({
    active: true,
    round: 2,
    combatants: party.map((actor, i) => ({ ...actor, combatantId: 'actor-' + i, isCurrent: id === i })),
  })
  await page.setViewportSize({ width: 320, height: 568 })
  update!(turn(7))
  const rail = page.getByLabel('Initiative order')
  await expect(page.getByLabel('Combat, round 2')).toBeVisible()
  await expect(rail.getByRole('button').first()).toHaveAccessibleName(/Smashing Jack/)
  await expect(rail.getByRole('button').nth(1)).toHaveAccessibleName(/unconscious/)
  await expect(page.getByText('6 enemies')).toBeVisible()
  const active = rail.locator('[aria-current="step"]')
  await expect(active).toHaveAccessibleName('Wolf 6, Enemy, Initiative 10')
  await expect(active).toBeInViewport({ ratio: 0.98 })
  await active.click()
  const detail = page.getByRole('dialog', { name: 'Wolf 6' })
  await expect(detail).toContainText('HP 6 / 11')
  await expect(detail).toContainText('Current turn')
  expect(
    await detail.locator('.ember-dialog-card').evaluate((el) => el.clientHeight < innerHeight * 0.75),
  ).toBe(true)
  await button(page, 'Close').click()
  update!(turn(0))
  await expect(active).toHaveAccessibleName(/Smashing Jack/)
  await expect(active).toBeInViewport({ ratio: 0.98 })
  await expect(page.locator('.mq-turn-line')).toContainText('Your turn')
  await page.setViewportSize({ width: 568, height: 320 })
  await expect(draft(page)).toHaveValue('I check on Kira.')
  expect(await page.locator('.mq-log-host').evaluate((e) => e.clientHeight)).toBeGreaterThan(70)
  update!({
    ...turn(2),
    recovery: { required: true, message: 'Combat needs attention', actions: ['load', 'reset'] },
  })
  await expect(page.getByRole('alert').filter({ hasText: 'Combat needs attention' })).toBeVisible()
  await expect(active).toHaveCount(0)
  update!({
    active: true,
    round: 3,
    combatants: [
      { name: 'Smashing Jack', type: 'player' },
      { name: 'Wraith', type: 'enemy' },
    ],
  })
  await expect(active).toHaveAccessibleName('Smashing Jack, Player')
  await expect(rail.locator('.mq-token b')).toHaveCount(0)
  update!({ active: false, combatants: [] })
  await expect(button(page, 'Party')).toHaveAttribute('aria-expanded', 'false')
  await button(page, 'Party').click()
  await expect(page.getByLabel('Party members')).toBeVisible()
  await expect(rail).toHaveCount(0)
  await expect(draft(page)).toHaveValue('I check on Kira.')
})

test('Nearby drops over Story, shows large portraits and returns to the same draft', async ({ page }) => {
  await draft(page).fill('I keep watch.')
  await page.locator('.mq-near').click()
  const sheet = page.getByRole('dialog', { name: 'Nearby' })
  await expect(sheet).toBeVisible()
  const face = sheet.locator('.mq-face').first()
  await expect(face).toBeVisible()
  expect((await face.boundingBox())!.width).toBeGreaterThanOrEqual(80)
  const portrait = sheet.locator('.mq-member').first()
  await expect(portrait).toHaveCSS('border-top-width', '0px')
  await expect(portrait).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)')
  await expect(face).toHaveCSS('border-radius', '50%')
  await expect(portrait.locator('span').last()).not.toHaveText('')
  await page.keyboard.press('Escape')
  await expect(sheet).toBeHidden()
  await button(page, 'Map').click()
  await expect(page.locator('.atlas-ground')).toBeVisible()
  await expect(page.locator('.atlas-pin')).toHaveCount(3)
  await expect(page.locator('.atlas-track')).toHaveCount(2)
  await button(page, 'Back to story').click()
  await expect(draft(page)).toHaveValue('I keep watch.')
})

test.describe('touch input', () => {
  test.use({ hasTouch: true })
  test('one tap sends one typed line and one scene request while the keyboard owns focus', async ({ page }) => {
    const requests: string[] = []
    let connected = false
    await page.routeWebSocket('**/socket.io/**', (client) => {
      const server = client.connectToServer()
      client.onMessage(msg => {
        if (msg === '5' || msg === '40') connected = true
        if (typeof msg === 'string' && msg.startsWith('42')) {
          const [event] = JSON.parse(msg.slice(msg.indexOf('[')))
          if (event === 'user_input' || event === 'generate_image') requests.push(event)
          if (event === 'generate_image') return // hold the mock response
        }
        server.send(msg)
      })
    })
    await page.reload()
    await expect.poll(() => connected).toBe(true)
    await draft(page).tap()
    await draft(page).fill('Inspect the gate for a check')
    const image = button(page, 'Generate an image for this scene').first()
    await image.tap()
    await expect(page.getByText('Painting scene…')).toBeVisible()
    await expect(button(page, 'Image generation in progress')).toBeDisabled()
    await expect(draft(page)).toBeFocused()
    await button(page, 'Send').tap()
    await expect(button(page, 'Roll d20')).toBeEnabled()
    expect(requests).toEqual(['generate_image', 'user_input'])
  })
})
