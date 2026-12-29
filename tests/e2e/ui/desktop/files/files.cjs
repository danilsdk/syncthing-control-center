const { readFileSync } = require("node:fs");
const { createRequire } = require("node:module");
const { resolve } = require("node:path");
const { chromium, expect } = createRequire(resolve(__dirname, "../../../../../frontend/package.json"))("@playwright/test");
const test = JSON.parse(readFileSync(0, "utf8"));
let step = "start";

async function main() {
  const browser = await chromium.launch({channel: "chromium"});
  try {
    const page = await browser.newPage({viewport: {width: test.stage === "matched" ? 390 : 1366, height: 844}});
    page.setDefaultTimeout(12500);
    await page.context().addCookies([{
      name: "scc_window", value: test.window, url: test.origin, httpOnly: true, sameSite: "Strict",
    }]);
    const unexpected = [];
    await page.route("**/*", route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin === test.origin &&
          (request.method() === "GET" || url.pathname === "/api/auth/login" ||
            url.pathname === "/_desktop/import/status")) return route.continue();
      unexpected.push("unexpected request");
      return route.abort();
    });
    step = "owner";
    await page.goto(test.origin + "/#/files/" + test.folder + "?version=" + test.version);
    await page.locator("input[name=username]").fill(test.owner.login);
    await page.locator("input[name=password]").fill(test.owner.password);
    await page.locator("input[name=password]").press("Enter");
    step = "scope";
    await expect(page.locator(".desktop-files.file-scope")).toContainText("Участники и права", {timeout: 12000});
    await expect(page.locator("input[type=file], a[download]")).toHaveCount(0);
    const checks = page.getByRole("region", {name: "Сверка этой версии"});
    step = test.stage;
    if (step === "archive") {
      await expect(page.locator(".file-copy")).toContainText("Содержимое архивной версии недоступно");
      await expect(checks).toHaveCount(0);
    } else if (step === "offline") {
      await expect(checks).toContainText("Ждём устройство", {timeout: 18000});
      await expect(checks).toContainText("Последнее совпадение");
      await expect(checks).not.toContainText("Сверено копий · 2");
    } else {
      await expect(checks).toContainText("Сверено копий · 2", {timeout: 25000});
      await expect(checks.getByText("Содержимое совпало")).toHaveCount(2);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    expect(unexpected).toEqual([]);
    console.log("Desktop panel OK", step);
  } finally { await browser.close(); }
}

main().catch(error => {
  console.error("Desktop file check failed", step, error.name, error.stack.split("\n").find(
    line => line.includes("at main (") && line.includes("files.cjs")
  ));
  process.exitCode = 1;
});
