// Real packaged API. Only the two lost responses and the first denial are injected.
const { createRequire } = require("node:module");
const { resolve } = require("node:path");
const { chromium, expect } = createRequire(
  resolve(__dirname, "../../../../frontend/package.json"),
)("@playwright/test");
const { user, viewer, origin, folder, other, phase, prepared } = JSON.parse(
  require("node:fs").readFileSync(0, "utf8"),
);
const assert = require("node:assert/strict");
assert(/^http:\/\/127\.0\.0\.1:\d+$/.test(origin));
const api = origin + "/api/";
const operators = api + "access/operators";
const click = (root, name) =>
  root.getByRole("button", { name, exact: true }).click();
const auth = (page, data) =>
  page.request.post(api + "auth/login", { data, headers: { Origin: origin } });

async function panel() {
  const browser = await chromium.launch({ channel: "chromium" });
  try {
    const owner = await browser.newPage({
      viewport: { width: 390, height: 850 },
    });
    const watch = await browser.newPage({
      viewport: { width: 1280, height: 850 },
    });
    for (const page of [owner, watch]) {
      page.setDefaultTimeout(16000);
      await page.route("**/*", (route) =>
        new URL(route.request().url()).origin === origin
          ? route.continue()
          : route.abort(),
      );
    }
    const login = await auth(owner, user);
    assert(login.ok());
    const token = (await login.json()).csrf_token;
    const headers = { Origin: origin, "X-CSRF-Token": token };
    await owner.goto(origin + "/#/folders/" + folder);
    await owner.getByText("Доступ наблюдателей", { exact: true }).click();
    const panel = owner.locator(".observer-access");
    const select = panel.getByRole("combobox");
    await select.selectOption(prepared);
    await expect(panel).toContainText("prepared · Вход закрыт");
    await expect(panel).toContainText("чтение файлов");
    if (phase === "grant") {
      await select.selectOption("");
      let creates = 0;
      await owner.route(operators, async (route) => {
        if (route.request().method() !== "POST") return route.fallback();
        creates++;
        const saved = await route.fetch();
        assert.equal(saved.status(), 201);
        await route.abort();
      });
      await panel.getByLabel("Логин наблюдателя").fill(viewer.login);
      await panel.getByLabel("Пароль наблюдателя").fill(viewer.password);
      await click(panel, "Создать учётную запись");
      await expect(panel).toContainText("reader · Вход закрыт");
      assert.equal(creates, 1);
      assert.equal((await auth(watch, viewer)).status(), 401);
    } else {
      const accounts = await (await owner.request.get(operators)).json();
      await select.selectOption(
        accounts.items.find((x) => x.login === viewer.login).id,
      );
      await expect(panel).toContainText("reader · Вход разрешён");
    }
    const id = await select.inputValue();
    const path = operators + "/" + id + "/folders/" + folder;
    if (phase === "grant") {
      const rights = await (await owner.request.get(path)).json();
      assert(Object.values(rights).every((v) => v === false));
      let changed = 0;
      await owner.route(path + "/observation", async (route) => {
        changed++;
        if (changed === 1)
          return route.fulfill({
            status: 403,
            json: { error: { code: "access_denied" } },
          });
        const applied = await route.fetch();
        assert.equal(applied.status(), 204);
        await route.abort();
      });
      await click(panel, "Разрешить вход и просмотр");
      await expect(panel.getByRole("alert")).toContainText(
        "Изменение не подтверждено",
      );
      await expect(panel).toContainText("reader · Вход закрыт");
      await click(panel, "Разрешить вход и просмотр");
      await expect(panel).toContainText("Просмотр этой копии подтверждён.");
      assert.equal(changed, 2);
    }
    await expect(panel).toContainText("reader · Вход разрешён");
    assert(await panel.evaluate((el) => el.scrollWidth <= el.clientWidth + 1));
    assert.deepEqual(await (await owner.request.get(path)).json(), {
      view_status: true,
      read_files: false,
      upload_files: false,
      manage_folder: false,
    });
    assert.equal(
      (
        await (
          await owner.request.get(operators + "/" + id + "/folders/" + other)
        ).json()
      ).view_status,
      false,
    );
    await watch.goto(origin + "/#/login");
    await watch.locator('input[name="username"]').fill(viewer.login);
    await watch.locator('input[name="password"]').fill(viewer.password);
    const response = watch.waitForResponse(api + "auth/login");
    await watch.locator("form").getByRole("button", { name: /Войти/ }).click();
    assert.equal((await response).status(), 200);
    const link = watch.locator('a[href="#/folders/' + folder + '"]');
    await expect(link).toBeVisible({ timeout: 16000 });
    await expect(
      watch.locator('a[href="#/folders/' + other + '"]'),
    ).toHaveCount(0);
    const scope = await (
      await watch.request.get(api + "access/folders")
    ).json();
    assert.deepEqual(
      scope.items.map((x) => x.id),
      [folder],
    );
    for (const endpoint of [
      "nodes",
      "agents",
      "access/operators",
      "access/audit",
      "rules",
      "delivery-alerts/" + folder,
      "access/operators/" + id + "/review",
    ])
      assert.equal(
        (await watch.request.get(api + endpoint)).status(),
        403,
        endpoint,
      );
    assert.equal(
      (
        await watch.request.get(api + "notifications/" + other + "/alerts")
      ).status(),
      404,
    );
    await link.click();
    await expect(
      watch.getByText("Состояние копии", { exact: true }),
    ).toBeVisible();
    await expect(
      watch.getByText("Открыть файлы", { exact: false }),
    ).toHaveCount(0);
    await expect(watch.getByText("Доступ наблюдателей")).toHaveCount(0);
    if (phase === "grant") {
      const form = watch.locator("form.alert-settings");
      await form.getByLabel("Подписаться на уведомления").check();
      await form.getByLabel("Порог задержки, секунды").fill("60");
      await click(form, "Сохранить");
      await expect(form).toContainText("Настройки сохранены.");
      console.log(
        "A35 create, denial, two lost replies, one selected copy and personal subscription OK",
      );
    } else {
      await expect(
        watch.getByText("Обнаружена задержка", { exact: false }),
      ).toBeVisible();
      await expect(
        watch.getByText("Нет связи с получателем", { exact: true }),
      ).toBeVisible();
      await click(panel, "Отозвать просмотр");
      await expect(panel).toContainText("Просмотр этой копии отозван.");
      await expect(
        watch.getByText("Нет доступа к этому разделу", { exact: true }),
      ).toBeVisible({ timeout: 13000 });
      assert.equal((await watch.request.get(api + "auth/me")).status(), 200);
      assert.equal(
        (
          await watch.request.get(api + "notifications/" + folder + "/alerts")
        ).status(),
        404,
      );
      await click(panel, "Разрешить просмотр");
      await expect(panel).toContainText("Просмотр этой копии подтверждён.");
      await click(panel, "Отключить вход");
      await click(panel, "Да, отключить вход");
      await expect(panel).toContainText("Вход отключён для всех папок.");
      await expect(
        watch.getByText("Войти в систему", { exact: true }),
      ).toBeVisible({ timeout: 13000 });
      assert.equal((await watch.request.get(api + "auth/me")).status(), 401);
      await click(panel, "Разрешить вход и просмотр");
      await expect(panel).toContainText("Просмотр этой копии подтверждён.");
      assert.equal((await watch.request.get(api + "auth/me")).status(), 401);
      await click(panel, "Отключить вход");
      await click(panel, "Да, отключить вход");
      await expect(panel).toContainText("Вход отключён для всех папок.");
      // A concurrent A17 edit must not be overwritten by the owner's old screen.
      await select.selectOption(prepared);
      await expect(panel).toContainText("чтение файлов");
      const independent = operators + "/" + prepared + "/folders/" + folder;
      const before = await (await owner.request.get(independent)).json();
      const updated = { ...before, upload_files: true };
      assert.equal(
        (
          await owner.request.put(independent, { headers, data: updated })
        ).status(),
        200,
      );
      await click(panel, "Разрешить вход и просмотр");
      await expect(panel).toContainText("Изменение не подтверждено");
      await expect(panel).toContainText("загрузка файлов");
      await click(panel, "Разрешить вход и просмотр");
      await expect(panel).toContainText("Просмотр этой копии подтверждён.");
      await click(panel, "Отозвать просмотр");
      await expect(panel).toContainText("Просмотр этой копии отозван.");
      assert.deepEqual(
        await (await owner.request.get(independent)).json(),
        updated,
      );
      await click(panel, "Отключить вход");
      await click(panel, "Да, отключить вход");
      await expect(panel).toContainText("Вход отключён для всех папок.");
      assert.equal(
        (
          await owner.request.put(independent, { headers, data: before })
        ).status(),
        200,
      );
      console.log(
        "A35 live revocation, session disabled, stale review rejected and independent rights preserved",
      );
    }
  } finally {
    await browser.close();
  }
}
panel().catch((err) => {
  console.error(err.name, err.message.slice(0, 700));
  process.exitCode = 1;
});
