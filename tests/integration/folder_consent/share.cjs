// Exercise both packaged local panels without exposing session URLs or credentials in logs.
const { readFileSync } = require("node:fs");
const { createRequire } = require("node:module");
const { resolve } = require("node:path");
const assert = require("node:assert/strict");
const frontend = createRequire(resolve(__dirname, "../../../frontend/package.json"));
const { chromium, expect } = frontend("@playwright/test");

let step = "start";
async function main() {
  const browser = await chromium.launch({ channel: "chromium" });
  const errors = [];
  const click = (page, name) => page.getByRole("button", { name, exact:true }).click();
  async function open(path) {
    const url = readFileSync(path, "ascii");
    const { origin } = new URL(url);
    const page = await browser.newPage({ viewport: { width:390, height:844 } });
    page.setDefaultTimeout(28000);
    page.on("pageerror", () => errors.push("page"));
    await page.route("**/*", route => {
      const req = route.request();
      const target = new URL(req.url());
      if (target.origin !== origin || (!target.pathname.startsWith("/setup/") && req.headers()["x-scc-setup"])) {
        errors.push("request");
        return route.abort();
      }
      return route.continue();
    });
    await page.goto(url);
    return page;
  }
  try {
    if (process.argv[2] === "--changed") {
      step = "dismissed change";
      const device = await open(process.argv[3]);
      await expect(device.locator("#share-info")).toContainText("Прежнее подтверждение больше не действует");
      await expect(device.locator("#share-notes")).toContainText("Дождитесь нового запроса");
      await expect(device.locator("[data-share=allow]")).toBeHidden();
      assert(await device.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      assert.deepEqual(errors, []);
      console.log("Changed plan and new consent guidance still visible at 390 px OK");
      return;
    }
    const account = JSON.parse(readFileSync(0, "utf8"));
    const [center, device] = await Promise.all(process.argv.slice(2).map(open));
    step = "login";
    await click(center,"Войти для обмена папками");
    await center.locator("#auth-login").fill(account.login);
    await center.locator("#auth-password").fill(account.password);
    await click(center,"Войти");
    step = "start";
    await click(center,"Поделиться папкой");
    step = "choose";
    await click(device,"Выбрать папку");
    await expect(device.locator("#share-notes")).toContainText("share-demo");
    await expect(center.locator("#share-apply")).toBeHidden();
    step = "approve";
    await click(device,"Разрешить обмен");
    await expect(center.locator("#share-apply")).toBeVisible({timeout:15000});
    for (const width of [390,1366]) {
      for (const page of [center,device]) {
        await page.setViewportSize({width,height:844});
        assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      }
    }
    step = "apply";
    await click(center,"Подтвердить обмен");
    for (const page of [center,device]) {
      await expect(page.locator("#share-info")).toContainText("Настройки подтверждены", {timeout:30000});
    }
    await click(center,"Готово");
    await expect(center.locator("[data-share=start]")).toBeVisible();
    assert.deepEqual(errors,[]);
    console.log("Both local panels, device consent and repeat reconciliation at 390 / 1366 px OK");
  } finally {
    await browser.close();
  }
}
main().catch(error => {
  console.error("Share check failed", step, error.name, error.stack.split("\n").find(
    line => line.includes("at main (") && line.includes("share.cjs")
  ));
  process.exitCode = 1;
});
