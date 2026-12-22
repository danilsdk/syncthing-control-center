import { expect, test } from "@playwright/test";
import type { NotificationSettings } from "../src/types";

const folder = "22222222-2222-4222-8222-222222222222";
const settingsPath = `/api/notifications/${folder}/settings`;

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
      /^\/api\/(rules|executions|nodes|files)(\/|$)/.test(path),
    ),
  ).toEqual([]);
});
