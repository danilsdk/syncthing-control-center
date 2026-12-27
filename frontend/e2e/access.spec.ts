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
