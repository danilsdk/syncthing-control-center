const { createRequire } = require("node:module");
const { readFileSync } = require("node:fs");
const { resolve, basename } = require("node:path");
const { chromium, expect } = createRequire(resolve("frontend/package.json"))("@playwright/test");
const input = JSON.parse(readFileSync(0, "utf8"));

(async () => {
  const { action, origin, folder, certificate } = input;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Loopback stand required");
  const browser = await chromium.launch({
    args: certificate ? ["--ignore-certificate-errors-spki-list=" + certificate] : [],
  });
  try {
    const context = await browser.newContext({ timezoneId: "Europe/Berlin" });
    await context.grantPermissions(["local-network-access"], { origin });
    const page = await context.newPage();
    page.setDefaultTimeout(10000);
    const auth = await context.request.post(origin + "/api/auth/login", {
      data: { login: "admin", password: input.password }, headers: { Origin: origin },
    });
    if (!auth.ok()) throw Error("Could not sign in to the test center");
    await page.route(origin + "/", route => route.fulfill({ path: resolve("frontend/dist/index.html") }));
    await page.route(origin + "/assets/*", route => route.fulfill({
      path: resolve("frontend/dist/assets", basename(new URL(route.request().url()).pathname)),
    }));
    await page.goto(origin + "/#/files/" + folder);
    const rule = page.locator(".copy-rule");
    await rule.locator("summary").click();
    const peer = rule.getByRole("checkbox", { name: new RegExp(input.peer) });
    if (action === "configure" || action === "upload") {
      await peer.check();
      await rule.getByRole("button", { name: "Сохранить для новых файлов" }).click();
      await expect(rule.getByText(/Правило сохранено/)).toBeVisible();
      if (action === "upload") {
        await page.getByRole("button", { name: "Проверить связь с источником" }).click();
        await expect(page.getByRole("button", { name: "Выбрать файл для прямой загрузки" })).toBeEnabled();
        await page.getByLabel("Файл для прямой загрузки").setInputFiles({
          name: "sent.txt", mimeType: "text/plain", buffer: Buffer.from("from chromium"),
        });
        await expect(page.getByText(/Источник подтвердил запись файла/)).toBeVisible();
      }
    } else {
      await expect(peer).toBeChecked();
      await page.getByRole("button", { name: action === "web" ? /sent-/ : /on-disk.txt/ }).click();
      const result = page.locator(".file-copy .copy-readiness");
      await expect(result.getByText("Сверено копий · 2")).toBeVisible();
      await expect(result.getByText(/есть независимая копия/)).toBeVisible();
      await expect(result.getByText(action === "web" ? /Запись из панели/ : /Из папки/)).toBeVisible();
      const log = page.locator(".deadline-log");
      await expect(page.locator(".deadline-summary")).toContainText("Пока нет заданий");
      await expect(page.locator(".deadline-outcome")).toContainText("Срок ещё не наступил");
      await page.getByRole("button", { name: "Настроить контроль", exact: true }).click();
      await page.getByRole("button", { name: "Через сутки" }).click();
      await page.getByRole("button", { name: "Сохранить контроль", exact: true }).click();
      await expect(log.locator("summary")).toContainText("История условий · 2");
      await page.reload();
      await log.locator("summary").click();
      await expect(log.locator("li")).toHaveCount(2);
      await expect(log).toContainText("Правило папки");
      await expect(log).toContainText("Вручную");
      await expect(log).toContainText("admin (вы)");
      await expect(page.locator(".deadline-outcome")).toContainText("Условия №1");
    }
  } finally {
    await browser.close();
  }
})().catch((error) => { console.error(error); process.exitCode = 1; });
