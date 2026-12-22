import { expect, test, type Page } from '@playwright/test'

test.skip(process.env.NEQ_E2E_EMBER_VISUAL !== '1', 'Requires visual preview inventory and media')

const wordmark = async (page: Page) => {
  const brand = page.locator('.neq-header-brand')
  await expect(brand).toContainText('NeverEndingQuest')
  await expect(brand.locator('img,svg,canvas')).toHaveCount(0)
  await expect(page.locator('body')).toHaveJSProperty('scrollWidth', page.viewportSize()!.width)
}
const story = (page: Page) => page.getByRole('button', { name: '← Story' }).click()
const tab = (page: Page, name: string) => page.getByRole('tab', { name }).click()

for (const width of [1024, 1366, 1920]) {
  test('desktop sheets and dice keep the story and draft at ' + width, async ({ page }, info) => {
    await page.setViewportSize({ width, height: width === 1920 ? 1080 : 768 })
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await page.goto('/play/')
    const input = page.getByLabel('Player input')
    await input.fill('I search the camp. ')
    const log = page.getByRole('log')
    const before = await log.textContent()
    await wordmark(page)
    await page.getByRole('button', { name: 'Focus story' }).click()
    await expect(page.locator('.ember-people')).toBeHidden()
    await page.getByRole('button', { name: /Show character/ }).click()
    await tab(page, 'Inventory')
    await wordmark(page)
    await page.getByRole('button', { name: /^Consumables/ }).click()
    await expect(page.locator('button.pack-row')).toHaveCount(3)
    await page.getByLabel('Search items').fill('healing')
    await expect(page.locator('button.pack-row')).toHaveCount(1)
    await page.getByLabel('Sort inventory').selectOption('quantity')
    await page.getByRole('button', { name: 'Clear', exact: true }).click()
    const compass = page.getByRole('button', { name: 'Moonlit Compass', exact: true })
    await compass.click()
    const details = page.getByRole('dialog', { name: 'Moonlit Compass details' })
    await expect(details).toContainText('2 / 3')
    await expect(details).toBeInViewport()
    await page.screenshot({ path: info.outputPath('inventory.png') })
    await page.keyboard.press('Escape')
    await expect(compass).toBeFocused()
    await tab(page, 'Spells')
    await wordmark(page)
    await page.getByRole('button', { name: /Scroll of Melf/ }).click()
    await expect(page.getByRole('dialog')).toContainText('powdered rhubarb leaf')
    await page.keyboard.press('Escape')
    await tab(page, 'Map')
    await wordmark(page)
    await page.locator('.neq-notes-row').first().click()
    await expect(page.locator('.desk-detail h3')).toContainText(await page.locator('.neq-notes-row-name').first().innerText())
    await story(page)
    await expect(input).toHaveValue('I search the camp. ')
    await page.getByTitle('Roll D20', { exact: true }).click()
    await page.getByRole('button', { name: /Dice tray/ }).click()
    await wordmark(page)
    const tray = page.locator('.mq-dice')
    const rollButton = tray.locator('.mq-gold')
    await rollButton.hover()
    await expect(rollButton).toHaveCSS('background-image', /linear-gradient/)
    for (const sides of [4, 8, 10, 12, 20, 100, 6]) {
      await tray.getByRole('button', { name: 'd' + sides, exact: true }).click()
      if (sides === 100) {
        await tray.getByRole('button', { name: 'Roll d100' }).click()
        await expect(tray).toContainText('Local roll only')
      }
    }
    await tray.getByLabel('Increase Number of dice').click()
    await tray.getByLabel('Decrease Modifier').click()
    await tray.getByRole('button', { name: 'Replace 2d6 − 1' }).click()
    await tray.getByRole('button', { name: 'Add dice' }).click()
    const insert = tray.getByRole('button', { name: 'Insert in draft' })
    await expect(insert).toBeInViewport({ ratio: 1 })
    await page.screenshot({ path: info.outputPath('dice.png') })
    await insert.click()
    await expect(input).toHaveValue(/^I search the camp\. I rolled .*d6.*d6.*d6.*d6/)
    await expect(log).toHaveText(before!)
  })
}

test('a requested check accepts the tray face only on explicit submission', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto('/play/')
  const input = page.getByLabel('Player input')
  await input.fill('Inspect the gate for a check')
  await input.press('Enter')
  const check = page.getByRole('region', { name: 'Requested check' })
  await expect(check).toBeVisible()
  await page.getByRole('button', { name: /Dice tray/ }).click()
  await page.getByLabel('Increase Modifier').click()
  await page.getByRole('button', { name: 'Roll 1d20 + 1' }).click()
  await page.getByRole('button', { name: 'Return to requested check' }).click()
  await expect(check).toBeVisible()
  const raw = (await page.getByTestId('dice-results').innerText()).match(/d20: (\d+)/)![1]
  const submit = page.locator('.neq-dice-submit-controls').getByRole('button', { name: 'Submit rolled dice: ' + raw, exact: true })
  await submit.click()
  await expect(page.getByText(/Your submitted dice .* reveal the concealed door/)).toBeVisible()
})

test('desktop shows only reported initiative, conditions, health and spell slots', async ({ page }, info) => {
  const roster = [
    { name: 'Scout Kira', type: 'npc', initiative: 18, currentHp: 7, maxHp: 14, conditions: ['Blessed'] },
    { name: 'Smashing Jack', type: 'player', controller: 'human', initiative: 17, currentHp: 9, maxHp: 14, isCurrent: true },
    { name: 'Bandit Sentry', type: 'enemy', initiative: 12, currentHp: 4, maxHp: 11, ac: 12, conditions: [{ name: 'Poisoned' }] },
  ]
  await page.routeWebSocket('**/socket.io/**', socket => {
    const server = socket.connectToServer()
    server.onMessage(message => {
      if (typeof message === 'string' && message.startsWith('42')) {
        const [event, payload] = JSON.parse(message.slice(2))
        if (event === 'initiative_data_response') {
          Object.assign(payload, { active: true, round: 2, combatants: roster })
        }
        if (event === 'player_data_response' && payload.dataType === 'spells') {
          payload.data.spellcasting = {
            ability: 'wisdom', spellSaveDC: 12, spellAttackBonus: 4,
            spells: { level1: ['Goodberry'] }, preparedSpells: ['Goodberry'],
            spellSlots: { level1: { current: 0, max: 2 }, level2: { current: 0, max: 0 } },
          }
        }
        message = '42' + JSON.stringify([event, payload])
      }
      socket.send(message)
    })
  })
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/play/')
  await page.getByLabel('Player input').fill('I ask Rusk about the riders.')
  await page.getByRole('button', { name: 'Send', exact: true }).click()
  await expect(page.locator('.mq-talk').last()).toContainText('Nobody had to tell me')
  const order = page.getByLabel('Initiative order', { exact: true })
  await expect(order.locator('.turn-score')).toHaveText(['18', '17', '12'])
  await expect(order.locator('.ember-party-condition')).toHaveText(['Blessed', 'Poisoned'])
  await expect(order.locator('[aria-current=step]')).toContainText('Smashing Jack')
  await expect(page.locator('.neq-combat-value').first()).toHaveText('9/14')
  await expect(order.locator('.ember-party-hp > span').first()).toHaveAttribute('style', /50%/)
  await expect(order.locator('[data-chip=init-enemy]')).toContainText('AC 12')
  await wordmark(page)
  await page.screenshot({ path: info.outputPath('combat.png') })
  await tab(page, 'Spells')
  await expect(page.locator('.mq-slots')).not.toContainText('Level 2')
  await page.getByRole('button', { name: /Level 1 spell slots: 0 of 2/ }).click()
  await expect(page.locator('#mq-level-1')).toBeFocused()
  await page.getByRole('button', { name: 'Goodberry', exact: true }).click()
  await expect(page.getByRole('dialog')).toContainText('Range')
  await page.screenshot({ path: info.outputPath('spells.png') })
})
