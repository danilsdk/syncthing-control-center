import { expect, test } from "@playwright/test";
import { readFileSync } from "node:fs";

const origin = "http://127.0.0.1:4173";
const url = origin + "/setup/";
const key = "test-local-session";

for (const width of [390, 1366]) {
  test("Локальная настройка из обзора без секрета в ссылке при ширине " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 850 });
    await page.route("**/api/**", route => {
      const req = route.request();
      expect(req.headers()["x-scc-setup"]).toBeUndefined();
      expect(req.url()).not.toContain(key);
      if (req.url().endsWith("/api/auth/me")) return route.fulfill({ json: {
        user: { login: "owner", id: "owner", ...(width === 390 ? {} : { role: "administrator" }) },
        csrf_token: "mock", expires_at: new Date(Date.now() + 600000).toISOString(),
      } });
      return route.fulfill({ json: { items: [], total: 0, offset: 0, limit: 100 } });
    });
    await page.goto("/#/overview");
    await expect(page.getByRole("heading", { name: "Обзор", exact: true })).toBeVisible();
    const settings = page.getByRole("link", { name: "Настройка центра" });
    await expect(settings).toHaveCount(0);
    await page.evaluate(k => sessionStorage.setItem("scc-setup", k), key);
    await page.reload();
    const hint = page.getByRole("region", { name: "Подключите ещё один компьютер" });
    await expect(hint).toBeVisible();
    await expect(hint.getByRole("link", { name: "Открыть мастер" })).toHaveAttribute("href", "/setup/");
    await expect(settings).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await hint.getByRole("button", { name: "Позже" }).press("Enter");
    await page.reload();
    await expect(settings).toBeVisible();
    await expect(hint).toHaveCount(0);
    await page.route(url, route => route.fulfill({ contentType: "text/html", body: "<h1>Мастер</h1>" }));
    await settings.press("Enter");
    await expect(page).toHaveURL(url);
    expect(await page.evaluate(() => sessionStorage.getItem("scc-setup"))).toBe(key);
  });
}

test("Установщик показывает причину, повторяет только по запросу и восстанавливает состояние", async ({ page }) => {
  const calls: string[] = [];
  const external: string[] = [];
  let phase = "failed";
  let unavailable = false;
  await page.route("**/*", route => {
    const req = route.request();
    const { pathname, origin: host } = new URL(req.url());
    if (host !== origin) {
      external.push(host);
      return route.abort();
    }
    const asset = pathname.slice("/setup/".length);
    if (["", "setup.css", "setup.js"].includes(asset)) {
      const file = new URL("../../deploy/installer/" + (asset || "setup.html"), import.meta.url);
      return route.fulfill({ body: readFileSync(file), contentType:
        !asset ? "text/html; charset=utf-8" : asset.endsWith("css") ? "text/css" : "text/javascript" });
    }
    if (asset.endsWith(".woff2")) return route.fulfill({
      body: readFileSync(new URL("../src/fonts/" + asset, import.meta.url)), contentType: "font/woff2",
    });
    expect(req.headers()["x-scc-setup"]).toBe(key);
    if (req.method() === "POST") {
      calls.push(asset);
      phase = "migrations";
      return route.fulfill({ status: 204 });
    }
    if (unavailable) return route.abort("connectionreset");
    return route.fulfill({ json: {
      role: "center", stage: phase, lan: false, startup: false,
      actions: phase === "failed" ? ["retry", "stop"] : phase === "ready" ? ["open", "stop"] : ["stop"],
      progress: phase === "migrations" ? 45 : 0, failure: phase === "failed" ? "database" : null,
    } });
  });
  await page.goto(url + "#" + key);
  await expect(page).toHaveURL(url);
  await expect(page.locator("#detail")).toContainText("Запускаем локальную базу");
  await expect(page.locator("#detail")).toContainText("место на диске");
  await page.keyboard.press("Tab");
  await expect(page.getByRole("button", { name: "Повторить" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("progressbar")).toHaveAttribute("value", "45");
  await expect(page.locator("#title")).toHaveText("Подготавливаем хранилище настроек");
  unavailable = true;
  await expect(page.getByText("Нет связи с SCC", { exact: true })).toBeVisible();
  await expect(page.getByRole("progressbar")).toBeHidden();
  phase = "ready";
  await page.getByRole("button", { name: "Проверить сейчас" }).press("Enter");
  unavailable = false;
  await expect(page.getByRole("link", { name: "Открыть панель" })).toBeVisible();
  await expect(page.locator("#startup-hint")).toContainText("фоновый запуск");
  expect(calls).toEqual(["retry"]);
  expect(external).toEqual([]);
});
