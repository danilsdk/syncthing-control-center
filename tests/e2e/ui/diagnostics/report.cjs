const assert = require("node:assert/strict")
const { readFile } = require("node:fs/promises")
const { installed, expect, addObserver } = require("../maintenance/panel.cjs")

installed(async ({ open, input, key, origin }) => {
  let observer
  for (const width of [390, 1366]) {
    const { page, panel, session } = await open(input.account, width)
    const writes = []
    const downloads = []
    page.on("request", r => { if (r.method() !== "GET") writes.push(r.method()) })
    page.on("download", d => downloads.push(d.suggestedFilename()))
    const preview = panel.getByText("Посмотреть отчёт")
    const dialog = page.getByRole("dialog")
    const refresh = panel.getByText("Проверить снова")
    await expect(panel).toContainText("Доступных копий пока нет")
    if (!observer) observer = await addObserver(page, origin, session)
    const other = await open(observer, width, false)
    await expect(other.page.getByText("Доступные папки")).toBeVisible()
    await expect(other.page.getByText("Посмотреть отчёт")).toHaveCount(0)

    await preview.click()
    await expect(dialog).toContainText("База данных — работает")
    await dialog.getByText("Отмена").click()
    assert.deepEqual(downloads, [])

    const path = origin + "/setup/maintenance"
    const disconnect = route => route.abort("connectionreset")
    await page.route(path, disconnect)
    await refresh.click()
    await expect(panel).toContainText("Нет связи с мастером")
    await preview.click()
    await expect(dialog).toContainText("Службы, очередь и копии не проверены")
    await expect(dialog).not.toContainText("База данных — работает")
    await page.keyboard.press("Escape")
    await page.unroute(path, disconnect)
    await refresh.click()
    await expect(panel).toContainText("Доступных копий пока нет")

    const [node] = (await (await page.request.get(origin + "/api/nodes")).json()).items
    await preview.click()
    await expect(dialog).toContainText("Доступны — 1")
    const text = await dialog.locator("pre").textContent()
    assert(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth))
    if (process.env.SCC_PREVIEW_DIR) {
      await page.screenshot({ path: process.env.SCC_PREVIEW_DIR + "/report-" + width + ".png" })
    }
    const [file] = await Promise.all([
      page.waitForEvent("download"), dialog.getByText("Сохранить TXT").click(),
    ])
    const bytes = await readFile(await file.path())
    assert(bytes.equals(Buffer.from(text)))
    for (const value of [
      origin, "127.0.0.1", key, input.account.login, input.account.password, session.csrf_token,
      session.user.id, node.id, node.display_name, node.syncthing_device_id, "Pairing test", "pair-fixture",
      await panel.locator("code").textContent(), process.argv[2],
    ]) if (value) assert(!text.includes(value))
    assert.deepEqual(downloads, ["scc-diagnostics.txt"])
    assert.deepEqual(writes, [])
    console.log("Verified preview, cancellation, connection reset, recovery, observer and TXT", width, bytes.length)
    await other.page.context().close()
    await page.context().close()
  }
}).catch(error => {
  console.error(error.name, error.stack.split("\n").filter(line => /(?:report|panel)\.cjs:/.test(line)))
  process.exitCode = 1
})
