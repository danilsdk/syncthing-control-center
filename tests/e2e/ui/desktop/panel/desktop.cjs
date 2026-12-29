// Trusted test driver. All credentials arrive through stdin on a temporary profile.
const { readFileSync } = require("node:fs");
const { createRequire } = require("node:module");
const { resolve } = require("node:path");
const api = createRequire(resolve(__dirname, "../../../../../frontend/package.json"));
const { chromium, expect } = api("@playwright/test");
const test = JSON.parse(readFileSync(0, "utf8"));
let step = "start";

async function main() {
  const browser = await chromium.launch({ channel: "chromium" });
  try {
    const context = await browser.newContext({ viewport: {width: 1310,height:840} });
    await context.addCookies([{name:"scc_window",value:test.window,url:test.origin,
      httpOnly:true,sameSite:"Strict"}]);
    const page = await context.newPage();
    await page.route("**/*",route => new URL(route.request().url()).origin === test.origin
      ? route.continue() : route.abort());
    async function login(user) {
      await page.locator("input[name=username]").fill(user.login);
      await page.locator("input[name=password]").fill(user.password);
      await page.locator("input[name=password]").press("Enter");
    }
    page.setDefaultTimeout(10500);
    step = "owner-login";
    await page.goto(test.origin + "/");
    await login(test.owner);
    const settings = page.getByRole("button",{name:"Настройки",exact:true});
    await expect(settings).toBeVisible();
    step = "preferences";
    await expect(page.locator("html")).toHaveAttribute("data-desktop-theme",test.theme);
    await expect(page.getByRole("region",{name:"Сводка приложения"})).toContainText("Службы работают");
    await settings.focus();
    await page.keyboard.press("Enter");
    const dialog = page.getByRole("dialog",{name:"Настройки SCC"});
    if (test.theme !== "dark") {
      const put = page.waitForResponse(r => r.url().endsWith("/_desktop/preferences") &&
        r.request().method()==="PUT");
      await dialog.getByLabel("Оформление").selectOption("dark");
      expect((await put).status()).toBe(200);
    }
    step = "maintenance";
    await dialog.getByRole("button",{name:"Обслуживание и диагностика"}).click();
    const maintenance = page.locator("details.maintenance");
    await expect(maintenance.locator("summary").first()).toBeFocused();
    await expect(maintenance).toContainText("Резервные копии");
    await maintenance.getByRole("link",{name:/Перейти в мастер/}).click();
    await page.locator("#open").click();
    await expect(maintenance.locator("summary").first()).toBeFocused();
    step = "observer";
    await settings.click();
    await dialog.getByRole("button",{name:"Выйти из аккаунта"}).click();
    await login(test.reader);
    await expect(page.getByText("Доступные папки",{exact:true}).first()).toBeVisible();
    await expect(settings).toHaveCount(0);
    await expect(maintenance).toHaveCount(0);
    expect((await page.request.get(test.origin + "/setup/maintenance",{
      headers:{"X-SCC-Setup":"desktop-v1"}})).status()).toBe(403);
    console.log("Chromium: root login, theme, maintenance, keyboard return, logout, observer denial OK");
  } finally { await browser.close(); }
}

main().catch(error => {
  console.error("Desktop panel failed",step,error.name);
  process.exitCode = 1;
});
