import { expect, test, type Page } from "@playwright/test";
import { readFile } from "node:fs/promises";

const secrets = ["hidden-device", "local-setup-canary", "scc-token", "user-example", "private-uuid",
  "demo.txt", "/hidden/folder", "192.0.2.1", "password-example", "a".repeat(64), "0.1.0.private"];

async function center(page: Page, operator = false) {
  const state = {
    offline: false, registryDown: false, denied: false, queued: false, broken: true,
    reads: 0, writes: 0, external: [] as string[],
  };
  await page.addInitScript(key => sessionStorage.setItem("scc-setup", key), secrets[1]);
  await page.route("**/*", route => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.origin !== "http://127.0.0.1:4173") {
      state.external.push(url.origin);
      return route.abort();
    }
    if (req.method() !== "GET") state.writes++;
    if (url.pathname === "/setup/") return route.fulfill({
      contentType: "text/html", body: '<a href="/#/overview">SCC</a>',
    });
    if (url.pathname === "/setup/maintenance") {
      state.reads++;
      if (state.offline) return route.abort("connectionreset");
      if (state.denied) return route.fulfill({ status: 403, json: { detail: secrets.join(" ") } });
      return route.fulfill({ json: {
        build: secrets[9], version: secrets[10], postgres: "17.11", bundled_syncthing: "v2.1.7",
        database_ready: !state.broken, worker_alive: !state.broken, alerts_alive: !state.broken,
        queued: state.queued, copies: state.broken ? { manual: null } : {},
        debug: secrets,
      } });
    }
    if (!url.pathname.startsWith("/api/")) return route.continue();
    if (url.pathname === "/api/auth/me") return route.fulfill({
      headers: { "X-SCC-Local-Center": "1" },
      json: {
        user: { login: secrets[3], id: secrets[4], role: operator ? "operator" : "administrator" },
        expires_at: new Date(Date.now() + 600000).toISOString(), csrf_token: secrets[2],
      },
    });
    if (url.pathname === "/api/nodes" && state.registryDown) return route.abort();
    const items = url.pathname === "/api/nodes" ? [{
      id: secrets[4], display_name: secrets[0], enabled: true, is_stale: false,
      api_status: state.broken ? "unreachable" : "ok", last_checked_at: "2026-01-03T11:12:13Z",
      last_seen_at: null, private: secrets,
    }] : [];
    return route.fulfill({ json: { items, total: items.length, offset: 0, limit: 100 } });
  });
  await page.goto("/#/overview");
  await expect(page.locator(".mast")).toBeVisible();
  return state;
}

for (const width of [390, 1366]) {
  test("Диагностика, отказ связи и безопасная выгрузка " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    const state = await center(page);
    const panel = page.locator(".maintenance");
    await panel.locator("summary").first().click();
    await expect(panel).toContainText("База не ответила");
    await expect(panel).toContainText("Исполнитель не отвечает");
    await expect(panel).toContainText("Служба уведомлений не отвечает");
    await expect(panel).toContainText("Нет связи с устройством");
    await expect(panel).toContainText("Файл копии недоступен");
    await expect(panel.getByText("Запланировать копию")).toHaveCount(0);

    const view = panel.getByText("Посмотреть отчёт");
    const dialog = page.getByRole("dialog");
    const downloads: string[] = [];
    page.on("download", file => downloads.push(file.suggestedFilename()));
    await view.click();
    await expect(dialog).toContainText("Нет связи — 1");
    await dialog.getByText("Отмена").click();
    await expect(dialog).toHaveCount(0);
    expect(downloads).toEqual([]);

    const refresh = panel.getByText("Проверить снова");
    state.offline = state.registryDown = true;
    await refresh.click();
    await expect(panel).toContainText("Нет связи с мастером");
    await expect(panel).toContainText("Реестр недоступен");
    await view.click();
    await expect(dialog).toContainText("Службы, очередь и копии не проверены");
    await expect(dialog).not.toContainText("работает");
    await page.keyboard.press("Escape");
    state.offline = state.registryDown = false;
    state.broken = false;
    await refresh.click();
    await expect(panel).toContainText("Доступных копий пока нет");
    await panel.getByText("Перейти в мастер").click();
    state.queued = true;
    await page.getByText("SCC", { exact: true }).click();
    await expect(panel).toContainText("Копия в очереди");
    await view.click();
    const text = await dialog.locator("pre").innerText();
    expect(text).toContain("Доступны — 1");
    expect(text).toContain("Очередь — ожидает запуска");
    expect(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
    const [download] = await Promise.all([
      page.waitForEvent("download"), dialog.getByText("Сохранить TXT").click(),
    ]);
    const saved = await readFile(await download.path(), "utf8");
    expect(saved).toBe(text);
    for (const secret of secrets) expect(saved).not.toContain(secret);
    expect(downloads).toEqual(["scc-diagnostics.txt"]);
    await page.keyboard.press("Escape");

    state.denied = true;
    await refresh.click();
    await expect(panel).toContainText("Доступ закрыт");
    await expect(panel.getByText("Перейти в мастер")).toHaveCount(0);
    await view.click();
    await expect(dialog).toContainText("Доступ закрыт");
    await expect(dialog).not.toContainText(secrets[2]);
    expect(state.writes).toBe(0);
    expect(state.external).toEqual([]);
  });
}

test("Наблюдателю не предлагается диагностика центра", async ({ page }) => {
  const state = await center(page, true);
  await expect(page.getByText("Доступные папки")).toBeVisible();
  await expect(page.getByText("Посмотреть отчёт")).toHaveCount(0);
  expect(state.reads + state.writes).toBe(0);
});
