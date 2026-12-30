import { expect, test, type Page } from "@playwright/test";

const endpoint = "https://api.github.com/repos/danilsdk/syncthing-control-center/releases/latest";
const prefix = "https://github.com/danilsdk/syncthing-control-center/releases/download/v1.2.3/";
const windows = "SCC-Windows-x64.zip";
const mac = "SCC-macOS-arm64.dmg";
const asset = (name: string) => ({
  name, state: "uploaded", size: 34567, browser_download_url: prefix + name,
});
const code = "AAAA-BBBB-CCCC-DDDD";

async function setup(page: Page) {
  const state = {
    requests: 0, writes: [] as string[], status: 200, active: false, assets: [asset(windows), asset(mac)],
    tag: "v1.2.3", prerelease: false,
  };
  await page.addInitScript(() => sessionStorage.setItem("scc-setup", "private-setup"));
  await page.route("**/*", route => {
    const req = route.request();
    const url = new URL(req.url());
    const headers = req.headers();
    if (url.origin !== "http://127.0.0.1:4173") {
      expect(req.url()).toBe(endpoint);
      expect(req.method()).toBe("GET");
      for (const field of ["referer", "x-scc-setup", "x-csrf-token", "authorization", "cookie"])
        expect(headers[field]).toBeUndefined();
      state.requests++;
      if (!state.status) return route.abort();
      return route.fulfill({
        status: state.status, headers: { "Access-Control-Allow-Origin": "*" },
        json: { tag_name: state.tag, assets: state.assets, draft: false, prerelease: state.prerelease },
      });
    }
    if (req.method() !== "GET") state.writes.push(url.pathname);
    if (url.pathname.startsWith("/setup/lan/")) {
      expect(headers["x-scc-setup"]).toBe("private-setup");
      if (url.pathname.endsWith("/invite")) {
        expect(headers["x-csrf-token"]).toBe("private-csrf");
        state.active = true;
        return route.fulfill({ status: 204 });
      }
      return route.fulfill({ json: {
        codes: state.active ? [code] : [], expires: state.active ? 180 : 0,
        proof: null, approved: false, unavailable: false,
      } });
    }
    if (url.pathname === "/api/auth/me") return route.fulfill({
      headers: { "X-SCC-Local-Center": "1" },
      json: {
        user: { login: "owner", id: "owner" }, csrf_token: "private-csrf",
        expires_at: new Date(Date.now() + 600000).toISOString(),
      },
    });
    if (url.pathname.startsWith("/api/"))
      return route.fulfill({ json: { items: [], total: 0, offset: 0, limit: 100 } });
    return route.continue();
  });
  await page.goto("/#/devices");
  const section = page.getByRole("region", { name: "Подключение компьютера" });
  const win = section.getByRole("button", { name: "Windows x64" });
  const apple = section.getByRole("button", { name: "macOS Apple Silicon" });
  await expect(win).toBeVisible();
  await expect(apple).toBeVisible();
  await expect(section).not.toContainText("Intel");
  return { state, section, win, apple, link: section.getByRole("link") };
}

for (const width of [390, 1366]) {
  test("Выбор до приглашения, смена системы и один код, " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    const { state, section, win, apple, link } = await setup(page);
    expect(state.requests).toBe(0);
    for (const [option, file] of [[win, windows], [apple, mac], [win, windows]] as const) {
      await option.click();
      await expect(link).toHaveAttribute("href", prefix + file);
      await expect(link).toHaveAttribute("referrerpolicy", "no-referrer");
      await expect(section).toContainText("GitHub Releases · danilsdk/syncthing-control-center");
      await expect(section).toContainText("SCC v1.2.3");
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    }
    expect(state.writes).toEqual([]);
    await section.getByText("Добавить компьютер").evaluate(button => { button.click(); button.click(); });
    await expect(section).toContainText(code);
    await expect(link).toHaveCount(0);
    await expect(apple).toHaveCount(0);
    expect(state.requests).toBe(3);
    expect(state.writes).toEqual(["/setup/lan/invite"]);
  });
}

test("Установленный SCC не требует обращения за пакетом", async ({ page }) => {
  const { state, section } = await setup(page);
  state.status = 0;
  await section.getByText("Добавить компьютер").click();
  await expect(section).toContainText(code);
  expect(state.requests).toBe(0);
  expect(state.writes).toEqual(["/setup/lan/invite"]);
});

test("Нет публикации, чужая платформа, подмена адреса и ошибка источника", async ({ page }) => {
  const { state, section, win, apple, link } = await setup(page);
  state.status = 404;
  await win.click();
  await expect(section).toContainText("Для Windows x64 комплект пока не опубликован");
  state.status = 200;
  state.assets = [asset(windows), asset("SCC-macOS-x64.dmg")];
  await apple.click();
  await expect(section).toContainText("Для macOS Apple Silicon комплект пока не опубликован");
  await expect(link).toHaveCount(0);
  for (const bad of [prefix + windows + "?code=" + code, "https://untrusted.invalid/" + windows]) {
    state.assets = [asset(windows)];
    await win.click();
    await expect(link).toHaveAttribute("href", prefix + windows);
    state.assets[0].browser_download_url = bad;
    await win.click();
    await expect(section).toContainText("Не удалось проверить источник");
    await expect(link).toHaveCount(0);
  }
  state.prerelease = true;
  await win.click();
  await expect(section).toContainText("пока не опубликован");
  state.status = 0;
  await apple.click();
  await expect(section).toContainText("Не удалось проверить источник");
  await expect(link).toHaveCount(0);
  expect(state.writes).toEqual([]);
  await section.getByText("Добавить компьютер").click();
  await expect(section).toContainText(code);
  expect(state.writes).toEqual(["/setup/lan/invite"]);
});
