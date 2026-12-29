// Two independent browser contexts on loopback. No external domains or certificate exceptions.
const { readFileSync } = require("node:fs")
const { resolve } = require("node:path")
const { randomBytes } = require("node:crypto")
const { createRequire } = require("node:module")
const assert = require("node:assert/strict")
const frontend = createRequire(resolve(__dirname, "../../../frontend/package.json"))
const { chromium, expect } = frontend("@playwright/test")

async function main() {
  const browser = await chromium.launch({channel: "chromium"})
  const external = [], errors = []
  async function open(path) {
    const url = readFileSync(path, "ascii")
    const origin = new URL(url).origin
    const page = await browser.newPage({viewport: {width: 390, height: 844}})
    page.setDefaultTimeout(40000)
    page.on("pageerror", e => errors.push(e.name))
    await page.route("**/*", route => {
      if (new URL(route.request().url()).origin === origin) return route.continue()
      external.push(route.request().resourceType())
      return route.abort()
    })
    await page.goto(url)
    return page
  }
  try {
    const [center, device] = await Promise.all(process.argv.slice(2, 4).map(open))
    const button = (page, name) => page.getByRole("button", {name})
    await button(center, /Этот компьютер/).click()
    await button(center, /Продолжить без Syncthing/).click()
    await center.locator("#password").fill(randomBytes(23).toString("base64url"))
    await button(center, "Создать и пригласить компьютер").click()
    const codes = center.locator("#lan-code")
    await expect(codes).toBeVisible({timeout:20000})
    const first = await codes.innerText()
    await button(device, /Подключиться к центру/).click()
    await button(device, /Подключить ·/).click()
    await button(device, /Подготовить Syncthing/).click()
    await button(device, "Отказаться").click()
    await button(center, "Отозвать приглашение").click()
    await button(center, "Пригласить компьютер").click()
    await expect(codes).toContainText(/^[A-Z2-7]{4}-/, {timeout: 10000})
    const next = await codes.innerText()
    assert.notEqual(first, next)
    await device.locator("#locator").fill(next.toLowerCase())
    await button(device, "Использовать код").click()
    await button(device, /Подготовить Syncthing/).click()
    const proof = device.locator("#lan-code")
    await expect(proof).toBeVisible({timeout:30000})
    await expect(codes).toHaveText(await proof.innerText(), {timeout:15000})
    await button(center, "Код совпадает, разрешить").click()
    await button(device, "Код совпадает, подключить").click()
    await expect(device.locator("#lan-heading")).toHaveText("Связь установлена",{timeout:30000})
    await expect(center.locator("#observers")).toContainText("На связи",{timeout:30000})
    const agentList = await (await center.request.get(new URL("/api/agents", center.url()).href)).json()
    assert.equal(agentList.total, 1)
    const watched = agentList.items[0].observation.folders
    assert.equal(watched.length, 1)
    assert.equal(watched[0].folder_id, "pair-fixture")
    assert.equal(watched[0].can_pause, false)
    assert(!watched[0].can_transfer_files)
    // A LAN observation and a browser HTTPS origin have independent trust decisions.
    const source = new URL(process.argv[4])
    assert.equal(source.origin, "https://127.0.0.1:" + source.port)
    assert.equal(source.pathname, "/scc-file/v1")
    const probe = await browser.newPage()
    try {
      await assert.rejects(probe.goto(source.href, {timeout: 10000}), /net::ERR_CERT_/)
    } finally {
      await probe.close()
    }
    const before = agentList.items[0]
    await expect.poll(async () => {
      const current = await (await center.request.get(new URL("/api/agents", center.url()).href)).json()
      const [after] = current.items
      return current.total === 1 && after.agent_id === before.agent_id &&
        after.observation_fresh && after.last_observed_at !== before.last_observed_at &&
        after.observation.folders.length === 1 && !after.observation.folders[0].can_transfer_files
    }, {timeout: 35000}).toBeTruthy()
    console.log("Chromium rejected the untrusted file source; fresh observation on the same enrollment OK")
    for (const page of [center,device]) {
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
      assert.equal(new URL(page.url()).hash,"")
      assert.equal(new URL(page.url()).search,"")
    }
    assert.deepEqual(errors, [])
    assert.deepEqual(external, [])
    console.log("Chromium: refusal, cancellation, manual code, matching proof, observer online OK")
  } finally { await browser.close() }
}
main().catch(error => {
  console.error("Pairing check failed", error.name, error.stack.split("\n").find(
    line => line.includes("at main (") && line.includes("check_pairing.cjs")
  ))
  process.exitCode = 1
})
