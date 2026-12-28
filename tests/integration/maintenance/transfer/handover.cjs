const { readFileSync } = require("node:fs")
const assert = require("node:assert/strict")
const { chromium, expect } = require("../../../../frontend/node_modules/@playwright/test")

async function main() {
  const {owner, target, file} = JSON.parse(readFileSync(0, "utf8"))
  const sourceURL = new URL(readFileSync(process.argv[2], "ascii"))
  const destURL = new URL(readFileSync(target, "ascii"))
  const browser = await chromium.launch({channel: "chromium"})
  try {
    async function wizard(url, login) {
      const page = await browser.newPage({viewport: {width: 390, height: 844}})
      await page.route("**/*", route => new URL(route.request().url()).origin === url.origin
        ? route.continue() : route.abort())
      if (login) assert((await page.request.post(url.origin + "/api/auth/login", {
        data: owner, headers: {Origin: url.origin}
      })).ok())
      await page.goto(url.href)
      return page
    }
    const to = await wizard(destURL)
    await to.locator("#receive-center summary").click()
    await to.locator("#recipient").click()
    await expect(to.locator("#transfer-code")).toBeVisible()
    const from = await wizard(sourceURL, true)
    await from.locator("#send-center summary").click()
    await from.fill("#send-code", await to.locator("#transfer-code").innerText())
    await from.check("#send-consent")
    await from.waitForResponse(r => r.url().endsWith("/api/auth/me") && r.ok())
    await from.locator("#send-form button").click()
    const downloaded = from.waitForEvent("download", {timeout: 60000})
    await from.locator("#download-center").click()
    await (await downloaded).saveAs(file)
    const data = readFileSync(file)
    assert(!data.includes(owner.password))
    await to.locator("#transfer-file").setInputFiles({
      name:"damaged.sccmove", mimeType:"application/octet-stream", buffer:data.subarray(0, data.length-1)
    })
    await to.locator("#receive-form button").click()
    await expect(to.locator("#transfer-status")).toContainText("повреждён", {timeout: 15000})
    if (!await to.locator("#receive-form").isVisible()) await to.locator("#recipient").click()
    await to.locator("#transfer-file").setInputFiles(file)
    const response = to.waitForResponse(r => r.url().endsWith("/transfer/receive"))
    await to.locator("#receive-form button").click()
    assert.equal((await response).status(), 202)
  } finally { await browser.close() }
}
main().catch(e => { console.error(e.name, e.stack.split("\n").find(x => x.includes("at main"))); process.exitCode = 1 })
