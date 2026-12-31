// Only allow loopback requests to the fresh test center, with one no-op save.
const { readFileSync } = require("node:fs");
const { createRequire } = require("node:module");
const { resolve } = require("node:path");
const assert = require("node:assert/strict");
const { chromium, expect } = createRequire(resolve(__dirname, "../../../../frontend/package.json"))("@playwright/test");
const input = JSON.parse(readFileSync(0, "utf8"));
let step = "start";

async function main() {
  assert.match(input.origin, /^http:\/\/127\.0\.0\.1:[0-9]+$/);
  const browser = await chromium.launch({ channel: "chromium" });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    page.setDefaultTimeout(20000);
    await page.context().addCookies([{
      name: "scc_window", value: input.window, url: input.origin, httpOnly: true, sameSite: "Strict",
    }]);
    let changes = 0, rejected = 0;
    const target = "/api/direct-files/" + input.folder + "/storage";
    await page.route("**/*", route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin === input.origin) {
        if (request.method() === "GET" || (request.method() === "POST" && url.pathname === "/api/auth/login"))
          return route.continue();
        if (request.method() === "PUT" && url.pathname === target && !changes) {
          const s = input.storage;
          try {
            assert.deepEqual(request.postDataJSON(), {
              mode: "device_only", expected_revision: s.revision, confirm: true,
              source_agent_id: s.source_agent_id, members: s.members,
            });
            changes++;
            return route.continue();
          } catch { /* Refuse any change of the active binding. */ }
        }
      }
      rejected++;
      return route.abort();
    });
    step = "login";
    await page.goto(input.origin + "/#/folders/" + input.folder);
    await page.locator("input[name=username]").fill(input.owner.login);
    await page.locator("input[name=password]").fill(input.owner.password);
    await page.locator("input[name=password]").press("Enter");
    step = "storage";
    const panel = page.locator(".storage-panel");
    await panel.getByRole("button", { name: "Настроить хранение" }).click();
    step = "participants";
    await expect(panel.getByRole("checkbox", { checked: true })).toHaveCount(2);
    await expect(panel.locator("input[type=url]")).toHaveCount(0);
    await expect(panel).not.toContainText(/VPS|HTTPS|браузер/i);
    step = "source";
    await expect(panel.getByText(/Источник для сверки · /)).toBeVisible({ timeout: 35000 });
    const save = panel.getByRole("button", { name: "Сохранить настройки хранения" });
    await expect(save).toBeDisabled();
    await panel.getByRole("checkbox", { name: /Подтверждаю место/ }).check();
    step = "saving";
    await save.click();
    await expect(save).toHaveCount(0);
    assert.equal(changes, 1);
    assert.equal(rejected, 0);
  } finally {
    await browser.close();
  }
}

main().catch(() => {
  console.error("B17 desktop storage failed at " + step);
  process.exitCode = 1;
});
