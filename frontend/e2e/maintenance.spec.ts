import { expect, test, type Page } from "@playwright/test";

const secret = "local-key-fixture";
const status = {
  build: "a".repeat(64), version: "0.1.0.dev0", postgres: "17.11",
  bundled_syncthing: "v2.1.7", database_ready: true, worker_alive: true,
  alerts_alive: true, queued: false, copies: { manual: null },
};

async function center(page: Page, mode: "owner" | "operator" | "missing" | "remote" = "owner") {
  const state = {
    reads: 0, posts: 0, code: 200, lost: false, registryDown: false,
    data: { ...status } as Record<string, unknown>,
  };
  if (mode !== "missing") await page.addInitScript(key => sessionStorage.setItem("scc-setup", key), secret);
  await page.route("**/api/**", route => {
    const req = route.request();
    expect(req.headers()["x-scc-setup"]).toBeUndefined();
    expect(req.url()).not.toContain(secret);
    const path = new URL(req.url()).pathname;
    if (path === "/api/auth/me") return route.fulfill({
      headers: mode === "remote" ? {} : { "X-SCC-Local-Center": "1" },
      json: {
        user: { login: "tester", id: "1", ...(mode === "operator" ? { role: "operator" } : {}) },
        csrf_token: "csrf", expires_at: new Date(Date.now() + 600000).toISOString(),
      },
    });
    if (path === "/api/nodes" && state.registryDown) return route.abort();
    const items = path === "/api/nodes" ? [{
      id: "node1", display_name: "Мой компьютер", enabled: true, api_status: "ok",
      is_stale: true, last_checked_at: "2026-01-03T11:12:13Z",
    }] : [];
    return route.fulfill({ json: { items, total: items.length, offset: 0, limit: 100 } });
  });
  await page.route("**/setup/maintenance**", route => {
    const req = route.request();
    expect(req.headers()["x-scc-setup"]).toBe(secret);
    expect(req.url()).not.toContain(secret);
    if (req.method() === "POST") {
      expect(req.url()).toMatch(/\/maintenance\/backup$/);
      expect(req.headers()["x-csrf-token"]).toBe("csrf");
      expect(req.headers().origin).toBe(new URL(req.url()).origin);
      state.posts++;
      state.data.queued = true;
      if (state.lost) return route.abort("connectionreset");
      return route.fulfill({ status: 202 });
    }
    state.reads++;
    if (!state.code) return route.abort();
    return route.fulfill({ status: state.code, json: state.data });
  });
  await page.goto("/#/overview");
  await expect(page.getByRole("main")).toBeVisible();
  const panel = page.locator(".maintenance");
  if (mode !== "operator" && mode !== "remote") await panel.locator("summary").first().click();
  return { state, panel };
}

for (const width of [390, 1366]) {
  test("Копия, очередь и новая дата, " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    const { state, panel } = await center(page);
    state.lost = width === 390;
    await expect(panel).toContainText("Архив недоступен");
    await expect(panel).toContainText("Ещё не создавалась");
    await expect(panel).toContainText("Устаревшее наблюдение");
    await expect(panel).toContainText("v2.1.7");
    await panel.locator(".build-id summary").click();
    await expect(panel.locator("code")).toHaveText(status.build);
    await expect(panel.getByRole("link")).toHaveAttribute("href", "/setup/");
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await panel.getByText("Запланировать копию").evaluate(button => {
      button.click();
      button.click();
    });
    await expect(panel).toContainText("Копия в очереди");
    expect(state.reads).toBeGreaterThanOrEqual(2);
    await expect(panel.getByText("Запланировать копию")).toHaveCount(0);
    state.data = { ...status, copies: { manual: "2026-12-05T11:22:33.123456+00:00" } };
    await panel.getByText("Проверить снова").click();
    await expect(panel.locator(".backup")).toContainText("11:22:33 UTC");
    await expect(panel).not.toContainText("Копия в очереди");
    expect(state.posts).toBe(1);
  });
}

test("Ошибки не выдают прежнюю проверку за свежую, вход истёк", async ({ page }) => {
  const { state, panel } = await center(page);
  await expect(panel).toContainText("Службы центра");
  const check = () => panel.getByText("Проверить снова").click();
  for (const [code, message] of [
    [403, "Доступ закрыт"], [409, "ещё не готов"], [503, "Служба обслуживания"], [0, "Нет связи"],
  ] as const) {
    state.code = code;
    await check();
    await expect(panel.getByRole("alert")).toContainText(message);
    await expect(panel.locator(".backup")).toHaveCount(0);
    await expect(panel).not.toContainText("Работает");
  }
  state.code = 200;
  state.data.queued = "false";
  await check();
  await expect(panel.getByRole("alert")).toContainText("Не удалось");
  state.data = { ...status, bundled_syncthing: null };
  state.registryDown = true;
  await page.evaluate(() => window.dispatchEvent(new Event("online")));
  await expect(panel).toContainText("Не входит в комплект");
  await expect(panel).toContainText("Реестр недоступен");
  state.code = 401;
  await check();
  await expect(page.getByText("Сессия завершена. Войдите снова.")).toBeVisible();
  expect(state.posts).toBe(0);
});

for (const mode of ["missing", "operator", "remote"] as const) {
  test("Без запросов обслуживания для " + mode, async ({ page }) => {
    const { state, panel } = await center(page, mode);
    await expect(page.locator(".mast")).toBeVisible();
    if (mode === "missing") {
      await expect(panel).toContainText("Нет локальной сессии");
      await expect(panel.getByRole("link")).toHaveCount(0);
    } else await expect(panel).toHaveCount(0);
    expect(state.posts + state.reads).toBe(0);
  });
}
