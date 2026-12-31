// Two isolated desktop sessions in Chromium. Only loopback SCC traffic is allowed.
const { readFileSync, writeFileSync, existsSync } = require("node:fs");
const { createRequire } = require("node:module");
const { resolve } = require("node:path");
const local = createRequire(resolve(__dirname, "../../../../../frontend/package.json"));
const { chromium, expect } = local("@playwright/test");
const test = JSON.parse(readFileSync(0, "utf8"));
let step = "start", checks = 0, attempts = 0;
async function check() {
  const browser = await chromium.launch({channel: "chromium"});
  async function open({origin, cookie}, width, path) {
    expect(origin).toMatch(/^http:\/\/127\.0\.0\.1:[0-9]+$/);
    const page = await browser.newPage({viewport: {width, height: 844}});
    page.setDefaultTimeout(35000);
    await page.context().addCookies([{
      name: "scc_window", value: cookie, url: origin, httpOnly: true, sameSite: "Strict",
    }]);
    await page.route("**/*", route => {
      const req = route.request(), url = new URL(req.url());
      if (url.origin !== origin) return route.abort();
      if (url.pathname === "/setup/share/apply" && req.method() === "POST") attempts++;
      if (req.method() === "GET" && /^\/api\/agents\/[0-9a-f-]{36}$/.test(url.pathname)) checks++;
      return route.continue();
    });
    await page.goto(origin + path);
    return page;
  }
  const click = (p, name) => p.getByRole("button", {name, exact: typeof name === "string"}).click();
  try {
    const center = await open(test.center, 390, "/");
    const device = await open(test.device, 1366, "/setup/");
    step = "login";
    await center.locator("input[name=username]").fill(test.owner.login);
    await center.locator("input[name=password]").fill(test.owner.password);
    await center.locator("input[name=password]").press("Enter");
    await center.getByRole("link", {name:"Устройства", exact:true}).click();
    step = "invite";
    await click(center, "Добавить компьютер");
    const code = center.locator(".local-code");
    await expect(code).toBeVisible({timeout:15000});
    await click(device, /Подключиться к центру/);
    await click(device, /Подключить ·/);
    await click(device, /Подготовить Syncthing/);
    const proof = device.locator("#lan-code");
    await expect(proof).toBeVisible({timeout:30000});
    await expect(code).toHaveText(await proof.innerText(), {timeout:20000});
    await click(center, "Код совпадает, разрешить");
    await click(device, "Код совпадает, подключить");
    await expect(device.locator("#device-access")).toContainText("Работает наблюдение", {timeout:30000});
    step = "review";
    await click(center, "Поделиться папкой");
    const dialog = center.getByRole("dialog");
    await dialog.getByLabel("Папка в центре").selectOption({index: 1});
    await click(dialog, "Запросить разрешение");
    await click(device, "Выбрать папку");
    await click(device, "Разрешить обмен");
    const apply = dialog.getByRole("button", {name:"Подтвердить обмен"});
    await expect(apply).toBeVisible({timeout:25000});
    step = "revoke";
    writeFileSync("reviewing", "ready", {flag: "wx"});
    await expect.poll(() => existsSync("revoked"), {timeout: 30000}).toBeTruthy();
    await apply.click();
    step = "cancelled";
    await expect(dialog).toContainText("Доступ второго компьютера отозван", {timeout:30000});
    await expect(apply).toHaveCount(0);
    await expect(dialog.getByRole("button", {name:"Проверить и продолжить"})).toHaveCount(0);
    expect(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
    step = "device";
    await expect(device.getByText("Приглашение недействительно или доступ отозван")).toBeVisible({timeout:30000});
    await expect(device.getByRole("button", {name: "Разрешить обмен"})).toBeHidden();
    expect(attempts).toBe(1);
    expect(checks).toBeGreaterThan(0);
    console.log("PASS revoked access on both screens in Chromium, no repeated confirmation");
  } finally {
    await browser.close();
  }
}
check().catch(error => {
  const line = error.stack?.split("\n").find(s => s.includes("at check (") && s.includes("revoked.cjs"));
  console.error("Browser step", step, line?.match(/:(\d+):\d+\)/)?.[1] || "?");
  process.exitCode = 1;
});
