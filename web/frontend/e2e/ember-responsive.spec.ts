import { expect, test } from '@playwright/test'

// Keep the compact phone, intermediate rail and desktop paths reachable.
for (const [width, height] of [[360, 800], [390, 844], [390, 460], [844, 390], [793, 496], [760, 800], [761, 800], [1023, 768], [1024, 768]]) {
  test(`public responsive boundary ${width}x${height}`, async ({ page }) => {
    await page.setViewportSize({ width: width!, height: height! })
    await page.goto('/play/')
    const input = page.getByRole('textbox', { name: 'Player input' })
    await expect(input).toBeEnabled()
    await expect(page.locator('.ember-desktop')).toHaveCount(width! >= 1024 ? 1 : 0)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    if (width! <= 760 || (width! < 1024 && height! <= 540)) {
      await page.getByRole('button', {name:'Adventure menu'}).click()
      await expect(page.getByRole('button',{name:'Exit game'})).toBeVisible()
      await page.getByRole('button',{name:'Map',exact:true}).press('Enter')
      await expect(page.locator('[data-page="map"]')).toBeVisible()
      await page.getByRole('button',{name:'Back to story'}).click()
      await page.getByRole('button',{name:'Dice',exact:true}).click()
      await page.getByRole('button',{name:'d4',exact:true}).press('Enter')
      await page.getByRole('button',{name:'Roll 1d4'}).click()
      await expect(page.locator('.mq-score')).toContainText('d4 ·')
      await page.getByRole('button',{name:'Clear results'}).click()
      await expect(page.locator('.mq-score')).toContainText('Choose a die')
      await page.getByRole('button',{name:'Story',exact:true}).click()
    } else if (width! < 1024) {
      await expect(page.getByRole('button', { name: /Exit/ })).toBeInViewport()
      const map = page.getByRole('tab', { name: 'Map', exact: true })
      await map.focus()
      await expect(map).toBeInViewport()
      await map.press('Enter')
      await expect(map).toHaveAttribute('aria-selected', 'true')
      const lastDie = page.getByRole('button', { name: 'D4', exact: true })
      await lastDie.focus()
      await expect(lastDie).toBeInViewport()
      await lastDie.press('Enter')
      await expect(page.getByTestId('dice-results')).toContainText('d4:')
      await page.getByRole('button', { name: 'Clear', exact: true }).click()
      await expect(page.getByTestId('dice-results')).toHaveCount(0)
    }
    await input.scrollIntoViewIfNeeded()
    await expect(input).toBeInViewport()
    await input.fill('Inspect the responsive boundary')
    await input.press('Enter')
    await expect(page.getByText('Inspect the responsive boundary', { exact: true })).toBeVisible()
    await expect(input).toHaveValue('')
  })
}

test('crossing desktop breakpoint preserves draft and selected panel', async ({ page }) => {
  await page.setViewportSize({ width: 1586, height: 992 })
  await page.goto('/play/')
  const input = page.getByRole('textbox', { name: 'Player input' })
  await input.fill('Unsent player draft')
  await page.getByRole('button', { name: 'D20', exact: true }).click()
  await page.getByRole('button', { name: 'D6', exact: true }).click()
  const rolls = await page.getByTestId('dice-results').textContent() ?? ''
  expect(rolls).toMatch(/d20: \d+.*d6: \d+/)
  await page.getByRole('tab', { name: 'Inventory', exact: true }).click()
  for (const [width, height] of [[1023, 768], [390, 844], [844, 390], [1586, 992]]) {
    await page.setViewportSize({ width: width!, height: height! })
    if (width !== 1586) await expect(input).toHaveValue('Unsent player draft')
    if (width === 390 || width === 844) {
      await page.getByRole('button',{name:'Dice',exact:true}).click()
      for (const match of rolls.matchAll(/(d\d+): (\d+)/g)) {
        await expect(page.locator('.mq-score')).toContainText(match[1]+' · '+match[2])
      }
      await page.getByRole('button',{name:'Story',exact:true}).click()
    } else {
      await expect(page.getByTestId('dice-results')).toHaveText(rolls)
      await expect(page.getByRole('tab', { name: 'Inventory', exact: true })).toHaveAttribute('aria-selected', 'true')
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  }
  await expect(page.locator('.ember-desktop')).toHaveCount(1)
  await page.getByRole('button', { name: '← Story' }).click()
  await expect(input).toHaveValue('Unsent player draft')
  await expect(page.getByTestId('dice-results')).toHaveText(rolls)
})
