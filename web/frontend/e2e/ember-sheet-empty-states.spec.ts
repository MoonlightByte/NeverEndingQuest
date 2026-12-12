import { expect, test } from '@playwright/test'

test.skip(process.env.NEQ_E2E_EMBER_VISUAL !== '1', 'Only the isolated scripted preview; no campaign or provider calls')

test('non-caster notice is readable on desktop, phone and intermediate layouts', async ({ page }, info) => {
  await page.setViewportSize({ width: 1024, height: 768 })
  await page.goto('/play/')
  await page.getByRole('tab', { name: 'Spells & Magic', exact: true }).click()
  const notice = page.locator('.neq-no-spells')
  await expect(notice).toContainText('This character does not have spellcasting abilities.')
  await expect(notice).toHaveCSS('background-color', 'rgb(25, 26, 21)')
  await expect(notice).toHaveCSS('color', 'rgb(234, 226, 210)')
  await expect(notice).toHaveCSS('border-top-color', 'rgb(75, 65, 49)')
  await expect(notice).toHaveCSS('font-size', '18px')
  await expect(notice).toHaveAttribute('role', 'status')
  const consumable = page.locator('.neq-consumable').first()
  await expect(consumable).toHaveText('[1x]')
  await expect(consumable).toHaveCSS('background-color', 'rgb(25, 26, 21)')
  await expect(consumable).toHaveCSS('color', 'rgb(213, 180, 123)')
  await expect(consumable).toHaveCSS('border-top-color', 'rgb(75, 65, 49)')
  await page.evaluate(() => document.fonts.ready)
  await page.screenshot({ path: info.outputPath('non-caster-desktop.png') })
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole('button', { name: 'Spells', exact: true }).click()
  await expect(notice).toBeVisible()
  await expect(notice).toHaveCSS('font-size', '16px')
  await expect(notice).toHaveAttribute('role', 'status')
  await page.setViewportSize({ width: 900, height: 844 })
  await expect(notice).toHaveCSS('background-color', 'rgb(44, 44, 44)')
  await expect(notice).toHaveCSS('color', 'rgb(136, 136, 136)')
  await expect(notice).toHaveCSS('border-top-color', 'rgb(68, 68, 68)')
  await expect(consumable).toHaveText('[1x]')
  await expect(consumable).toHaveCSS('background-color', 'rgb(102, 102, 102)')
  await expect(consumable).toHaveCSS('color', 'rgb(255, 255, 255)')
  await expect(notice).not.toHaveAttribute('role')
})

for (const state of ['empty', 'error']) test(`NPC ${state} uses the shared desktop status surface and the accessible phone status`, async ({ page }, info) => {
  // Transform only the isolated fixture's NPC response; retain the real
  // Socket.IO client/store/component path and all unrelated game state.
  await page.routeWebSocket('**/socket.io/**', socket => {
    const server = socket.connectToServer()
    server.onMessage(message => {
      if (typeof message === 'string' && message.startsWith('42')) {
        const [event, payload] = JSON.parse(message.slice(2))
        if (event === 'player_data_response' && payload.dataType === 'npcs') {
          payload.data = []
          if (state === 'error') payload.error = 'NPC data unavailable in this test'
          message = `42${JSON.stringify([event, payload])}`
        }
      }
      socket.send(message)
    })
  })
  await page.setViewportSize({ width: 1586, height: 992 })
  await page.goto('/play/')
  await page.getByRole('button', { name: 'Ranger Elen full character details', exact: true }).click()
  const notice = page.locator(`.ember-sheet-status[data-state="${state}"]`)
  // The current desktop opens NPC details in a portal outside the main grid.
  await expect(notice).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)')
  await expect(notice).toHaveCSS('font-size', '14px')
  await expect(notice).toHaveCSS('color', state === 'error' ? 'oklch(0.704 0.191 22.216)' : 'rgb(136, 136, 136)')
  await expect(notice).toHaveAttribute('role', state === 'error' ? 'alert' : 'status')
  await page.evaluate(() => document.fonts.ready)
  await page.screenshot({ path: info.outputPath(`npc-${state}-desktop.png`) })
  await page.keyboard.press('Escape')
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole('button', { name:'Adventure menu' }).click()
  await page.getByRole('button', { name:'Party & nearby' }).click()
  await expect(notice).toHaveCSS('font-size', '16px')
  await expect(notice).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)')
  await expect(notice).toHaveAttribute('role', state === 'error' ? 'alert' : 'status')
})
