// Run from check_package.py using the frontend's locked Playwright dependency.
const { readFileSync } = require("node:fs")
const { resolve } = require("node:path")
const { randomBytes } = require("node:crypto")
const { createRequire } = require("node:module")
const assert = require("node:assert/strict")
const frontend = createRequire(resolve(__dirname, "../../../frontend/package.json"))
const { chromium, expect } = frontend("@playwright/test")

async function main() {
  const url = readFileSync(process.argv[2], "ascii")
  const origin = new URL(url).origin
  const browser = await chromium.launch({channel: 'chromium'})
  const external = []
  const errors = []
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    page.on("pageerror", e => errors.push(e.name))
    await page.route("**/*", route => {
      if (new URL(route.request().url()).origin === origin) return route.continue()
      external.push(route.request().resourceType())
      return route.abort()
    })
    let starts = 0, dropState = false
    await page.route(origin + "/setup/center", route => {
      starts++
      dropState = true
      return route.continue()
    })
    await page.route(origin + "/setup/state", route => {
      if (!dropState) return route.continue()
      dropState = false
      return route.abort("connectionreset")
    })
    await page.goto(url)
    const center = page.getByRole("button", { name: /Этот компьютер/ })
    await expect(center).toBeVisible()
    assert.equal(page.url(), origin + "/setup/")
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
    await page.keyboard.press("Tab")
    await expect(center).toBeFocused()
    await page.keyboard.press("Enter")
    await expect(page.getByText("Нет связи с SCC", {exact: true})).toBeVisible()
    await expect(center).toBeHidden()
    const bundled = process.argv[3] === "bundled"
    if (bundled) {
      const prepare = page.getByRole("button", {name: /Подготовить Syncthing/})
      await expect(prepare).toBeVisible({timeout: 20000})
      await page.reload()
      await expect(prepare).toBeVisible()
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
      await prepare.click()
      await expect(page.getByText(/Syncthing подключён/)).toBeVisible({timeout: 90000})
    }
    const password = page.getByLabel("Пароль")
    await expect(password).toBeVisible({ timeout: 90000 })
    assert.equal(starts, 1)
    await page.reload()
    await expect(password).toBeVisible()
    await password.fill(randomBytes(24).toString("base64url"))
    const session = page.waitForResponse(r => r.url() === origin + "/api/auth/me" && r.ok())
    await page.getByRole("button", { name: /Создать и открыть/ }).click()
    await session
    await expect(page).toHaveURL(origin + "/")
    await expect(page.locator("#root")).not.toBeEmpty()
    if (bundled) {
      const nodes = await (await page.request.get(origin + "/api/nodes")).json()
      assert.equal(nodes.total, 1)
      assert.equal(nodes.items[0].display_name, "Этот компьютер")
      assert.equal(nodes.items[0].allow_commands ?? false, false)
      assert.equal(nodes.items[0].api_status, "ok")
    }
    await page.goto(url)
    await expect(page.getByRole("link", { name: "Открыть панель" })).toBeVisible()
    await expect(password).toBeHidden()
    // An expired local key must not lead to another automatic setup attempt.
    await page.route(origin + "/setup/state", route => route.fulfill({ status: 403 }))
    await page.reload()
    await expect(page.getByText("Сеанс настройки завершён")).toBeVisible()
    await expect(page.getByRole("button", { name: "Проверить сейчас" })).toBeHidden()
    assert.equal(await page.evaluate(() => sessionStorage.getItem("scc-setup")), null)
    assert.equal(starts, 1)
    assert.deepEqual(errors, [])
    assert.deepEqual(external, [])
    console.log("Chromium: keyboard, interrupted read, one launch, automatic login and expired session OK")
  } finally {
    await browser.close()
  }
}
main().catch(error => {
  // Avoid printing the session fragment or submitted data on a failed navigation.
  console.error("Panel check failed", error.name, error.stack.split("\n").find(
    line => line.includes("at main (") && line.includes("check_panel.cjs")
  ))
  process.exitCode = 1
})
