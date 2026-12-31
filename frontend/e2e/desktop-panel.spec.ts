import { expect, test, type Page } from "@playwright/test";

async function desktop(page: Page) {
  const account = { observer: false, writes: 0, reads: 0, denied: false, local: true,
    check: false, stale: false, timestamp: "", expires: "" };
  const saved = new Map<string, Record<string, unknown>>();
  await page.route("**/*", route => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname;
    const user = account.observer ? "observer" : "owner";
    if (path === "/api/auth/me") return route.fulfill({
      headers: { "X-SCC-Local-Center": "1", "X-SCC-Desktop": account.local ? "1" : "0" },
      json: { user: { login: user, id: user, role: account.observer ? "operator" : "administrator" },
        expires_at: account.expires || new Date(Date.now() + 600000).toISOString(), csrf_token: "desktop-csrf" },
    });
    if (path === "/_desktop/preferences") {
      if (account.denied) return route.fulfill({ status: 503, json: {} });
      if (req.method() === "PUT") {
        expect(req.headers()["x-csrf-token"]).toBe("desktop-csrf");
        account.writes++;
        saved.set(user, req.postDataJSON());
      }
      return route.fulfill({ json: saved.get(user) ?? { theme: "dark" } });
    }
    if (path === "/setup/lan/status") return route.fulfill({ json: {
      expires: 0, proof: null, approved: false, unavailable: false, codes: [],
    } });
    if (path === "/setup/maintenance") {
      expect(req.headers()["x-scc-setup"]).toBe("desktop-v1");
      account.reads++;
      return route.fulfill({json: {
        build: "7".repeat(64), version: "0.1.0", postgres: "17.11", bundled_syncthing: "v2.1.7",
        database_ready: true, worker_alive: true, alerts_alive: true, copies: {}, queued: false,
      }});
    }
    if (path === "/setup/") return route.fulfill({ contentType:"text/html; charset=utf-8",
      body:'<a href="/#/overview">Вернуться в панель</a>' });
    if (!path.startsWith("/api/")) return route.continue();
    if (account.check && path === "/api/nodes/n1/folders") return route.fulfill({ json: {
      items: [{ id: "f1", node_id: "n1", label: "Проекты", syncthing_folder_id: "shared",
        present: true, is_stale: account.stale, runtime_state: "idle", actual_paused: false }],
      offset: 0, total: 1, limit: 100,
    } });
    if (account.check && path.endsWith("/storage")) return route.fulfill({ json: {
      mode: "server_copy", revision: 1, members: [],
    } });
    if (account.check && path === "/api/deliveries/f1") return route.fulfill({ json: {
      items: [{ ended_at: null, recipients: [{state:"delivered", content_check: {
        checked_at: account.timestamp, verified_at: account.timestamp, result:"match", current:true,
      }}] }], offset: 0, total: 1, limit: 100,
    } });
    const items = path === "/api/nodes" ? [{
      id: "n1", display_name: "Демо", enabled: true, is_stale: !account.check, api_status: "ok",
      last_checked_at: new Date().toISOString(), last_seen_at: null,
    }] : [];
    return route.fulfill({ json: { items, total: items.length, offset: 0, limit: 100 } });
  });
  return account;
}

test("Долгий сеанс переживает предел таймера и завершается в срок", async ({ page }) => {
  const start = Date.UTC(2026, 11, 30, 18);
  const limit = 2 ** 31 - 1;
  await page.clock.install({ time: new Date(start - 1000) });
  await page.clock.pauseAt(new Date(start));
  const account = await desktop(page);
  account.expires = new Date(start + limit + 10000).toISOString();
  await page.goto("/#/overview");
  const overview = page.getByRole("region", { name: "Сводка приложения" });
  await expect(overview).toBeVisible();
  await page.clock.fastForward(limit);
  await page.clock.fastForward(9999);
  await expect(overview).toBeVisible();
  await page.clock.fastForward(1);
  await expect(page.getByText("Срок сессии истёк. Войдите снова.")).toBeVisible();
  await expect(overview).toHaveCount(0);
});

test("Нечитаемый срок не сохраняет доступ к панели", async ({ page }) => {
  const account = await desktop(page);
  account.expires = "unknown";
  await page.goto("/#/overview");
  await expect(page.getByText("Срок сессии истёк. Войдите снова.")).toBeVisible();
  await expect(page.getByRole("region", { name: "Сводка приложения" })).toHaveCount(0);
});

for (const width of [390, 1366]) {
  test("Главный вход, настройки и возврат из обслуживания " + width, async ({page}) => {
    await page.setViewportSize({width,height:844});
    const account = await desktop(page);
    await page.goto("/#/overview");
    const summary = page.getByRole("region", {name: "Сводка приложения"});
    await expect(summary).toContainText("Службы работают");
    await expect(summary).toContainText("0 из 1 на связи");
    await expect(summary).toContainText("Нет выбранной папки");
    const settings = page.getByRole("button",{name:"Настройки",exact:true});
    await settings.focus();
    await page.keyboard.press("Enter");
    const modal = page.getByRole("dialog",{name:"Настройки SCC"});
    await expect(modal).toBeVisible();
    await modal.getByLabel("Оформление").selectOption("light");
    await expect.poll(() => account.writes).toBe(1);
    await expect(page.locator("html")).toHaveAttribute("data-desktop-theme","light");
    await page.keyboard.press("Escape");
    await expect(settings).toBeFocused();
    await settings.click();
    await modal.getByRole("button",{name:"Обслуживание и диагностика"}).click();
    const panel = page.locator("details.maintenance");
    await expect(panel.locator("summary").first()).toBeFocused();
    await panel.getByRole("link",{name:/Перейти в мастер/}).click();
    await page.getByText("Вернуться в панель").click();
    await expect(panel.locator("summary").first()).toBeFocused();
    await expect(page.locator("html")).toHaveAttribute("data-desktop-theme","light");
    await expect(page.locator("body")).not.toContainText("python -m");
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.getByRole("link", {name: "Устройства", exact: true}).click();
    await expect(page.getByRole("button", {name: "Добавить компьютер"})).toBeVisible();
    await expect(page.locator("body")).not.toContainText("SCC.cmd", {useInnerText: true});
    await expect(page.locator(".installer-platforms")).toBeHidden();
    const before = account.reads;
    account.observer = true;
    await page.goto("/#/devices");
    await page.reload();
    await expect(page.locator("html")).toHaveAttribute("data-desktop-theme","dark");
    await expect(settings).toHaveCount(0);
    await expect(panel).toHaveCount(0);
    expect(account.reads).toBe(before);
  });
}

test("Недоступный профиль не подставляет настройки другого пользователя", async ({page}) => {
  const account = await desktop(page);
  account.denied = true;
  await page.addInitScript(() => localStorage.setItem("scc-folder-appearance-v1", JSON.stringify({theme:"light"})));
  await page.goto("/#/overview");
  await expect(page.getByText(/Не удалось прочитать настройки/)).toBeVisible();
  await expect(page.getByRole("button",{name:"Настройки",exact:true})).toBeVisible();
  expect(account.writes).toBe(0);
});

test("Свежесть сверки и настройки при увеличении 200%", async ({page}) => {
  const account = await desktop(page);
  await page.setViewportSize({width: 1366, height: 900});
  await page.clock.install();
  await page.clock.pauseAt(new Date(Date.now() + 2000));
  account.check = true;
  account.timestamp = await page.evaluate(() => new Date(Date.now() - 38000).toISOString());
  await page.goto("/#/overview");
  const summary = page.getByRole("region", {name: "Сводка приложения"});
  await expect(summary).toContainText("Совпадение");
  await page.clock.fastForward(8000);
  await expect(summary).toContainText("Устарела");
  account.stale = true;
  account.timestamp = await page.evaluate(() => new Date().toISOString());
  await page.reload();
  await expect(summary).toContainText("Устарела");
  await page.evaluate(() => { document.documentElement.style.zoom = "2"; });
  await page.getByRole("button", {name:"Настройки", exact:true}).click();
  const dialog = page.getByRole("dialog", {name:"Настройки SCC"});
  await expect(dialog).toBeVisible();
  expect(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
  await page.keyboard.press("Escape");
  await expect(page.getByRole("button", {name:"Настройки", exact:true})).toBeFocused();
});
