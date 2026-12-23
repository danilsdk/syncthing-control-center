const { createRequire } = require("node:module");
const { readFileSync } = require("node:fs");
const path = require("node:path");

const { chromium, devices, expect } = createRequire(path.resolve("frontend/package.json"))("@playwright/test");
const input = JSON.parse(readFileSync(0, "utf8"));
const types = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".woff2": "font/woff2" };

async function login(page, route) {
  await page.goto(input.panel + "/#" + route);
  if (input.storageState) return;
  await page.getByLabel("Логин", { exact: true }).fill("admin");
  await page.getByLabel("Пароль", { exact: true }).fill(input.password);
  await page.getByRole("button", { name: "Войти", exact: true }).click();
}

async function agents(page) {
  await login(page, "/devices");
  await page.getByRole("button", { name: "Локальные службы" }).click();
  return page.getByRole("article", { name: input.name });
}

async function verifyBytes(page) {
  await expect(page.getByText("SHA-256 совпал · актуально", { exact: true })).toHaveCount(3);
  await expect(page.getByText("Наблюдение Syncthing для этой версии отсутствует.", { exact: true }).first()).toBeVisible();
}

const actions = {
  async invite(page) {
    await agents(page);
    await page.getByRole("button", { name: "Создать приглашение" }).click();
    await page.getByLabel("Имя компьютера").fill(input.name);
    await page.getByLabel("Syncthing Device ID", { exact: true }).fill(input.deviceId);
    await page.getByLabel("Folder ID, по одному на строку").fill(input.folderSyncthingId);
    await page.getByLabel("Разрешить передачу и сверку файлов в этих папках").check();
    await page.getByRole("button", { name: "Выпустить приглашение" }).click();
    await expect(page.getByLabel("Одноразовый секрет")).toBeVisible();
    return {
      agent_id: await page.getByLabel("ID регистрации").inputValue(),
      invitation: await page.getByLabel("Одноразовый секрет").inputValue(),
    };
  },
  async confirm(page) {
    const row = await agents(page);
    await expect(row.getByText("Ожидает подтверждения")).toBeVisible();
    await row.getByLabel("Отпечаток с компьютера").fill(input.fingerprint);
    await row.getByRole("button", { name: "Подтвердить подключение" }).click();
    await expect(row.getByText("Нет связи со службой")).toBeVisible();
    return {};
  },
  async server(page) {
    await login(page, `/files/${input.folderId}`);
    await expect(page.getByText("Копия на VPS", { exact: true })).toBeVisible();
    return {};
  },
  async switchMode(page) {
    await login(page, `/folders/${input.folderId}`);
    await page.getByRole("button", { name: "Настроить хранение" }).click();
    await page.getByLabel("Режим хранения").selectOption(input.mode);
    if (input.mode === "device_only") {
      for (const member of input.members) {
        await page.getByRole("checkbox", { name: `${member.name} · ${member.deviceId}`, exact: true }).check();
        await page.getByLabel(`Адрес службы для браузера · ${member.name}`, { exact: true }).fill(member.endpoint);
      }
      await page.getByRole("button", { name: "Проверить доступ из браузера" }).click();
      await expect(page.getByRole("option", { name: input.name, exact: true })).toBeAttached();
      await page.getByLabel("Источник загрузки").selectOption(input.source);
    }
    await page.getByLabel("Подтверждаю место хранения и показанный состав обмена").check();
    await page.getByRole("button", { name: "Сохранить настройки хранения" }).click();
    await expect(page.getByRole("link", {
      name: input.mode === "device_only" ? "Файлы на устройствах" : "Каталог копии на VPS",
    })).toBeVisible();
    return {};
  },
  async upload(page) {
    await login(page, `/files/${input.folderId}`);
    await expect(page.getByRole("heading", { name: "Только на устройствах" })).toBeVisible();
    await page.getByRole("button", { name: "Проверить связь с источником" }).click();
    await expect(page.getByRole("button", { name: "Выбрать файл для прямой загрузки" })).toBeEnabled();
    await page.getByLabel("Файл для прямой загрузки").setInputFiles({
      name: "browser.txt", mimeType: "text/plain", buffer: Buffer.from(input.data),
    });
    await expect(page.getByText("Источник подтвердил запись файла browser.txt.")).toBeVisible();
    return { version_id: new URLSearchParams(new URL(page.url()).hash.split("?")[1]).get("version") };
  },
  async download(page) {
    await login(page, `/files/${input.folderId}?version=${input.version}`);
    await verifyBytes(page);
    await page.getByLabel("Скачать с устройства").selectOption(input.recipient);
    const pending = page.waitForEvent("download");
    await page.getByRole("button", { name: "Скачать напрямую" }).click();
    const download = await pending;
    const data = await download.path();
    if (readFileSync(data, "utf8") !== input.data) throw new Error("Downloaded bytes differ");
    return {};
  },
  async revoke(page) {
    const row = await agents(page);
    await row.getByRole("button", { name: "Отозвать", exact: true }).click();
    await row.getByRole("button", { name: "Подтвердить отзыв" }).click();
    await expect(row.getByText("Подключение отозвано")).toBeVisible();
    return {};
  },
  async historical(page) {
    await login(page, `/files/${input.folderId}?version=${input.version}&archive=1`);
    const scope = page.locator(".delivery-observations li").filter({ hasText: input.name });
    if (input.ended) {
      await expect(page.getByText("Содержимое архивной версии недоступно.")).toBeVisible();
      await expect(page.getByText("SHA-256 совпал ранее · историческая сверка").first()).toBeVisible();
    } else {
      await expect(scope.getByText("SHA-256 совпал ранее · историческая сверка")).toBeVisible();
      await expect(scope.getByText("SHA-256 совпал · актуально", { exact: true })).toHaveCount(0);
    }
    return {};
  },
};

(async () => {
  if (!/^http:\/\/127\.0\.0\.1:[0-9]+$/.test(input.panel)) throw new Error("Test requires a disposable loopback API");
  const browser = await chromium.launch({
    channel: "chromium",
    args: [`--ignore-certificate-errors-spki-list=${input.testCertificate}`],
  });
  try {
    const context = await browser.newContext({
      ...(input.mobile ? devices["Pixel 7"] : {}),
      storageState: input.storageState,
    });
    await context.grantPermissions(["local-network-access"], { origin: input.panel });
    const page = await context.newPage();
    await page.route(input.panel + "/**", async (route) => {
      const file = new URL(route.request().url()).pathname;
      if (file !== "/" && !/^\/assets\/[A-Za-z0-9_-]+\.(js|css|woff2)$/.test(file))
        return route.continue();
      const entry = file === "/" ? "index.html" : file.slice(1);
      return route.fulfill({ path: path.resolve("frontend/dist", entry), contentType: types[path.extname(entry)] });
    });
    const result = await actions[input.action](page);
    console.log(JSON.stringify({ result, storage: await context.storageState() }));
  } finally {
    await browser.close();
  }
})().catch((error) => {
  console.error(error.message);
  process.exitCode = 1;
});
