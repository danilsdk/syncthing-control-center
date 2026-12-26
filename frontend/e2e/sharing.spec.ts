import { test, expect, type Page } from "@playwright/test";

const id = (n: number) =>
  "ba230000-0000-4000-8000-" + n.toString().padStart(12, "0");
const key = "test-loopback-only";
const now = new Date().toISOString();
const nodes = ["Центр", "Мастерская"].map((display_name, i) => ({
  id: id(i + 1),
  via_agent: i === 1,
  display_name,
  api_status: "ok",
  enabled: true,
  syncthing_device_id: "DEVICE-" + i,
  is_stale: false,
  last_checked_at: now,
  last_seen_at: now,
  created_at: now,
  updated_at: now,
}));
const folders = [0, 1, 2].map((i) => ({
  id: id(10 + i),
  node_id: nodes[i === 2 ? 1 : 0].id,
  label: "Путевые заметки",
  present: true,
  syncthing_folder_id: i === 0 ? "unrelated" : "demo",
  is_stale: false,
  actual_paused: false,
  config_observed_at: now,
  runtime_observed_at: now,
  runtime_state: "idle",
  need_bytes: 0,
  pull_errors: 0,
  desired_paused: null,
  active_rule_id: null,
}));
const plan = {
  source_node_id: id(1),
  target_node_id: id(2),
  syncthing_folder_id: "demo",
  agent_id: id(3),
  operation: id(4),
  mode: "sendreceive",
  label: "Путевые заметки",
  path: "C:\\Демонстрация\\Путевые заметки",
  peer: "Мастерская",
  peer_id: "DEVICE-",
  others: ["Архив"],
  source: "configured",
  target: "nonempty",
  expires: 210,
  steps: ["add_member"],
  peer_steps: ["create_folder"],
};
async function setup(page: Page) {
  const state = { phase: "idle", verified: false, apply: 0, reads: 0 };
  await page.addInitScript(
    (value) => sessionStorage.setItem("scc-setup", value),
    key,
  );
  await page.route("**/api/**", (route) => {
    const req = route.request(),
      path = new URL(req.url()).pathname;
    expect(req.headers()["x-scc-setup"]).toBeUndefined();
    const list = (items: unknown[]) =>
      route.fulfill({
        json: { items, total: items.length, limit: 100, offset: 0 },
      });
    if (path === "/api/auth/me")
      return route.fulfill({
        json: {
          user: { id: id(70), login: "admin" },
          csrf_token: "test-csrf",
          expires_at: "2099-01-01T00:00:00Z",
        },
      });
    if (path === "/api/nodes") return list(nodes);
    if (path === "/api/agents")
      return list([
        {
          agent_id: id(3),
          node_id: id(2),
          device_id: "DEVICE-1",
          display_name: "Мастерская",
          folders: [],
          observation_fresh: true,
          status: "online",
          observation: { folders: [{ folder_id: "demo" }] },
        },
      ]);
    for (const node of nodes)
      if (path === "/api/nodes/" + node.id + "/folders")
        return list(folders.filter((f) => f.node_id === node.id));
    if (path.includes("/topology/")) {
      const current = folders.find((f) => path.endsWith(f.id))!;
      if (current.id === id(11)) state.reads++;
      const participants = [current, folders[2]].map((copy, i) => ({
        node_id: copy.node_id,
        folder_id: copy.id,
        device_id: nodes[i].syncthing_device_id,
        display_name: nodes[i].display_name,
        mode: "sendreceive",
        api_status: "ok",
        present: true,
        actual_paused: false,
        topology_observed_at: now,
        runtime_observed_at: now,
        config_observed_at: now,
        observation_age_seconds: 0,
        need_bytes: 0,
        pull_errors: 0,
        is_stale: i === 1 && !state.verified,
        relationship: i === 0 ? "anchor" : "confirmed",
        allowed_actions: [],
      }));
      return route.fulfill({
        json: { ...current, folder_id: current.id, participants },
      });
    }
    return list([]);
  });
  const result = () =>
    state.phase === "idle"
      ? { phase: "idle", source_node_id: id(1) }
      : {
          ...plan,
          phase: state.phase,
          confirmation:
            state.phase === "review"
              ? id(5)
              : state.phase === "pending"
                ? id(6)
                : null,
          outcomes: ["verified", "pending"].includes(state.phase)
            ? [
                { node_id: id(1), action: "add_member", status: "verified" },
                {
                  node_id: id(2),
                  action: "create_folder",
                  status: state.phase === "verified" ? "verified" : "unknown",
                },
              ]
            : [],
        };
  await page.route("**/setup/share/**", (route) => {
    const req = route.request();
    expect(req.headers()["x-scc-setup"]).toBe(key);
    expect(req.url()).not.toContain(key);
    if (req.method() === "POST") {
      expect(req.headers()["x-csrf-token"]).toBe("test-csrf");
      if (req.url().endsWith("/start")) {
        expect(req.postDataJSON()).toEqual({ agent: id(3), folder: id(11) });
        state.phase = "review";
      } else if (req.url().endsWith("/apply")) {
        state.apply++;
        expect(req.postDataJSON()).toEqual({
          operation: id(4),
          confirmation: id(state.apply === 1 ? 5 : 6),
        });
        state.phase = state.apply === 1 ? "pending" : "verified";
        if (state.apply === 1) return route.abort();
      } else state.phase = "idle";
    }
    return route.fulfill({ json: result() });
  });
  await page.goto("/#/folders");
  await page.getByRole("button", { name: "Поделиться папкой" }).click();
  return state;
}

for (const width of [390, 1366]) {
  test(
    "Обмен сохраняет выбор, ждёт свежую связь и открывает нужную копию · " +
      width,
    async ({ page }) => {
      await page.setViewportSize({ width, height: 844 });
      const state = await setup(page);
      const dialog = page.getByRole("dialog");
      await dialog.getByLabel("Папка в центре").selectOption(id(11));
      await dialog
        .getByRole("button", { name: "Запросить разрешение" })
        .click();
      await expect(dialog).toContainText("Возможны конфликты");
      await expect(dialog).toContainText("Архив");
      expect(
        await dialog.evaluate(
          (el) =>
            el.scrollWidth <= el.clientWidth &&
            document.documentElement.scrollWidth <= innerWidth,
        ),
      ).toBe(true);
      await dialog.getByRole("button", { name: "Подтвердить обмен" }).click();
      await expect(dialog).toContainText("Нет ответа");
      await page.keyboard.press("Escape");
      await page.getByRole("button", { name: "Поделиться папкой" }).click();
      await expect(dialog).toContainText("Настройка приостановлена");
      expect(state.apply).toBe(1);
      await dialog
        .getByRole("button", { name: "Проверить и продолжить" })
        .click();
      await expect(dialog).toContainText("Проверяем связь");
      await expect.poll(() => state.reads).toBeGreaterThan(0);
      await expect(page).toHaveURL(/#\/folders$/);
      state.verified = true;
      await expect(page).toHaveURL("/#/folders/" + id(11), { timeout: 10000 });
      await expect(
        page.getByText(/Доставку файлов проверьте отдельно/),
      ).toBeVisible();
      expect(state.apply).toBe(2);
    },
  );
}

test("При смене плана нет повторного применения", async ({ page }) => {
  const state = await setup(page);
  state.phase = "changed";
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "Поделиться папкой" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Папка или состав обмена изменились");
  await expect(
    dialog.getByRole("button", { name: "Подтвердить обмен" }),
  ).toHaveCount(0);
  expect(state.apply).toBe(0);
});

test("Конфликт пути оставляет выбор доступным без повторной команды", async ({
  page,
}) => {
  const state = await setup(page);
  let requests = 0;
  await page.route("**/setup/share/start", (route) => {
    requests++;
    expect(route.request().postDataJSON()).toEqual({ agent: id(3) });
    return route.fulfill({
      status: 409,
      json: { detail: "share_unavailable" },
    });
  });
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("button", { name: "Выбрать папку" }).click();
  await expect(dialog).toContainText("Вложенные папки Syncthing");
  await dialog.getByLabel("Папка в центре").selectOption(id(11));
  await expect(
    dialog.getByRole("button", { name: "Запросить разрешение" }),
  ).toBeEnabled();
  expect(requests).toBe(1);
  expect(state.apply).toBe(0);
});

test("Неполный ответ не разрешает подтверждение", async ({ page }) => {
  const state = await setup(page);
  await page.keyboard.press("Escape");
  await page.route("**/setup/share/status", (route) =>
    route.fulfill({
      json: { ...plan, phase: "review", confirmation: null, outcomes: [] },
    }),
  );
  await page.getByRole("button", { name: "Поделиться папкой" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("alert")).toContainText(
    "Нет актуального плана",
  );
  await expect(
    dialog.getByRole("button", { name: "Подтвердить обмен" }),
  ).toHaveCount(0);
  expect(state.apply).toBe(0);
});
