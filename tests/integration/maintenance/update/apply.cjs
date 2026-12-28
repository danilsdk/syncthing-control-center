const { readFileSync } = require("node:fs")
const assert = require("node:assert/strict")
const { chromium, expect } = require("../../../../frontend/node_modules/@playwright/test")

async function main() {
  const url = readFileSync(process.argv[2], "ascii")
  const { owner, file, action } = JSON.parse(readFileSync(0, "utf8"))
  const origin = new URL(url).origin
  const browser = await chromium.launch({channel: "chromium"})
  try {
    const page = await browser.newPage({viewport: {width: 390, height: 844}})
    await page.route("**/*", route => new URL(route.request().url()).origin === origin
      ? route.continue() : route.abort())
    assert((await page.request.post(origin + "/api/auth/login", {
      data: owner, headers: {Origin: origin}
    })).ok())
    await page.goto(url)
    await page.locator("#maintenance summary").click()
    await page.locator("#update-file").waitFor()
    const preview = page.waitForResponse(r => r.url().endsWith("/update/check"), {timeout: 120000})
    await page.locator("#update-file").setInputFiles(file)
    const result = await preview
    if (action === "space" || action === "reject") {
      assert.equal(result.status(), action === "space" ? 507 : 400)
      await expect(page.locator("#install-update")).toBeHidden()
      return
    }
    assert.equal(result.status(), 200)
    await expect(page.locator("#update-info")).toContainText("Подпись и совместимость проверены")
    if (action === "cancel") {
      await page.locator("#cancel-update").click()
      await expect(page.locator("#install-update")).toBeHidden()
      return
    }
    const response = page.waitForResponse(r => r.url().endsWith("/update/apply"), {timeout: 160000})
    await page.locator("#install-update").click()
    assert.equal((await response).status(), 202)
  } finally { await browser.close() }
}
main().catch(e => { console.error(e.message); process.exitCode = 1 })
