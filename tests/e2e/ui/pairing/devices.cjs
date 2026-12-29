const { readFileSync } = require("node:fs");
const { randomBytes } = require("node:crypto");
const { createRequire } = require("node:module");
const { resolve } = require("node:path");
const assert = require("node:assert/strict");
const frontend = createRequire(resolve(__dirname, "../../../../frontend/package.json"));
const { chromium, expect } = frontend("@playwright/test");

let step = "start";
async function main() {
  const browser = await chromium.launch({ channel: "chromium" });
  const errors = [];
  const click = (page, name) => page.getByRole("button", { name }).click();
  async function open(path) {
    const url = readFileSync(path, "ascii");
    const origin = new URL(url).origin;
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    page.setDefaultTimeout(45000);
    page.on("pageerror", () => errors.push("page"));
    await page.route("**/*", route => {
      const req = route.request();
      const target = new URL(req.url());
      if (target.origin !== origin || (target.pathname.startsWith("/api/") &&
          req.headers()["x-scc-setup"])) {
        errors.push("unexpected request");
        return route.abort();
      }
      return route.continue();
    });
    await page.goto(url);
    return page;
  }
  try {
    const [center, device] = await Promise.all(process.argv.slice(2).map(open));
    step = "owner";
    await click(center, /Этот компьютер/);
    await click(center, /Подготовить Syncthing/);
    await center.locator("#password").fill(randomBytes(23).toString("base64url"));
    await click(center, "Создать и открыть панель");
    await center.getByRole("link", { name: "Устройства", exact: true }).click();
    step = "invitation";
    await click(center, "Добавить компьютер");
    const code = center.locator(".local-code");
    await expect(code).toBeVisible({ timeout: 10000 });
    assert(await center.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    step = "device";
    await click(device, /Подключиться к центру/);
    await click(device, /Подключить ·/);
    await click(device, /Подготовить Syncthing/);
    const proof = device.locator("#lan-code");
    await expect(proof).toBeVisible({ timeout: 30000 });
    step = "approval";
    await expect(code).toHaveText(await proof.innerText(), { timeout: 20000 });
    await click(center, "Код совпадает, разрешить");
    await click(device, "Код совпадает, подключить");
    step = "registry";
    await expect(device.locator("#lan-heading")).toHaveText("Связь установлена", { timeout: 30000 });
    const row = center.locator(".device-row").filter({ hasText: "Pairing test" });
    await expect(row).toHaveCount(1, { timeout: 30000 });
    await expect(row.locator(".local-service")).toContainText("Статус получен", { timeout: 10000 });
    await expect(row.locator(".local-service")).toContainText("Отключена");
    await expect(center.locator(".device-row")).toHaveCount(2);
    await expect(code).toHaveCount(0, { timeout: 8000 });
    for (const width of [390, 1366]) {
      await center.setViewportSize({ width, height: 844 });
      assert(await center.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    }
    step = "revocation";
    await click(center, "Отозвать доступ службы");
    await click(center, "Подтвердить отзыв");
    await expect(center.getByText(/Доступ службы отозван/)).toBeVisible({ timeout: 10000 });
    assert.deepEqual(errors, []);
    console.log("Devices: invitation and approval in two actions, one remote card, one folder, revocation OK");
  } finally {
    await browser.close();
  }
}
main().catch(error => {
  // Avoid session URLs, pairing codes and credentials in test logs.
  console.error("Devices check failed", step, error.name, error.stack.split("\n").find(
    line => line.includes("at main (") && line.includes("devices.cjs")
  ));
  process.exitCode = 1;
});
