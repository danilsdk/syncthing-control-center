const {readFileSync} = require("node:fs")
const assert = require("node:assert/strict")
const { chromium, expect } = require("../../../../frontend/node_modules/@playwright/test")

async function main() {
  const { owner, role, interrupt } = JSON.parse(readFileSync(0, "utf8"))
  const url = new URL(readFileSync(process.argv[2], "ascii"))
  const browser = await chromium.launch({channel: "chromium"})
  try {
    const page = await browser.newPage({viewport: {width: 390, height: 844}})
    await page.route("**/*", route => new URL(route.request().url()).hostname === "127.0.0.1"
      ? route.continue() : route.abort())
    if (owner) assert((await page.request.post(url.origin + "/api/auth/login", {
      data: owner, headers: {Origin: url.origin}
    })).ok())
    const session = owner && page.waitForResponse(r => r.url().endsWith("/api/auth/me") && r.ok())
    await page.goto(url.href)
    if (session) await session
    const open = page.locator("#uninstall summary")
    await open.click()
    await expect(page.locator("#removal-role")).toContainText(role === "center" ? "центр" : "служба")
    await page.locator("#review-removal").click()
    await expect(page.locator("#removal-status")).toContainText("Подтверждён автозапуск", {timeout: 30000})
    await page.locator("#keep-program").click()
    await expect(page.locator("#removal-form")).toBeHidden()
    await open.click()
    await page.locator("#review-removal").click()
    await page.locator("#removal-consent").check()
    const lost = interrupt && page.waitForEvent("requestfailed", r => r.url().endsWith("/removal/apply"))
    await page.locator("#removal-form button").click()
    if (interrupt) return await lost
    await expect(page.locator("h1:visible")).toHaveText("SCC удалён", {timeout: 100000})
    await expect(page.locator("p")).toContainText("Ваши папки")
  } finally { await browser.close() }
}
main().catch(e=>{console.error(e.message.slice(0,500).replace(/http[^ ]+/g,"[local]"), e.stack.split("\n").find(x=>x.includes("at main")));process.exitCode=1})
