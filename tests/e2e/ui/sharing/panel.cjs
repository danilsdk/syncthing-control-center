// Both browser contexts talk exclusively to the two isolated local origins.
const { readFileSync, writeFileSync, existsSync } = require("node:fs");
const { password } = JSON.parse(readFileSync(0, "utf8"));
const { createRequire } = require("node:module");
const { resolve, dirname } = require("node:path");
const assert = require("node:assert/strict");
const frontend = createRequire(
  resolve(__dirname, "../../../../frontend/package.json"),
);
const { chromium, expect } = frontend("@playwright/test");

let step = "start";
async function main() {
  const browser = await chromium.launch({ channel: "chromium" });
  const errors = [];
  const click = (p, name) =>
    p.getByRole("button", { name, exact: typeof name === "string" }).click();
  async function open(path) {
    const url = readFileSync(path, "ascii");
    const { origin } = new URL(url);
    const page = await browser.newPage({
      viewport: { width: 390, height: 844 },
    });
    page.setDefaultTimeout(45000);
    page.on("pageerror", () => errors.push("page"));
    await page.route("**/*", (route) => {
      const req = route.request(),
        target = new URL(req.url());
      if (
        target.origin !== origin ||
        (!target.pathname.startsWith("/setup/") && req.headers()["x-scc-setup"])
      ) {
        errors.push("request");
        return route.abort();
      }
      return route.continue();
    });
    await page.goto(url);
    return page;
  }
  try {
    const [center, device] = await Promise.all(process.argv.slice(2).map(open));
    step = "owner";
    await click(center, /Этот компьютер/);
    await click(center, /Подготовить Syncthing/);
    await center
      .locator("#password")
      .fill(password);
    await click(center, "Создать и открыть панель");
    await center.getByRole("link", { name: "Устройства", exact: true }).click();
    step = "pair";
    await click(center, "Добавить компьютер");
    const code = center.locator(".local-code");
    await expect(code).toBeVisible({ timeout: 15000 });
    await click(device, /Подключиться к центру/);
    await click(device, /Подключить ·/);
    await click(device, /Подготовить Syncthing/);
    const proof = device.locator("#lan-code");
    await expect(proof).toBeVisible({ timeout: 30000 });
    await expect(code).toHaveText(await proof.innerText(), { timeout: 20000 });
    await click(center, "Код совпадает, разрешить");
    await click(device, "Код совпадает, подключить");
    await expect(device.locator("#lan-heading")).toHaveText(
      "Связь установлена",
      { timeout: 30000 },
    );
    const dialog = center.getByRole("dialog");
    step = "start";
    await click(center, "Поделиться папкой");
    await click(dialog, "Выбрать папку");
    step = "decline";
    await click(device, "Отклонить запрос");
    await expect(dialog).toContainText("отклонил запрос", { timeout: 15000 });
    await click(dialog, "Готово");
    step = "new request";
    await dialog.getByLabel(/Проверять версии файлов/).check();
    await click(dialog, "Выбрать папку");
    await click(device, "Выбрать папку");
    await expect(
      dialog.getByRole("button", { name: "Подтвердить обмен" }),
    ).toHaveCount(0);
    await click(device, "Разрешить обмен");
    step = "plan";
    await expect(dialog).toContainText("разрешил только обмен", {timeout: 20000});
    await expect(dialog).toContainText("Возможны конфликты", {
      timeout: 14000,
    });
    for (const width of [390, 1366]) {
      await center.setViewportSize({ width, height: 844 });
      assert(
        await dialog.evaluate(
          (el) =>
            el.scrollWidth <= el.clientWidth &&
            document.documentElement.scrollWidth <= innerWidth,
        ),
      );
    }
    await click(dialog, "Подтвердить обмен");
    step = "lost response";
    await expect(dialog).toContainText("Нет ответа", { timeout: 30000 });
    await expect(dialog).toContainText("Подтверждено");
    const remote = dirname(process.argv[3]);
    assert(existsSync(resolve(remote, "disconnected")));
    writeFileSync(resolve(remote, "restored"), "ready", { flag: "wx" });
    await expect(device.locator("#lan-heading")).toHaveText(
      "Связь установлена",
      { timeout: 20000 },
    );
    step = "resume";
    await click(dialog, "Проверить и продолжить");
    await expect(dialog).toContainText("Настройки подтверждены", {
      timeout: 24000,
    });
    step = "automatic link check";
    const receipt = center.locator(".share-result");
    await expect(receipt).toContainText("подтверждена", { timeout: 60000 });
    assert(/^#\/folders\/[a-f0-9-]{36}$/.test(new URL(center.url()).hash));
    const first = center.url();
    step = "existing";
    await click(center, "Поделиться папкой");
    await dialog.getByLabel(/Проверять версии файлов/).check();
    await click(dialog, "Запросить разрешение");
    await click(device, "Выбрать папку");
    await device.getByLabel(/Проверять версии файлов/).check();
    await click(device, "Разрешить обмен");
    await expect(dialog).toContainText("Обе стороны разрешили контроль", {timeout: 20000});
    await expect(dialog.getByText("Изменения не нужны")).toHaveCount(2, {
      timeout: 16000,
    });
    await click(dialog, "Подтвердить обмен");
    await expect(receipt).toContainText("подтверждена", { timeout: 30000 });
    assert.equal(first, center.url());
    step = "control";
    await expect(device.getByText(/Отключить контроль/)).toBeVisible({ timeout: 30000 });
    await expect(device.getByText(/Ожидаем привязку копии/)).toHaveCount(0, {timeout: 55000});
    await click(center, "Поделиться папкой");
    await expect(dialog.getByRole("button", {name: "Запросить разрешение"})).toBeEnabled({timeout:15000});
    await expect(dialog.getByText(/уже настроен/)).toBeVisible();
    step = "second folder";
    await dialog.getByLabel("Папка в центре").selectOption("");
    await expect(dialog.getByLabel(/Проверять версии файлов/)).not.toBeChecked();
    await click(dialog, "Выбрать папку");
    await click(device, "Создать пустую папку");
    await click(device, "Разрешить обмен");
    await click(dialog, "Подтвердить обмен");
    await expect.poll(() => center.url(), {timeout: 60000}).not.toEqual(first);
    await expect(receipt).toContainText("подтверждена", { timeout: 30000 });
    console.log("Second share with same LAN participant and separate permission OK");
    assert.deepEqual(errors, []);
    console.log(
      "Packaged panels: registration, refusal, lost reply, resume, topology and same folder UUID OK",
    );
  } finally {
    await browser.close();
  }
}
main().catch((error) => {
  console.error(
    "Panel check failed",
    step,
    error.name,
    error.stack
      .split("\n")
      .find((line) => line.includes("at main (") && line.includes("panel.cjs")),
  );
  process.exitCode = 1;
});
