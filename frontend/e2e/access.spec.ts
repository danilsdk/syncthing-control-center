import { expect, test } from "@playwright/test";
import type { FolderAlerts, NotificationSettings } from "../src/types";

const folder = "22222222-2222-4222-8222-222222222222";
const settingsPath = `/api/notifications/${folder}/settings`;
const alertsPath = `/api/notifications/${folder}/alerts`;
const other = "33333333-3333-4333-8333-333333333333";

test("наблюдатель видит назначенную папку и настраивает личные оповещения", async ({
  page,
}) => {
  let settings: NotificationSettings = { enabled: false, delay_seconds: 900 };
  let granted = true;
  let testEvent = "";
  const requested: string[] = [];
  await page.route("**/api/**", async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    requested.push(path);
    if (path === "/api/auth/me")
      return route.fulfill({
        json: {
          user: { id: "operator", login: "operator", role: "operator" },
          csrf_token: "fixture",
          expires_at: new Date(Date.now() + 120_000).toISOString(),
        },
      });
    if (path === "/api/access/folders") {
      const items = granted
        ? [
            {
              id: folder,
              node_id: "server",
              label: "Общие документы",
              present: true,
              actual_paused: null,
              config_observed_at: null,
              runtime_state: null,
              runtime_observed_at: null,
              permissions: {
                view_status: true,
                read_files: false,
                upload_files: false,
                manage_folder: false,
              },
            },
          ]
        : [];
      return route.fulfill({
        json: { items, total: items.length, limit: 100, offset: 0 },
      });
    }
    if (path === alertsPath)
      return route.fulfill({
        json: { folder_id: folder, items: [], journal: [] },
      });
    if (path === settingsPath) {
      if (req.method() === "PUT") {
        expect(req.headers()["x-csrf-token"]).toBe("fixture");
        settings = req.postDataJSON();
      }
      return route.fulfill({ json: settings });
    }
    if (path === `/api/notifications/${folder}/test`) {
      testEvent = req.postDataJSON().event_id;
      return route.fulfill({
        status: 202,
        json: { id: "test", state: "pending" },
      });
    }
    return route.fulfill({ status: 403, json: {} });
  });

  await page.goto("/#/overview");
  await page.getByRole("link", { name: "Общие документы" }).click();
  await expect(page.getByText("Состояние не определено.")).toBeVisible();
  await expect(
    page.getByText("Пока нет записей о задержках и восстановлении."),
  ).toBeVisible();
  await expect(page.getByRole("link", { name: "Открыть файлы" })).toHaveCount(
    0,
  );
  await expect(page.getByRole("link", { name: "Правила" })).toHaveCount(0);
  await page.getByLabel("Подписаться на уведомления").check();
  await page.getByLabel("Порог задержки, секунды").fill("60");
  await page.getByRole("button", { name: "Сохранить" }).click();
  await expect(page.getByText("Настройки сохранены.")).toBeVisible();
  expect(settings).toEqual({ enabled: true, delay_seconds: 60 });
  await page.getByRole("button", { name: "Поставить тест в очередь" }).click();
  await expect(
    page.getByText("Тестовое уведомление · В очереди"),
  ).toBeVisible();
  expect(testEvent).toMatch(/^[a-f0-9-]{36}$/);

  await page.goto("/#/rules/new");
  await expect(
    page.getByText("Нет доступа к этому разделу", { exact: true }),
  ).toBeVisible();
  granted = false;
  await page.goto(`/#/folders/${folder}`);
  await page.getByRole("button", { name: "Обновить" }).click();
  await expect(
    page.getByText("Нет доступа к этому разделу", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Уведомления о доставке" }),
  ).toHaveCount(0);
  expect(
    requested.filter((path) =>
      /^\/api\/(rules|executions|nodes|files|delivery-alerts|analytics)(\/|$)/.test(
        path,
      ),
    ),
  ).toEqual([]);
});

test("наблюдатель видит журнал только выданной копии и теряет его при отзыве", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const requested: string[] = [];
  let allowed = true;
  let alerts: FolderAlerts | null = {
    folder_id: folder,
    items: [
      {
        id: "delay",
        device_id: null,
        device_name: null,
        state: "delayed",
        reason: "offline",
        elapsed_seconds: 900,
        deadline_at: null,
      },
    ],
    journal: [
      {
        id: "notice",
        kind: "delivery_delayed",
        state: "pending",
        attempts: 0,
        created_at: "2026-12-21T08:20:00Z",
        finished_at: null,
      },
    ],
  };
  await page.route("**/api/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    requested.push(path);
    if (path === "/api/auth/me")
      return route.fulfill({
        json: {
          user: { id: "observer", login: "observer", role: "operator" },
          csrf_token: "fixture",
          expires_at: new Date(Date.now() + 120_000).toISOString(),
        },
      });
    if (path === "/api/access/folders") {
      const items = [other, folder].map((id) => ({
        id,
        node_id: id === folder ? "server" : "laptop",
        label: "Общие документы",
        present: null,
        actual_paused: null,
        config_observed_at: null,
        runtime_state: null,
        runtime_observed_at: null,
        permissions: {
          view_status: allowed && id === folder,
          read_files: !allowed || id === other,
          upload_files: false,
          manage_folder: false,
        },
      }));
      return route.fulfill({
        json: { items, total: 2, limit: 100, offset: 0 },
      });
    }
    if (path === alertsPath && alerts) return route.fulfill({ json: alerts });
    return route.fulfill({
      status: 404,
      json: { error: { code: "not_found" } },
    });
  });
  await page.goto("/#/overview");
  const granted = page.locator(`li:has(> a[href="#/folders/${folder}"])`);
  const restricted = page.locator(`li:has(> a[href="#/folders/${other}"])`);
  await expect(
    restricted.getByText("Доступ к состоянию не выдан."),
  ).toBeVisible();
  await expect(restricted.getByText("Журнал уведомлений")).toHaveCount(0);
  await expect(granted.getByText("Нет связи с получателем")).toBeVisible();
  await expect(granted.getByText("Обнаружена задержка")).toBeVisible();
  await expect(granted.getByText(/В очереди/)).toBeVisible();
  await expect(granted.getByText("Устройство")).toHaveCount(0);
  await expect(granted.getByRole("button")).toHaveCount(0);
  const refresh = page.getByRole("button", { name: "Обновить", exact: true });

  alerts = { ...alerts, folder_id: other };
  await refresh.click();
  await expect(
    granted.getByText("Не удалось проверить данные этой копии."),
  ).toBeVisible();
  await expect(granted.getByText("Журнал уведомлений")).toHaveCount(0);
  alerts = {
    ...alerts,
    folder_id: folder,
    items: [],
    journal: [
      {
        ...alerts.journal[0],
        kind: "delivery_recovered",
      },
    ],
  };
  await refresh.click();
  await expect(granted.getByText("Доставка восстановлена")).toBeVisible();
  await expect(granted.getByText("Нет связи с получателем")).toHaveCount(0);

  // The protected endpoint can see the revocation before the folder list refreshes.
  alerts = null;
  await refresh.click();
  await expect(
    granted.getByText("Нет доступа к диагностике этой копии."),
  ).toBeVisible();
  await expect(granted.getByText("Доставка восстановлена")).toHaveCount(0);
  allowed = false;
  await refresh.click();
  await expect(granted.getByText("Доступ к состоянию не выдан.")).toBeVisible();
  await expect(
    granted.getByText("Задержки доставки", { exact: false }),
  ).toHaveCount(0);
  expect(new Set(requested)).toEqual(
    new Set(["/api/auth/me", "/api/access/folders", alertsPath]),
  );
});

test("владелец проверяет актуальные права после потери ответа и отказа", async ({
  page,
}) => {
  const who = "44444444-4444-4444-8444-444444444444";
  const node = "55555555-5555-4555-8555-555555555555";
  const user = { id: who, login: "guest", is_active: false };
  const base = "/api/access/operators";
  const rights = {
    view_status: false,
    read_files: true,
    upload_files: false,
    manage_folder: false,
  };
  const mutations: string[] = [];
  let created = false;
  let local = false;
  let incomplete = false;
  const items = (items: object[]) => ({
    items,
    total: items.length,
    limit: 100,
    offset: 0,
  });
  await page.setViewportSize({ width: 390, height: 850 });
  await page.route("**/api/**", async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    if (path === "/api/auth/me")
      return route.fulfill({
        headers: local ? { "X-SCC-Local-Center": "1" } : {},
        json: {
          user: { id: "owner", login: "owner" },
          csrf_token: "fixture",
          expires_at: new Date(Date.now() + 120000).toISOString(),
        },
      });
    if (path === "/api/nodes")
      return route.fulfill({
        json: items([
          {
            id: node,
            display_name: "Ноутбук",
            enabled: true,
            api_status: "ok",
          },
        ]),
      });
    if (path === "/api/nodes/" + node + "/folders")
      return route.fulfill({
        json: items([
          {
            id: folder,
            node_id: node,
            label: "Проекты",
            present: true,
            syncthing_folder_id: "demo",
            actual_paused: false,
          },
        ]),
      });
    if (path === "/api/demo-files/target")
      return route.fulfill({ status: 404, json: {} });
    if (path.startsWith(base) && req.method() !== "GET") {
      expect(req.headers()["x-csrf-token"]).toBe("fixture");
      mutations.push(req.method());
      if (path === base) {
        expect(req.postDataJSON().login).toBe("guest");
        created = true;
        return route.abort();
      }
      expect(path).toBe(
        base + "/" + who + "/folders/" + folder + "/observation",
      );
      const data = req.postDataJSON();
      expect(data.expected.account.id).toBe(who);
      expect(data.expected.assignments[0].permissions.read_files).toBe(true);
      if (data.action === "allow") {
        user.is_active = true;
        rights.view_status = true;
        return route.abort();
      }
      // A nominally successful response with no change must not confirm revocation.
      return route.fulfill({ status: 204 });
    }
    if (path === base)
      return route.fulfill({ json: items(created ? [user] : []) });
    if (path === base + "/" + who + "/review")
      return route.fulfill({
        json: {
          account: user,
          assignments: [
            {
              folder_id: folder,
              label: "Проекты",
              device: "Ноутбук",
              permissions: incomplete ? {} : rights,
            },
          ],
        },
      });
    return route.fulfill({ json: items([]) });
  });
  await page.goto("/#/folders/" + folder);
  await expect(
    page.getByText("Уведомления о доставке", { exact: true }),
  ).toBeVisible();
  await expect(page.getByText("Доступ наблюдателей")).toHaveCount(0);
  local = true;
  await page.reload();
  await page.getByText("Доступ наблюдателей", { exact: true }).click();
  const panel = page.locator(".observer-access");
  await panel.getByLabel("Логин наблюдателя").fill("guest");
  await panel.getByLabel("Пароль наблюдателя").fill("demo-password-only");
  await panel.getByRole("button", { name: "Создать учётную запись" }).click();
  await expect(panel).toContainText("guest · Вход закрыт");
  await expect(panel).toContainText("чтение файлов");
  await panel
    .getByRole("button", { name: "Разрешить вход и просмотр" })
    .click();
  await expect(panel).toContainText("Просмотр этой копии подтверждён.");
  await panel.getByRole("button", { name: "Отозвать просмотр" }).click();
  await expect(panel).toContainText("Изменение не подтверждено");
  await expect(panel).toContainText("Просмотр этой копии назначен.");
  incomplete = true;
  await panel.getByRole("button", { name: "Отозвать просмотр" }).click();
  await expect(panel).toContainText("Не удалось проверить права наблюдателя");
  await expect(
    panel.getByRole("button", { name: "Отозвать просмотр" }),
  ).toHaveCount(0);
  expect(mutations).toEqual(["POST", "PUT", "PUT", "PUT"]);
  expect(page.url()).not.toContain("demo-password-only");
});
