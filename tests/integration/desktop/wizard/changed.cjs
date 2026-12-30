// The native-channel credentials stay in memory and enter the test via stdin.
const { readFileSync, writeFileSync, existsSync } = require("node:fs");
const { createRequire } = require("node:module");
const { resolve } = require("node:path");
const frontend = createRequire(resolve(__dirname, "../../../../frontend/package.json"));
const { chromium, expect } = frontend("@playwright/test");
const test = JSON.parse(readFileSync(0, "utf8"));
let step = "start";

async function check() {
  const browser = await chromium.launch({ channel: "chromium" });
  async function open({origin, cookie}, width, path) {
    const page = await browser.newPage({viewport: {width, height: 844}});
    page.setDefaultTimeout(35000);
    await page.context().addCookies([{
      name: "scc_window", value: cookie, url: origin, httpOnly: true, sameSite: "Strict",
    }]);
    await page.route("**/*", route => new URL(route.request().url()).origin === origin
      ? route.continue() : route.abort());
    await page.goto(origin + path);
    return page;
  }
  async function signal(name, reply) {
    writeFileSync(name, "ready", {flag: "wx"});
    await expect.poll(() => existsSync(reply), {timeout: 35000}).toBeTruthy();
  }
  const click = (p, name) => p.getByRole("button", {name, exact: typeof name === "string"}).click();
  try {
    const center = await open(test.center, 1366, "/");
    const device = await open(test.device, 390, "/setup/");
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
    for (const retry of [false, true]) {
      step = retry ? "new consent" : "initial consent";
      await dialog.getByLabel("Папка в центре").selectOption({index: 1});
      await click(dialog, "Запросить разрешение");
      await click(device, "Выбрать папку");
      if (retry) await expect(device.locator("#share-notes")).toContainText(test.peer);
      await click(device, "Разрешить обмен");
      const apply = dialog.getByRole("button", {name:"Подтвердить обмен"});
      await expect(apply).toBeVisible({timeout:25000});
      if (retry) {
        await expect(dialog).toContainText(test.peer);
        await apply.click();
      } else {
        step = "changed";
        await signal("reviewing", "changed");
        await apply.click();
        await expect(dialog).toContainText("Папка или состав обмена изменились", {timeout:20000});
        await expect(apply).toHaveCount(0);
        await expect(device.locator("#share-info")).toContainText(
          "Состав группы, путь к папке или разрешения изменились", {timeout:20000});
        await expect(device.getByRole("button", {name:"Разрешить обмен"})).toBeHidden();
        await signal("blocked", "retry");
        await click(dialog, "Готово");
      }
    }
    step = "receipt";
    await expect(center.locator(".share-result")).toContainText("подтверждена", {timeout:60000});
    await expect(device.locator("#device-folders")).toContainText("pair-fixture", {timeout:15000});
    console.log("Desktop invitation, changed group warning on both screens and retry OK");
  } finally { await browser.close(); }
}

check().catch(error => {
  const line = error.stack?.split("\n").find(s => s.includes("at check (") && s.includes("changed.cjs"));
  console.error("Desktop consent check failed", step, error.name, line);
  process.exitCode = 1;
});
