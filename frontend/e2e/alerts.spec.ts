import { expect, test } from "@playwright/test";
import type { DeliveryAlert, NotificationReceipt } from "../src/types";

const folderId = "22222222-2222-4222-8222-222222222222";
const nodeId = "11111111-1111-4111-8111-111111111111";
const when = "2026-12-21T08:20:00Z";
const alert: DeliveryAlert = {
  id: "delay-one",
  device_id: "DEVICE-B",
  device_name: "Тестовый ноутбук",
  state: "delayed",
  reason: "offline",
  elapsed_seconds: 900,
  deadline_at: when,
};

test("обзор показывает причину, а после восстановления сохраняет журнал", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  let recovered = false;
  await page.route("**/api/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    const items = (value: object[]) => ({
      items: value,
      total: value.length,
      limit: 50,
      offset: 0,
    });
    if (path === "/api/auth/me")
      return route.fulfill({
        json: {
          user: { id: "admin", login: "admin" },
          csrf_token: "fixture",
          expires_at: new Date(Date.now() + 60_000).toISOString(),
        },
      });
    if (path === "/api/nodes")
      return route.fulfill({
        json: items([
          {
            id: nodeId,
            display_name: "VPS",
            api_status: "ok",
            enabled: true,
          },
        ]),
      });
    if (path === `/api/nodes/${nodeId}/folders`)
      return route.fulfill({
        json: items([
          {
            id: folderId,
            node_id: nodeId,
            label: "Общие документы",
            present: true,
            syncthing_folder_id: "demo",
            actual_paused: false,
          },
        ]),
      });
    if (path === `/api/delivery-alerts/${folderId}`) {
      const journal: NotificationReceipt[] = recovered
        ? [
            {
              id: "journal-recovery",
              kind: "delivery_recovered",
              state: "pending",
              attempts: 0,
              created_at: when,
              finished_at: null,
            },
          ]
        : [];
      return route.fulfill({
        json: { folder_id: folderId, items: recovered ? [] : [alert], journal },
      });
    }
    if (path === "/api/demo-files/target")
      return route.fulfill({ status: 404, json: {} });
    return route.fulfill({ json: items([]) });
  });
  await page.goto("/#/overview");
  await expect(
    page.getByRole("heading", { name: "Задержки доставки" }),
  ).toBeVisible();
  await expect(page.getByText("Тестовый ноутбук")).toBeVisible();
  await expect(page.getByText("Нет связи с получателем")).toBeVisible();
  await expect(page.getByText("15 мин")).toBeVisible();
  await expect(page.getByText("Срок, UTC")).toBeVisible();
  await expect(
    page.getByRole("link", { name: "Состояние папки и уведомления" }),
  ).toHaveAttribute("href", `#/folders/${folderId}`);
  recovered = true;
  await page.getByRole("button", { name: "Обновить", exact: true }).click();
  await expect(page.getByText("Нет связи с получателем")).toHaveCount(0);
  await page.getByText("Журнал уведомлений").click();
  await expect(page.getByText("Доставка восстановлена")).toBeVisible();
  await expect(page.getByText(/В очереди/)).toBeVisible();
});
