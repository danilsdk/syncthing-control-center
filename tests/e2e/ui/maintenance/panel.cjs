const assert = require("node:assert/strict")
const { readFileSync } = require("node:fs")
const { createRequire } = require("node:module")
const { resolve } = require("node:path")
const frontend = createRequire(resolve(__dirname, "../../../../frontend/package.json"))
const { chromium, expect } = frontend("@playwright/test")

async function installed(check) {
  const url = readFileSync(process.argv[2], "ascii")
  const input = JSON.parse(readFileSync(0, "utf8"))
  const { origin, hash } = new URL(url)
  const browser = await chromium.launch({ channel: "chromium" })
  const unexpected = []
  try {
    async function open(account, width, wizard = true) {
      const page = await browser.newPage({ viewport: { width, height: 844 } })
      page.on("pageerror", e => unexpected.push(e.name))
      await page.route("**/*", route => {
        const request = route.request()
        const target = new URL(request.url())
        if (target.origin !== origin || request.url().includes(hash.slice(1)) ||
            (!target.pathname.startsWith("/setup/") && request.headers()["x-scc-setup"])) {
          unexpected.push("unexpected request")
          return route.abort()
        }
        return route.continue()
      })
      const login = await page.request.post(origin + "/api/auth/login", {
        data: account, headers: { Origin: origin },
      })
      assert(login.ok())
      const session = await login.json()
      if (wizard) {
        await page.goto(url)
        await page.waitForURL(origin + "/setup/")
      }
      await page.goto(origin + "/#/overview")
      const panel = page.locator(".maintenance")
      if (session.user.role !== "operator") await panel.locator("summary").first().click()
      return { page, panel, session }
    }
    await check({ open, input, origin, key: hash.slice(1) })
    assert.deepEqual(unexpected, [])
  } finally {
    await browser.close()
  }
}

async function addObserver(page, origin, session) {
  const headers = { Origin: origin, "X-CSRF-Token": session.csrf_token }
  const account = { login: "observer", password: require("node:crypto").randomBytes(24).toString("hex") }
  const operators = origin + "/api/access/operators"
  const added = await page.request.post(operators, { headers, data: account })
  assert.equal(added.status(), 201)
  const path = operators + "/" + (await added.json()).id
  const get = async url => (await page.request.get(url)).json()
  const nodes = origin + "/api/nodes"
  const [node] = (await get(nodes)).items
  const [folder] = (await get(nodes + "/" + node.id + "/folders")).items
  assert.equal(folder.label, "Pairing test")
  const grant = await page.request.put(path + "/folders/" + folder.id + "/observation", {
    headers, data: { action: "allow", expected: await get(path + "/review") },
  })
  assert.equal(grant.status(), 204)
  return account
}

module.exports = { installed, expect, addObserver }

if (require.main === module) installed(async ({ open, input, origin, key }) => {
  const { account, build, created } = input
  const { page, panel, session } = await open(account, created ? 1366 : 390)
  await expect(panel.locator("code")).toHaveText(build)
  await expect(panel.locator("section").filter({ hasText: "Устройства" }).locator(".badge")).toHaveCount(1)
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
  if (process.env.SCC_PANEL_SCREEN) await panel.screenshot({ path: process.env.SCC_PANEL_SCREEN })
  if (created) {
    await expect(panel.locator(".backup")).toContainText(created.slice(11, 19) + " UTC")
    await expect(panel).not.toContainText("Копия в очереди")
    return
  }
  const observer = await addObserver(page, origin, session)
  const other = await open(observer, 390, false)
  await expect(other.page.getByText("Доступные папки")).toBeVisible()
  await expect(other.panel).toHaveCount(0)
  const denied = await other.page.request.get(origin + "/setup/maintenance", {
    headers: { "X-SCC-Setup": key },
  })
  assert.equal(denied.status(), 403)
  const missing = await open(account, 1366, false)
  await expect(missing.panel).toContainText("Нет локальной сессии")
  let posts = 0
  await page.route(origin + "/setup/maintenance/backup", async route => {
    posts++
    const response = await route.fetch()
    assert.equal(response.status(), 202)
    await route.abort("connectionreset")
  })
  await panel.getByText("Запланировать копию").click()
  await expect(panel).toContainText("Копия в очереди")
  await panel.getByText("Перейти в мастер").click()
  await expect(page).toHaveURL(origin + "/setup/")
  assert.equal(posts, 1)
  console.log("Owner, observer, missing local key, lost 202, one POST, queue and wizard verified")
}).catch(error => {
  console.error(error.name, error.stack.split("\n").filter(line => line.includes("panel.cjs:")))
  process.exitCode = 1
})
