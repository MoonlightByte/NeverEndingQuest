import { expect, test } from '@playwright/test'

test.skip(process.env.NEQ_E2E_EMBER_VISUAL !== '1', 'Requires the outpost roster')

for (const width of [1440, 390]) {
  test(`Rusk dialogue and manual retry at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 })
    await page.goto('/play/')
    const input = page.getByRole('textbox', { name: 'Player input' })
    const send = page.getByRole('button', { name: 'Send', exact: true })
    const replies = page.locator('.mq-talk').filter({ hasText: 'Rusk' })
    await expect(input).toBeEnabled()
    await input.fill('I ask Rusk about the riders.')
    await send.click()
    await expect(replies.filter({ hasText: 'Nobody had to tell me' })).toHaveCount(1)
    const action = 'I ask Rusk which stretch of the trail gave his lookouts the best view of the dispatch riders.'
    await input.fill(action)
    await send.click()
    await expect(page.getByText(/distracted by my pet dragon/)).toBeVisible()
    await expect(input).toHaveValue(action)
    await expect(page.getByText(/press Send to try again/i)).toBeVisible()
    const retry = replies.filter({ hasText: 'You want a stretch?' })
    await expect(retry).toHaveCount(0)
    await send.click()
    await expect(retry).toHaveCount(1)
    await expect(retry.locator('b')).toHaveText('Rusk')
    const gesture = 'His eyes flick toward the guards, then back to you.'
    await expect(page.locator('.mq-line').filter({ has: retry })).toContainText(
      /You want a stretch\?.*His eyes flick toward the guards, then back to you\..*Ask me something worth answering\./s,
    )
    await expect(replies.filter({ hasText: gesture })).toHaveCount(0)
    await expect(replies.filter({ hasText: 'Ask me something worth answering.' })).toHaveCount(1)
    await expect(retry).not.toContainText('Rusk rolls his shoulder')
    await expect(input).toHaveValue('')
    await expect(input).toBeEnabled()
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  })
}
