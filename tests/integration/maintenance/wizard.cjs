// Run only on a temporary wizard profile. Never print the setup URL or password.
const { readFileSync } = require("node:fs")
const { resolve } = require("node:path")
const { createRequire } = require("node:module")
const assert = require("node:assert/strict")
const frontend = createRequire(resolve(__dirname, "../../../frontend/package.json"))
const { chromium, expect } = frontend("@playwright/test")

async function main() {
  const url = readFileSync(process.argv[2], "ascii")
  const data = JSON.parse(readFileSync(0, "utf8"))
  const origin = new URL(url).origin
  const browser = await chromium.launch({ channel: "chromium" })
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    const errors = []
    page.on("pageerror", e => errors.push(e.name))
    await page.route("**/*", route => new URL(route.request().url()).origin === origin
      ? route.continue() : route.abort())
    const session = await page.request.post(origin + "/api/auth/login", {
      data, headers: { Origin: origin }
    })
    assert(session.ok())
    let submitted = 0
    await page.route(origin + "/setup/maintenance/backup", async route => {
      submitted++
      const response = await route.fetch()
      assert.equal(response.status(), 202)
      await route.abort("connectionreset")
    })
    await page.goto(url)
    await page.locator("#maintenance summary").click()
    await expect(page.locator("#build-info")).toContainText("PostgreSQL")
    await expect(page.locator("#copy-list")).toContainText("До обновления")
    await page.locator("#backup").click()
    await expect(page.locator("#copy-status")).toContainText("Копия запланирована")
    await expect(page.locator("#backup")).toBeHidden()
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
    assert.equal(submitted, 1)
    assert.deepEqual(errors, [])
    console.log("Chromium: one request, lost response, queue observed without replay")
  } finally {
    await browser.close()
  }
}

main().catch(error => {
  console.error("Maintenance check failed", error.name, error.stack.split("\n").find(
    line => line.includes("at main (") && line.includes("wizard.cjs")
  ))
  process.exitCode = 1
})
