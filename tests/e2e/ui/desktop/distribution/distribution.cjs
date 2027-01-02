// Real owner and APIs. Only the OS dialog is replaced by a fixed test file.
const { readFileSync, writeFileSync, existsSync } = require("node:fs");
const { createRequire } = require("node:module");
const { resolve } = require("node:path");
const { chromium, expect } = createRequire(resolve(__dirname, "../../../../../frontend/package.json"))("@playwright/test");
const test = JSON.parse(readFileSync(0, "utf8"));
let step = "start";

async function main() {
  const browser = await chromium.launch({channel: "chromium"});
  try {
    const page = await browser.newPage({viewport: {width: 390, height: 844}});
    page.setDefaultTimeout(9500);
    await page.context().addCookies([{
      name: "scc_window", value: test.window, url: test.origin, httpOnly: true, sameSite: "Strict",
    }]);
    const unexpected = [];
    page.on("download", () => unexpected.push("download"));
    page.on("popup", () => unexpected.push("popup"));
    await page.route("**/*", route => {
      if (new URL(route.request().url()).origin === test.origin) return route.continue();
      unexpected.push("external");
      return route.abort();
    });
    const file = "отчёт SCC.txt";
    let attempts = 0;
    await page.exposeFunction("saveFixture", (command, text) => {
      expect(command).toEqual({v: 1, action: "save", purpose: "diagnostics", id: expect.stringMatching(/^[0-9a-f]{32}$/)});
      if (++attempts === 2) writeFileSync(file, text, {flag: "wx"});
      return { v: 1, action: "result", id: command.id, status: attempts === 1 ? "cancelled" : "saved" };
    });
    await page.addInitScript(() => {
      window.sccDistribution = {v: 1, platform: "windows-x64", signature: "unknown"};
      const events = new EventTarget();
      window.chrome.webview = Object.assign(events, {
        async postMessage(command) {
          const pre = document.querySelector("pre[data-scc-report='" + command.id + "']");
          const data = await window.saveFixture(command, pre.textContent);
          events.dispatchEvent(new MessageEvent("message", {data}));
        },
      });
    });
    step = "owner";
    await page.goto(test.origin + "/");
    await page.locator("input[name=username]").fill(test.owner.login);
    await page.locator("input[name=password]").fill(test.owner.password);
    await page.locator("input[name=password]").press("Enter");
    await page.getByRole("button", {name: "Настройки", exact: true}).click();
    await page.getByRole("button", {name: "Обслуживание и диагностика"}).click();
    step = "preview";
    const panel = page.locator("details.maintenance");
    await expect(panel).toContainText("О программе");
    await expect(panel).toContainText("Нет результата проверки");
    await panel.getByText("Посмотреть отчёт").click();
    const dialog = page.getByRole("dialog", {name: "Проверьте отчёт"});
    const preview = await dialog.locator("pre").innerText();
    for (const secret of [test.owner.login, test.window, test.origin, test.owner.password, "127.0.0.1"])
      expect(preview).not.toContain(secret);
    step = "cancel";
    await dialog.getByText("Сохранить TXT").click();
    await expect(dialog).toContainText("Сохранение отменено");
    expect(existsSync(file)).toBe(false);
    step = "save";
    await dialog.getByText("Сохранить TXT").click();
    await expect(dialog).toContainText("Отчёт сохранён");
    expect(readFileSync(file, "utf8")).toEqual(preview);
    expect(attempts).toBe(2);
    await dialog.getByText("Готово").click();
    step = "invitation";
    await panel.getByRole("link", {name: /Комплект для второго/}).click();
    const invitation = page.getByRole("region", {name: "Подключение компьютера"});
    await invitation.getByText("Добавить компьютер").click();
    await expect(invitation).toContainText("Ожидаем второй компьютер");
    expect(unexpected).toEqual([]);
    console.log("Real center, simulated dialog, cancellation, UTF-8 bytes and local invitation OK");
  } finally { await browser.close(); }
}

main().catch(error => {
  console.error("Distribution check failed", step, error.name);
  process.exitCode = 1;
});
