// Session files are private. Never print their URLs, form values or invitation codes.
const { readFileSync } = require("node:fs");
const { randomBytes } = require("node:crypto");
const { createRequire } = require("node:module");
const { resolve } = require("node:path");
const assert = require("node:assert/strict");
const frontend = createRequire(resolve(__dirname, "../../../../frontend/package.json"));
const { chromium, expect } = frontend("@playwright/test");

let step = "start";
async function main() {
  const [, , scenario, ...files] = process.argv;
  const browser = await chromium.launch({ channel: "chromium" });
  const errors = [];
  const button = (page, name) => page.getByRole("button", { name });
  const link = (page, name) => page.getByRole("link", { name });
  const visible = locator => expect(locator).toBeVisible({ timeout: 60000 });
  const actions = new Map();
  async function press(page, name) {
    const control = button(page, name);
    await visible(control);
    await expect(control).toBeEnabled({ timeout: 15000 });
    await control.press("Enter");
    actions.set(page, actions.get(page) + 1);
  }
  async function open(path) {
    const url = readFileSync(path, "ascii");
    const origin = new URL(url).origin;
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    actions.set(page, 0);
    page.setDefaultTimeout(45000);
    page.on("pageerror", () => errors.push("page"));
    await page.route("**/*", route => {
      if (new URL(route.request().url()).origin === origin) return route.continue();
      errors.push("external");
      return route.abort();
    });
    await page.goto(url);
    await expect(page).toHaveURL(origin + "/setup/");
    return page;
  }
  try {
    const start = Date.now();
    const [center, device] = await Promise.all(files.map(open));
    if (scenario === "resume") {
      step = "port conflict";
      await visible(link(center, "Открыть панель"));
      await center.reload();
      await visible(link(center, "Открыть панель"));
      await expect(center.locator("#owner, #sources, #choices").filter({ visible: true })).toHaveCount(0);
      console.log("New port, saved role and owner, zero repeat setup actions OK");
    } else if (scenario === "retry") {
      step = "retry";
      await expect(center.locator("#detail")).toContainText("Запускаем локальную базу");
      await press(center, "Повторить");
      await visible(center.locator("#owner"));
      console.log("Incomplete test profile, one retry to owner setup OK");
    } else {
      step = "center";
      await press(center, /Этот компьютер/);
      await press(center, /Продолжить без Syncthing/);
      step = "owner";
      await visible(center.locator("#password"));
      await center.locator("#password").fill(randomBytes(23).toString("base64url"));
      actions.set(center, actions.get(center) + 1);
      await press(center, "Создать и открыть панель");
      step = "overview";
      await visible(center.getByRole("heading", { name: "Обзор", exact: true }));
      await visible(link(center, "Открыть мастер"));
      console.log("Center to overview", actions.get(center), "actions,", Date.now() - start, "ms");
      assert(await center.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      step = "invitation";
      await link(center, "Открыть мастер").press("Enter");
      actions.set(center, actions.get(center) + 1);
      await press(center, "Пригласить компьютер");
      await visible(center.locator("#lan-code"));
      const begin = Date.now();
      step = "device";
      await press(device, /Подключиться к центру/);
      await press(device, /Подключить ·/);
      await press(device, /Подготовить Syncthing/);
      await visible(device.locator("#lan-code"));
      const proof = await device.locator("#lan-code").innerText();
      assert(proof);
      step = "confirm";
      await expect(center.locator("#lan-code")).toHaveText(proof, { timeout: 20000 });
      await press(center, "Код совпадает, разрешить");
      await press(device, "Код совпадает, подключить");
      await expect(device.locator("#lan-heading")).toHaveText("Связь установлена", { timeout: 30000 });
      await expect(device.locator("#owner")).toBeHidden();
      await expect(center.locator("#observers")).toContainText("На связи", { timeout: 30000 });
      console.log("Invite and confirm", actions.get(center) - 4, "center actions,",
        actions.get(device), "device actions,", Date.now() - begin, "ms from device role to online");
    }
    assert.deepEqual(errors, []);
  } catch (error) {
    for (const page of actions.keys()) {
      const current = await page.locator("#title, #connection-title").filter({ visible: true }).allTextContents();
      if (current.length) console.error("Stage:", current[0]);
    }
    throw error;
  } finally {
    await browser.close();
  }
}
main().catch(error => {
  console.error("Wizard check failed", step, error.name, error.stack.split("\n").find(
    line => line.includes("at main (") && line.includes("wizard.cjs")
  ));
  process.exitCode = 1;
});
