const { createRequire } = require("node:module");
const { readFileSync } = require("node:fs");
const { resolve, basename } = require("node:path");
const { chromium, expect } = createRequire(resolve("frontend/package.json"))("@playwright/test");
const input = JSON.parse(readFileSync(0, "utf8"));

(async () => {
  const { origin, folder, expiry } = input;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Loopback stand required");
  const browser = await chromium.launch();
  try {
    const context = await browser.newContext({ timezoneId: "UTC" });
    const page = await context.newPage();
    page.setDefaultTimeout(10000);
    const auth = await context.request.post(origin + "/api/auth/login", {
      data: { login: "admin", password: input.password }, headers: { Origin: origin },
    });
    if (!auth.ok()) throw Error("Could not sign in to the test center");
    // Only the production assets come from disk. All requests to /api use the real center.
    await page.route(origin + "/", route => route.fulfill({ path: resolve("frontend/dist/index.html") }));
    await page.route(origin + "/assets/*", route => route.fulfill({
      path: resolve("frontend/dist/assets", basename(new URL(route.request().url()).pathname)),
    }));
    await page.goto(origin + "/#/folders/" + folder);
    await expect(page.getByText(/Пауза затрагивает всю папку/)).toBeVisible();
    await expect(page.getByRole("heading", { name: "Ближайшие окна обмена" })).toBeVisible();
    await page.getByText("Ручное управление этой копией").click();
    await page.getByLabel("Цель для этой копии").selectOption("resume");
    await page.getByLabel("Окончание исключения по местному времени").fill(expiry.slice(0, 16));
    const sent = page.waitForResponse(response => response.url() === origin + "/api/executions/manual");
    await page.getByRole("button", { name: "Отправить запрос", exact: true }).click();
    const response = await sent;
    expect(response.status()).toBe(202);
    await expect(page.getByText(/Возврат к расписанию/)).toBeVisible();
    await expect(page.getByRole("status", { name: "Результат команды" })).toContainText("Ожидает подтверждения");
    process.stdout.write(JSON.stringify({
      request: response.request().postDataJSON(), id: (await response.json()).id,
    }));
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
