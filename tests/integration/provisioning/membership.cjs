const { readFileSync, writeFileSync, existsSync } = require("node:fs");
const { createRequire } = require("node:module");
const { resolve } = require("node:path");
const frontend = createRequire(resolve(__dirname, "../../../frontend/package.json"));
const { chromium, expect } = frontend("@playwright/test");
const [account, peer] = JSON.parse(readFileSync(0, "utf8"));
let step = "open";

async function check() {
  const browser = await chromium.launch({ channel: "chromium" });
  const click = (p, name) => p.getByRole("button", { name, exact: true }).click();
  async function open(path, width, owner) {
    const url = readFileSync(path, "ascii");
    const { origin } = new URL(url);
    const page = await browser.newPage({ viewport: { width, height: 844 } });
    page.setDefaultTimeout(25000);
    await page.route("**/*", route => new URL(route.request().url()).origin === origin
      ? route.continue() : route.abort());
    if (owner) {
      const login = await page.request.post(origin + "/api/auth/login", {
        data: account, headers: { Origin: origin },
      });
      expect(login.ok()).toBeTruthy();
    }
    await page.goto(url);
    await page.waitForURL(origin + "/setup/");
    if (owner) await page.goto(origin + "/#/devices");
    return page;
  }
  async function signal(name, reply) {
    writeFileSync(name, "ready", { flag: "wx" });
    await expect.poll(() => existsSync(reply), { timeout: 35000 }).toBeTruthy();
  }
  try {
    const center = await open(process.argv[2], 1366, true);
    const device = await open(process.argv[3], 390, false);
    step = "choose";
    await click(center, "Поделиться папкой");
    const dialog = center.getByRole("dialog");
    const confirm = "Подтвердить обмен";
    for (const retry of [false, true]) {
      step = retry ? "second consent" : "first consent";
      const folders = dialog.getByLabel("Папка в центре");
      await folders.selectOption({ index: 1 });
      await click(dialog, "Запросить разрешение");
      await click(device, "Выбрать папку");
      if (retry) await expect(device.locator("#share-notes")).toContainText(peer);
      await click(device, "Разрешить обмен");
      await expect(dialog.getByRole("button", { name: confirm })).toBeVisible({ timeout: 20000 });
      if (retry) {
        await expect(dialog).toContainText(peer);
        await click(dialog, confirm);
      } else {
        step = "invalidate";
        await signal("reviewing", "changed");
        await click(dialog, confirm);
        await expect(dialog).toContainText("Папка или состав обмена изменились", { timeout: 20000 });
        await expect(dialog.getByRole("button", { name: confirm })).toHaveCount(0);
        await expect(device.locator("#share-info")).toHaveText(/остановлен|изменились/, { timeout: 20000 });
        await expect(device.getByRole("button", { name: "Разрешить обмен" })).toBeHidden();
        await signal("blocked", "retry");
        await click(dialog, "Готово");
      }
    }
    step = "verify";
    await expect(center.locator(".share-result")).toContainText("подтверждена", { timeout: 60000 });
    console.log("Both panels required fresh consent and displayed the new member");
  } finally {
    await browser.close();
  }
}
check().catch(error => {
  console.error("Membership check failed", step, error.name, error.stack.split("\n").find(
    line => line.includes("at check (") && line.includes("membership.cjs")));
  process.exitCode = 1;
});
