// Both browser contexts talk exclusively to the two isolated local origins.
const { readFileSync } = require("node:fs");
const { password } = JSON.parse(readFileSync(0, "utf8"));
const { createRequire } = require("node:module");
const { resolve } = require("node:path");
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
      viewport: { width: 390, height: 844 }, timezoneId: "UTC",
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
    await click(device, "Выбрать папку");
    await click(device, "Разрешить обмен");
    await click(dialog, "Подтвердить обмен");
    const receipt = center.locator(".share-result");
    await expect(receipt).toContainText("подтверждена", { timeout: 60000 });
    const first = center.url();
    step = "remote copy";
    const api = async path => {
      const response = await center.request.get(new URL("/api/" + path, first).href);
      assert(response.ok());
      return (await response.json()).items;
    };
    const [remote] = await api("agents");
    const [folder] = await api("nodes/" + remote.node_id + "/folders");
    assert.equal(folder.agent_access.can_pause, false);
    await center.goto(new URL("/#/folders/" + folder.id, first).href);
    step = "request";
    await click(center, "Запросить управление паузой");
    await expect(device.locator("#pause-consent")).toContainText("share-demo", {timeout: 30000});
    step = "deny";
    await click(device, "Только наблюдение");
    await expect(center.getByText(/отклонило запрос/)).toBeVisible({timeout:30000});
    assert.equal((await api("agents"))[0].folders[0].allow_pause, false);
    await expect(center.getByRole("button",{name:"Поставить на паузу"})).toHaveCount(0);
    step = "allow";
    await click(center, "Запросить управление паузой");
    await click(device, "Разрешить управление паузой");
    await expect(center.getByText(/Пауза затрагивает всю папку/)).toBeVisible({timeout:35000});
    await expect(device.getByText("Отозвать право на паузу")).toBeVisible({timeout:15000});
    console.log("LAN pairing, exchange, refusal and local pause consent OK");
    step = "independent second folder";
    await center.goto(first);
    await click(center, "Поделиться папкой");
    await dialog.getByLabel("Папка в центре").selectOption("");
    await expect(dialog.getByLabel(/Проверять версии файлов/)).not.toBeChecked();
    await click(dialog, "Выбрать папку");
    await click(device, "Создать пустую папку");
    await click(device, "Разрешить обмен");
    await click(dialog, "Подтвердить обмен");
    await expect.poll(() => center.url(), {timeout: 60000}).not.toEqual(first);
    await expect(receipt).toContainText("подтверждена", { timeout: 30000 });
    assert.deepEqual(errors, []);
    console.log("Second share with same LAN participant OK");
  } finally { await browser.close(); }
}
main().catch(error => {
  console.error("Panel check failed", step, error.name, error.stack.split("\n").find(x=>x.includes("at main (") && x.includes("lan.cjs")));
  process.exitCode = 1;
});
