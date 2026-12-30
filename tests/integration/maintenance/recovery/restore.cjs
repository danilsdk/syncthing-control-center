const { readFileSync } = require("node:fs")
const assert = require("node:assert/strict")
const { chromium, expect } = require("../../../../frontend/node_modules/@playwright/test")

async function main() {
  const url = readFileSync(process.argv[2], "ascii")
  const owner = JSON.parse(readFileSync(0, "utf8"))
  const browser = await chromium.launch({channel: "chromium"})
  try {
    const page = await browser.newPage({viewport: {width: 390, height: 844}})
    let posts = 0
    await page.route("**/setup/recovery/apply", async route => {
      posts++
      const response = await route.fetch()
      assert.equal(response.status(), 202)
      await route.abort("connectionreset")
    })
    await page.goto(url)
    const open = page.locator("#recovery summary")
    await open.click()
    await expect(page.locator("#recovery-info")).toContainText("PostgreSQL")
    await page.locator("#cancel-restore").click()
    assert.equal(posts, 0)
    await open.click()
    await page.fill("#restore-password", owner.password)
    await page.locator("#restore button").first().click()
    await expect(page.locator("#recovery-result")).toContainText("Центр восстановлен", {timeout: 60000})
    assert.equal(posts, 1)
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
  } finally { await browser.close() }
}
main().catch(e => { console.error(e.message); process.exitCode = 1 })
