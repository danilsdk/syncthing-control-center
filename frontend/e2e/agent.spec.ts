import { expect, test } from "@playwright/test";
import type { DeviceAgent } from "../src/types";

test("Приглашение одноразовое, подтверждается по отпечатку, истекает и отзывается", async ({ page }) => {
  const agentId = "be64db7b-ae17-4cb0-8ff3-0ca074d27519";
  const deviceId = Array(8).fill("AAAAAAA").join("-");
  const fingerprint = "1234567890abcdef";
  const expiry = new Date(Date.now() + 600_000).toISOString();
  const agent: DeviceAgent = {
    agent_id: agentId, device_id: deviceId, display_name: "Тестовый Mac",
    status: "invited", fingerprint: null, expires_at: expiry, folders: [
      { folder_id: "shared", allow_files: true, allow_pause: false },
    ], observation: null, observation_fresh: false, last_contact_at: null,
    last_observed_at: null, error: null,
  };
  const secret = "demo" + "0".repeat(39);
  let created = false;
  await page.route("**/api/**", async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    const respond = (json: unknown, status = 200) => route.fulfill({ json, status });
    const list = (items: unknown[]) => respond({ items, total: items.length, offset: 0, limit: 100 });
    if (path === "/api/auth/me") return respond({
      user: { login: "admin", id: "admin", role: "administrator" }, csrf_token: "scc-token", expires_at: expiry,
    });
    if (path === "/api/agents" && req.method() === "POST") {
      expect(req.headers()["x-csrf-token"]).toBe("scc-token");
      expect(req.postDataJSON()).toEqual({ display_name: agent.display_name, device_id: deviceId, folders: agent.folders });
      created = true;
      return respond({ agent_id: agentId, expires_at: expiry, invitation: secret }, 201);
    }
    if (path === "/api/agents") return list(created ? [agent] : []);
    if (path === `/api/agents/${agentId}/confirm`) {
      expect(req.postDataJSON()).toEqual({ fingerprint });
      expect(req.headers()["x-csrf-token"]).toBe("scc-token");
      agent.status = "offline";
      agent.fingerprint = null;
      return respond(agent);
    }
    if (path === `/api/agents/${agentId}/revoke`) {
      expect(req.headers()["x-csrf-token"]).toBe("scc-token");
      agent.status = "revoked";
      return respond(agent);
    }
    return list([]);
  });

  await page.goto("/#/devices");
  await page.getByRole("button", { name: "Локальные службы" }).click();
  await page.getByRole("button", { name: "Создать приглашение" }).click();
  await page.getByLabel("Имя компьютера").fill(agent.display_name);
  await page.getByLabel("Syncthing Device ID", { exact: true }).fill(deviceId);
  await page.getByLabel("Folder ID, по одному на строку").fill("shared");
  await page.getByLabel("Разрешить передачу и сверку файлов в этих папках").check();
  await page.getByRole("button", { name: "Выпустить приглашение" }).click();
  await expect(page.getByLabel("Одноразовый секрет")).toHaveValue(secret);
  expect(await page.evaluate(() => JSON.stringify([localStorage, sessionStorage]))).not.toContain(secret);
  const row = page.getByRole("article", { name: agent.display_name });
  await expect(row.getByText("Ожидает подключения")).toBeVisible();

  agent.status = "pending";
  agent.fingerprint = fingerprint;
  await expect(row.getByText("Ожидает подтверждения")).toBeVisible({ timeout: 8000 });
  await expect(page.getByLabel("Одноразовый секрет")).toHaveCount(0);
  await row.getByLabel("Отпечаток с компьютера").fill("0000000000000000");
  await expect(row.getByRole("button", { name: "Подтвердить подключение" })).toBeDisabled();
  await row.getByLabel("Отпечаток с компьютера").fill(fingerprint);
  await row.getByRole("button", { name: "Подтвердить подключение" }).click();
  await expect(row.getByText("Нет связи со службой")).toBeVisible();
  await row.getByRole("button", { name: "Отозвать", exact: true }).click();
  await row.getByRole("button", { name: "Подтвердить отзыв" }).click();
  await expect(row.getByText("Подключение отозвано")).toBeVisible();

  agent.status = "expired";
  await expect(row.getByText("Срок приглашения истёк")).toBeVisible({ timeout: 8000 });
  await expect(row.getByRole("button", { name: "Подтвердить подключение" })).toHaveCount(0);
  await row.getByRole("button", { name: "Отозвать", exact: true }).click();
  await row.getByRole("button", { name: "Подтвердить отзыв" }).click();
  await expect(row.getByText("Подключение отозвано")).toBeVisible();
});
