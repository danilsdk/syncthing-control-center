// Serve a real portable kit on loopback. Only this in-memory test page supplies
// a private source to the same component used in the installed Devices screen.
const assert = require("node:assert/strict")
const { createHash } = require("node:crypto")
const { createServer } = require("node:http")
const { createReadStream, statSync, constants } = require("node:fs")
const { copyFile } = require("node:fs/promises")
const { resolve, basename } = require("node:path")
const { createRequire } = require("node:module")
const { pathToFileURL } = require("node:url")
const root = resolve(__dirname, "../../../../frontend")
const frontend = createRequire(resolve(root, "package.json"))
const { chromium, expect } = frontend("@playwright/test")

async function digest(file) {
  const hash = createHash("sha256")
  for await (const chunk of createReadStream(file)) hash.update(chunk)
  return hash.digest("hex")
}

async function render(source) {
  const { build } = await import(pathToFileURL(frontend.resolve("vite")).href)
  const entry = resolve(root, "src/stand.js").replaceAll("\\", "/")
  const result = await build({
    root, configFile: false, logLevel: "error", publicDir: false,
    build: { write: false, rollupOptions: { input: entry } },
    plugins: [{
      name: "stand",
      resolveId: id => id === entry ? id : null,
      load: id => id !== entry ? null : `
        import { createElement } from "react"
        import { createRoot } from "react-dom/client"
        import { InstallerChoice } from "./devices/InstallerChoice"
        import "./devices/local.css"
        import "./materials.css"
        import "./objects.css"
        import "./devices.css"
        import "./styles.css"
        createRoot(document.querySelector("section")).render(createElement(InstallerChoice, {
          provider: { desktop: false }, onFailure: () => { throw Error("Unexpected desktop action") },
          source: ${JSON.stringify(source)}, invite: () => { throw Error("Unexpected invitation") }
        }))
      `,
    }],
  })
  return result.output
}

async function main() {
  const [file, version, destination] = process.argv.slice(2)
  const name = basename(file)
  assert.equal(name, "SCC-Windows-x64.zip")
  assert.match(version, /^\d+\.\d+\.\d+(?:\.dev\d+)?$/)
  const size = statSync(file).size
  const sha = await digest(file)
  const tag = "v" + version
  const path = "/download/" + tag + "/" + name
  let assets, origin, html, failure = false, transfers = 0
  const server = createServer((req, res) => {
    if (req.method !== "GET" || "http://" + req.headers.host !== origin)
      return res.writeHead(403).end()
    if (req.url === "/") return res.writeHead(200, { "Content-Type": "text/html;charset=utf-8" }).end(html)
    if (req.url === "/latest") {
      if (failure) return res.writeHead(503).end()
      return res.writeHead(200, { "Content-Type": "application/json" }).end(JSON.stringify({
        tag_name: tag, draft: false, prerelease: false,
        assets: [{ name, state: "uploaded", size, browser_download_url: origin + path }],
      }))
    }
    if (req.url === path) {
      transfers++
      for (const header of ["cookie", "authorization", "referer", "x-scc-setup", "x-csrf-token"])
        assert.equal(req.headers[header], undefined)
      res.writeHead(200, {
        "Content-Type": "application/zip", "Content-Length": size,
        "Content-Disposition": "attachment; filename=" + name,
      })
      return createReadStream(file).pipe(res)
    }
    const asset = assets.find(item => "/" + item.fileName === req.url)
    if (!asset) return res.writeHead(404).end()
    if (asset.type === "chunk")
      return res.writeHead(200, { "Content-Type": "text/javascript" }).end(asset.code)
    res.writeHead(200, { "Content-Type": "text/css" }).end(asset.source)
  })
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve))
  let browser
  try {
    origin = "http://127.0.0.1:" + server.address().port
    assets = await render({
      latest: origin + "/latest", downloads: origin + "/download/", label: "Закрытый тестовый стенд",
    })
    html = '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">' +
      assets.filter(item => item.fileName.endsWith(".css"))
        .map(item => '<link rel="stylesheet" href="/' + item.fileName + '">').join("") +
      '<main class="scc objects"><div class="device-layout"><section class="device-wizard local-invite"></section></div></main>' +
      '<script type="module" src="/' + assets.find(item => item.isEntry).fileName + '"></script>'
    browser = await chromium.launch({ channel: "chromium" })
    const page = await browser.newPage()
    const errors = []
    page.on("pageerror", error => errors.push(error.name))
    await page.route("**/*", route => {
      if (new URL(route.request().url()).origin === origin) return route.continue()
      errors.push("external request")
      return route.abort()
    })
    await page.goto(origin)
    const win = page.getByRole("button", { name: "Windows x64" })
    const link = page.getByRole("link")
    await page.getByRole("button", { name: "macOS Apple Silicon" }).click()
    await expect(page.getByText(/пока не опубликован/)).toBeVisible()
    await expect(link).toHaveCount(0)
    failure = true
    await win.click()
    await expect(page.getByText(/Не удалось проверить источник/)).toBeVisible()
    failure = false
    for (const width of [390, 1366]) {
      await page.setViewportSize({ width, height: 844 })
      const start = performance.now()
      await win.click()
      await expect(link).toHaveAttribute("href", origin + path)
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
      if (process.env.SCC_PREVIEW_DIR) {
        await page.screenshot({ path: process.env.SCC_PREVIEW_DIR + "/installer-" + width + ".png" })
      }
      const [download] = await Promise.all([page.waitForEvent("download"), link.click()])
      const local = await download.path()
      const elapsed = Math.round(performance.now() - start)
      assert.equal(download.suggestedFilename(), name)
      assert.equal(statSync(local).size, size)
      assert.equal(await digest(local), sha)
      if (width === 1366 && destination) await copyFile(local, destination, constants.COPYFILE_EXCL)
      console.log(width, "px, two clicks,", elapsed, "ms,", size, "bytes, SHA-256", sha)
    }
    assert.equal(transfers, 2)
    assert.deepEqual(errors, [])
  } finally {
    await browser?.close()
    server.close()
  }
}
main().catch(error => { console.error(error); process.exitCode = 1 })
