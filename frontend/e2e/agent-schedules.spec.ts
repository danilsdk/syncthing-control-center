import { expect, test, type Page } from "@playwright/test";

const now = "2026-03-29T00:45:00Z";
const node = {
  id: "11111111-1111-4111-8111-111111111111", display_name: "Домашний Mac",
  via_agent: true, allow_commands: false, enabled: true, api_status: "ok", is_stale: false,
  syncthing_device_id: "MAC", last_seen_at: now, last_checked_at: now,
};
const rule = {
  id: "33333333-3333-4333-8333-333333333333", folder_id: "22222222-2222-4222-8222-222222222222",
  timezone: "Europe/Berlin", days_of_week: [1, 2, 3, 4, 5, 6, 7],
  start_time: "08:00", end_time: "18:00", enabled: true, version: 3,
};
const folder = {
  id: rule.folder_id, node_id: node.id, label: "Дом", syncthing_folder_id: "home", present: true,
  actual_paused: true, config_observed_at: now, desired_paused: true, active_rule_id: rule.id, is_stale: false,
};
const attempt = {
  id: "44444444-4444-4444-8444-444444444444", node_id: node.id, folder_id: rule.folder_id,
  desired_paused: false, source: "manual", manual_mode: "override", status: "pending",
  created_at: now, observed_paused: null, restart_required: null, verified_at: null,
  override_expires_at: "2026-03-29T01:45:00Z",
};

async function backend(page: Page) {
  const state = { allowed: true, connected: true, denied: false, old: false, writes: [] as object[] };
  await page.clock.setFixedTime(new Date(now));
  await page.route("**/api/**", (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    const send = (json: unknown, status = 200) => route.fulfill({ json, status });
    const list = (items: unknown[]) => send({ items, total: items.length, offset: 0, limit: 100 });
    if (path === "/api/auth/me") return send({ user: { login: "admin", id: "owner" },
      csrf_token: "request-token", expires_at: "2026-03-29T04:30:00Z" });
    if (path === "/api/nodes" && state.denied) return send({ error: { code: "denied" } }, 403);
    if (path === "/api/nodes") return state.connected ?
      list([{ ...node, allow_commands: !state.allowed }]) : route.abort("connectionrefused");
    if (path.endsWith("/folders")) return list([{ ...folder, is_stale: state.old,
      agent_access: { agent_id: "agent-1", can_pause: state.allowed } }]);
    if (path === "/api/rules") return list([{ ...rule, pause_override: state.writes.length ? {
      execution_id: attempt.id, desired_paused: false, starts_at: now, expires_at: attempt.override_expires_at,
    } : undefined }]);
    if (path.includes("/topology/")) return send({
      ...folder, folder_id: folder.id, participants: [{ ...folder, folder_id: folder.id,
        display_name: node.display_name, device_id: node.syncthing_device_id, relationship: "anchor",
        api_status: "ok", is_stale: state.old, allowed_actions: [], mode: "sendreceive" }],
    });
    if (path === "/api/executions/manual") {
      expect(req.headers()["x-csrf-token"]).toBe("request-token");
      state.writes.push(req.postDataJSON());
      return send(attempt, 202);
    }
    if (path === "/api/executions/" + attempt.id) return send(attempt);
    if (path === "/api/demo-files/target") return send({}, 404);
    if (path.endsWith("/storage")) return send({ mode: "server_copy", revision: 0, members: [] });
    return list([]);
  });
  return state;
}

test.use({ timezoneId: "Europe/Berlin" });
for (const width of [390, 1366]) {
  test("Служба без прямого подключения · " + width, async ({ page }) => {
    const state = await backend(page);
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/#/folders/" + folder.id);
    await expect(page.getByText(/Пауза затрагивает всю папку/)).toBeVisible();
    await expect(page.getByRole("heading", { name: "Ближайшие окна обмена" })).toBeVisible();
    await page.getByText("Ручное управление этой копией").click();
    await page.getByLabel("Цель для этой копии").selectOption("resume");
    await page.getByLabel("Окончание исключения по местному времени").fill("2026-03-29T03:45");
    await page.getByRole("button", { name: "Отправить запрос", exact: true }).click();
    await expect(page.getByRole("status", { name: "Результат команды" })).toContainText("Ожидает подтверждения");
    expect(state.writes).toHaveLength(1);
    expect(state.writes[0]).toMatchObject({
      mode: "override", folder_id: folder.id, rule_id: rule.id, expected_version: 3,
      desired_paused: false, expires_at: "2026-03-29T01:45:00.000Z",
    });
    await page.reload();
    await expect(page.getByText(/Возврат к расписанию/)).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
    state.connected = false;
    await page.evaluate(() => window.dispatchEvent(new Event("online")));
    await expect(page.getByText(/Нет связи с центром/)).toBeVisible();
    state.connected = true;
    await page.evaluate(() => window.dispatchEvent(new Event("online")));
    await expect(page.getByText(/Нет связи с центром/)).toHaveCount(0);
    await expect(page.getByText("Ручное управление этой копией")).toBeVisible();
    expect(state.writes).toHaveLength(1);
  });
}

test("Устаревшая копия и наблюдатель не управляют папкой", async ({ page }) => {
  const state = await backend(page);
  state.allowed = false;
  await page.goto("/#/folders/" + folder.id);
  await expect(page.getByText(/доступно только наблюдение/)).toBeVisible();
  await expect(page.getByText("Ручное управление этой копией")).toHaveCount(0);
  await page.goto("/#/rules/new?folder=" + folder.id);
  await expect(page.getByText(/Управление недоступно/)).toBeVisible();
  await expect(page.getByRole("button", { name: "Создать правило", exact: true })).toBeDisabled();
  state.allowed = true;
  state.old = true;
  await page.goto("/#/folders/" + folder.id);
  await page.reload();
  await expect(page.getByText(/нужно свежее наблюдение/)).toBeVisible();
  await expect(page.getByText("Ручное управление этой копией")).toHaveCount(0);
  expect(state.writes).toHaveLength(0);
});

test("Отказ в доступе не означает потерю связи с центром", async ({ page }) => {
  const state = await backend(page);
  state.denied = true;
  await page.goto("/#/folders");
  await expect(page.getByText(/Не удалось выполнить запрос/).first()).toBeVisible();
  await expect(page.getByText(/Нет связи с центром/)).toHaveCount(0);
});
