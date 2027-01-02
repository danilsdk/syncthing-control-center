const assert = require("node:assert/strict");
const { randomBytes } = require("node:crypto");
const { readFileSync } = require("node:fs");
const { createRequire } = require("node:module");
const { resolve } = require("node:path");

const frontend = createRequire(resolve(__dirname, "../../../../frontend/package.json"));
const { chromium, expect } = frontend("@playwright/test");

let step = "browser";

async function check() {
  const [, , entry, ...files] = process.argv;
  const fromDevices = entry === "devices";
  const browser = await chromium.launch({ channel: "chromium" });
  const errors = [];
  let actions = 0;
  async function open(path) {
    const url = new URL(readFileSync(path, "ascii"));
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    page.setDefaultTimeout(45000);
    page.on("pageerror", () => errors.push("page"));
    await page.route("**/*", route => {
      if (new URL(route.request().url()).origin === url.origin) return route.continue();
      errors.push("external");
      return route.abort();
    });
    await page.goto(url.href);
    await expect(page).toHaveURL(url.origin + "/setup/");
    return page;
  }
  async function click(page, name) {
    await page.getByRole("button", { name }).click();
    actions++;
  }

  try {
    const [center, device] = await Promise.all(files.map(open));

    step = "center";
    const started = Date.now();
    await click(center, /Этот компьютер/);
    await click(center, fromDevices ? /Подготовить Syncthing/ : /Продолжить без Syncthing/);
    await center.locator("#password").fill(randomBytes(23).toString("base64url"));
    actions++;
    await click(center, "Создать и открыть панель");
    await expect(center.getByRole("heading", { name: "Обзор", exact: true })).toBeVisible();
    console.log("Center to overview", actions, "actions,", Date.now() - started, "ms");

    step = "invitation";
    const section = fromDevices ? "Устройства" : "Открыть мастер";
    await center.getByRole("link", { name: section, exact: true }).click();
    await click(center, fromDevices ? "Добавить компьютер" : "Пригласить компьютер");
    const code = center.locator(fromDevices ? ".local-code" : "#lan-code");
    await expect(code).toHaveText(/^[A-Z2-7]{4}-/, { timeout: 15000 });
    const invitation = (await code.innerText()).match(/[A-Z2-7]{4}(?:-[A-Z2-7]{4}){3}/);
    assert(invitation);

    step = "device";
    actions = 0;
    const connecting = Date.now();
    await click(device, /Подключиться к центру/);
    // Exercise the real LAN TLS connection by manual code. Broadcast auto-
    // discovery is unreliable with a VPN or when both profiles use one Mac.
    await device.locator("#locator").fill(invitation[0]);
    actions++;
    await click(device, "Использовать код");
    await click(device, /Подготовить Syncthing/);

    step = "approval";
    const proof = device.locator("#lan-code");
    await expect(proof).toBeVisible({ timeout: 30000 });
    await expect(code).toHaveText(await proof.innerText(), { timeout: 30000 });
    await click(center, "Код совпадает, разрешить");
    await click(device, "Код совпадает, подключить");
    await expect(device.locator("#lan-heading")).toHaveText("Связь установлена", { timeout: 30000 });
    console.log("Device to online by manual code", actions - 1, "actions,",
      Date.now() - connecting, "ms");

    if (fromDevices) {
      step = "revocation";
      const row = center.locator(".device-row").filter({ hasText: "Pairing test" });
      await expect(row).toHaveCount(1, { timeout: 30000 });
      await click(center, "Отозвать доступ службы");
      await click(center, "Подтвердить отзыв");
      await expect(center.getByText(/Доступ службы отозван/)).toBeVisible();
    } else {
      await expect(center.locator("#observers")).toContainText("На связи", { timeout: 30000 });
    }
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

check().catch(error => {
  // Avoid logging session URLs, pairing codes and credentials.
  console.error("Finder browser check failed", step, error.name, error.stack.split("\n").find(
    line => line.includes("at check (") && line.includes("finder.cjs")
  ));
  process.exitCode = 1;
});
