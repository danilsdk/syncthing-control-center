// Real packaged desktop-mode panels. Dialog choices are fixed inside the two test homes.
const { readFileSync } = require("node:fs");
const { resolve } = require("node:path");
const { createRequire } = require("node:module");
const { chromium, expect } = createRequire(resolve(__dirname, "../../../frontend/package.json"))("@playwright/test");
const test = JSON.parse(readFileSync(0, "utf8"));
let step = "initial windows";

async function check() {
  const browser = await chromium.launch({ channel: "chromium" });
  const errors = [];
  async function open({origin, cookies}, width) {
    const page = await browser.newPage({viewport: {width, height: 840}});
    page.setDefaultTimeout(45000);
    await page.context().addCookies(Object.entries(cookies).map(([name,value]) => ({
      name, value, url:origin, httpOnly:true, sameSite:"Strict"
    })));
    page.on("pageerror", () => errors.push("page"));
    await page.route("**/*", route => {
      if (new URL(route.request().url()).origin === origin) return route.continue();
      errors.push("external");
      return route.abort();
    });
    page.on("response", async response => {
      if (response.url().includes("/_desktop/peer/")) {
        const data = await response.text().catch(() => "");
        if (/"(ticket|certificate|credential|path|port)"/.test(data)) errors.push("private");
      }
    });
    await page.goto(origin + "/setup/");
    return page;
  }
  const click = (p,name) => p.getByRole("button", {name,exact:typeof name === "string"}).click();
  const panel = p => p.locator("#peer-content");
  const expectText = (p, text) => expect(panel(p)).toContainText(text, {timeout: 40000});
  async function fits(p) {
    expect(await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  }
  try {
    const c = await open(test.center, 1250);
    const d = await open(test.device, 390);
    step = "preview";
    await click(c, /^Разовая передача ·/);
    await click(c, "Отправить файл на устройство");
    await expectText(c, "Пример.txt");
    await expect(d.locator("#peer-transfer")).toBeHidden();
    await click(c, "Запросить разовую передачу");
    await expectText(d, "Пример.txt");
    await fits(d);
    step = "refuse";
    await click(d, "Отказать");
    await expectText(c, "отклонили");
    await click(panel(c), "Готово");
    await expect(c.locator("#peer-transfer")).toBeHidden();

    step = "send";
    let writes = 0;
    await d.route("**/_desktop/peer/allow", async route => {
      writes++;
      const response = await route.fetch();
      if (response.status() !== 200) errors.push("write");
      await route.abort();
    });
    await click(c, /^Разовая передача ·/);
    await click(c, "Отправить файл на устройство");
    await click(c, "Запросить разовую передачу");
    await click(d, "Разрешить одну запись");
    await expectText(d, "Ответ не получен");
    await expectText(c, "записан и прочитан");
    await d.unroute("**/_desktop/peer/allow");
    expect(writes).toBe(1);
    await click(panel(c), "Готово");
    await expect(c.locator("#peer-transfer")).toBeHidden();
    step = "fresh inventory";
    await c.setViewportSize({width:390,height:840});
    await click(c, /^Разовая передача ·/);
    const options = panel(c).locator("option");
    await expect.poll(async () => {
      if (await options.count()) return true;
      await click(c, "Обновить список");
      return false;
    }, {timeout:75000, intervals:[1000,2000,3000]}).toBe(true);
    await expect(options.first()).toContainText("Пример.txt");
    await fits(c);
    step = "retrieve";
    await click(c, "Получить копию в другую папку");
    await click(c, "Запросить разовую передачу");
    await click(d, "Передать эту версию");
    await expectText(c, "сохранил файл и проверил содержимое");
    expect(errors).toEqual([]);
    console.log("Chromium panels: refusal, lost reply after write, fresh inventory, save and narrow layout OK");
  } finally {
    await browser.close();
  }
}

check().catch(error => {
  console.error("Desktop HTTPS check failed", step, error.name);
  process.exitCode = 1;
});
