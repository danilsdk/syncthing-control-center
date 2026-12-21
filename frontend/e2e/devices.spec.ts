import { test, expect, type Page } from "@playwright/test";
import type { Node } from "../src/types";

const now = "2026-12-19T13:00:00Z";
const node: Node = {
  id: "node-1",
  display_name: "Сервер",
  enabled: true,
  syncthing_device_id: "TEST-DEVICE",
  api_status: "ok",
  last_checked_at: now,
  last_seen_at: now,
  is_stale: false,
  created_at: now,
  updated_at: now,
  allow_commands: true,
};
const folder = {
  id: "folder-1",
  node_id: node.id,
  syncthing_folder_id: "shared",
  label: "Практикум",
  present: true,
  actual_paused: false,
  is_stale: false,
  config_observed_at: now,
  runtime_observed_at: now,
  runtime_state: "idle",
  need_bytes: 0,
  pull_errors: 0,
  active_rule_id: null,
  desired_paused: null,
};

async function backend(page: Page) {
  const state = {
    nodes: [] as Node[],
    peerIds: ["NEIGHBOUR"],
    submits: 0,
    patches: 0,
    status: 201,
    error: "",
    folderError: false,
  };
  await page.route("**/api/**", async (route) => {
    const req = route.request(),
      path = new URL(req.url()).pathname;
    const respond = (json: unknown, status = 200) =>
      route.fulfill({ status, json });
    const list = (items: unknown[]) =>
      respond({ items, total: items.length, offset: 0, limit: 100 });
    if (path === "/api/auth/me")
      return respond({
        user: { login: "admin", id: "a" },
        csrf_token: "session",
        expires_at: "2099-01-01T00:00:00Z",
      });
    if (path === "/api/connections")
      return list([
        {
          connection_ref: "prepared",
          display_name: "Офис",
          allow_commands: true,
        },
      ]);
    if (path === "/api/topology/nodes/node-1/folders/folder-1")
      return respond({
        participants: [
          {
            relationship: "anchor",
            node_id: node.id,
            folder_id: folder.id,
            device_id: node.syncthing_device_id,
            is_stale: false,
          },
          ...state.peerIds.map((device_id) => ({
            relationship: "incomplete",
            node_id: null,
            folder_id: null,
            device_id,
            is_stale: true,
          })),
        ],
      });
    if (path === "/api/nodes" && req.method() === "POST") {
      state.submits++;
      expect(req.headers()["x-csrf-token"]).toBe("session");
      expect(req.postDataJSON()).toEqual({
        connection_ref: "prepared",
        display_name: node.display_name,
      });
      if (state.status !== 201)
        return respond({ error: { code: state.error } }, state.status);
      state.nodes = [{ ...node }];
      return respond(node, 201);
    }
    if (path === "/api/nodes/node-1" && req.method() === "PATCH") {
      state.patches++;
      Object.assign(state.nodes[0], req.postDataJSON());
      return respond(state.nodes[0]);
    }
    if (path === "/api/nodes") return list(state.nodes);
    if (path === "/api/nodes/node-1/folders")
      return state.folderError ? respond({}, 503) : list([folder]);
    return list([]);
  });
  return state;
}
async function choose(page: Page) {
  await page.goto("/#/devices");
  await page.getByRole("button", { name: /Офис/ }).click();
  await page.getByLabel("Название в панели").fill(node.display_name);
}
for (const width of [390, 1366])
  test(`подключение и редактирование на ширине ${width}`, async ({ page }) => {
    await page.setViewportSize({ width, height: 850 });
    const state = await backend(page);
    await choose(page);
    await page.getByRole("button", { name: "Проверить и подключить" }).click();
    await expect(page.getByText("Идентичность подтверждена")).toBeVisible();
    await expect(
      page.locator(".device-wizard").getByRole("link", { name: /Практикум/ }),
    ).toHaveAttribute("href", "#/folders/folder-1");
    await page.getByRole("button", { name: "К устройствам" }).click();
    await expect(page.getByText("Последняя успешная связь")).toBeVisible();
    await expect(page.getByText("Последняя проверка")).toBeVisible();
    await expect(page.getByText("NEIGHBOUR")).toBeVisible();
    expect(
      await page
        .locator(".mast nav")
        .evaluate((el) => el.scrollWidth <= el.clientWidth + 1),
    ).toBe(true);
    await page.getByRole("button", { name: "Переименовать" }).click();
    await page.getByLabel("Новое имя").fill("Архив");
    await page.getByRole("button", { name: "Сохранить" }).click();
    await expect(page.getByRole("heading", { name: "Архив" })).toBeVisible();
    await page.getByRole("button", { name: "Отключить", exact: true }).click();
    await expect(page.getByText(/история сохранятся/)).toBeVisible();
    await page.getByRole("button", { name: "Отмена" }).click();
    expect(state.patches).toBe(1);
    await page.getByRole("button", { name: "Отключить", exact: true }).click();
    await page.getByRole("button", { name: "Подтвердить отключение" }).click();
    await page.getByRole("button", { name: "Включить наблюдение" }).click();
    await expect(
      page.getByRole("button", { name: "Отключить", exact: true }),
    ).toBeVisible();
    expect(state.patches).toBe(3);
    expect(state.submits).toBe(1);
  });
test("зарегистрированный сосед больше не показывается как неподключённый", async ({
  page,
}) => {
  const state = await backend(page);
  state.nodes = [node];
  await page.goto("/#/devices");
  const nearby = page.locator("section.device-row code");
  await expect(nearby).toHaveText(["NEIGHBOUR"]);
  state.nodes.push({
    ...node,
    id: "node-2",
    display_name: "Ноутбук",
    syncthing_device_id: "NEIGHBOUR",
  });
  // The registry can update before topology catches up.
  state.peerIds.push("SECOND-PEER");
  await page.getByRole("button", { name: "Обновить", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Ноутбук" })).toBeVisible();
  await expect(nearby).toHaveText(["SECOND-PEER"]);
});
test("повтор чтения папок не отправляет регистрацию заново", async ({
  page,
}) => {
  const state = await backend(page);
  state.folderError = true;
  await choose(page);
  await page.getByRole("button", { name: "Проверить и подключить" }).click();
  await expect(page.getByText(/Устройство добавлено/)).toBeVisible();
  state.folderError = false;
  await page.getByRole("button", { name: "Загрузить папки снова" }).click();
  await expect(
    page.locator(".device-wizard").getByText("Практикум"),
  ).toBeVisible();
  expect(state.submits).toBe(1);
});
test("сбой проверки, дубликат и истечение сессии", async ({ page }) => {
  const state = await backend(page);
  await choose(page);
  const submit = page.getByRole("button", { name: "Проверить и подключить" });
  for (const [status, code, text] of [
    [502, "upstream_unreachable", "Устройство недоступно"],
    [502, "upstream_invalid_response", "Сверьте Device ID"],
    [409, "connection_already_registered", "уже зарегистрировано"],
  ] as const) {
    state.status = status;
    state.error = code;
    await submit.click();
    await expect(page.getByRole("alert")).toContainText(text);
  }
  state.status = 401;
  state.error = "authentication_required";
  await submit.click();
  await expect(page.getByLabel("Логин")).toBeVisible();
  await expect(page.getByText(/Сессия завершена/)).toBeVisible();
});
test("при смене Device ID устаревшие данные не означают доступность", async ({
  page,
}) => {
  const state = await backend(page);
  state.nodes = [
    {
      ...node,
      api_status: "identity_mismatch",
      is_stale: true,
      allow_commands: false,
    },
  ];
  await page.goto("/#/devices");
  await expect(page.getByText("Смена идентичности")).toBeVisible();
  await expect(page.getByText(/Команды заблокированы/)).toBeVisible();
});

test("нет подготовленных подключений, затем обновление и защита от двойной отправки", async ({
  page,
}) => {
  const state = await backend(page);
  await page.route("**/api/connections?*", (route) =>
    route.fulfill({ json: { items: [], total: 0 } }),
  );
  await page.goto("/#/devices");
  await expect(page.getByText(/Доступных подключений пока нет/)).toBeVisible();
  await page.unroute("**/api/connections?*");
  await page.getByRole("button", { name: "Обновить", exact: true }).click();
  await page.getByRole("button", { name: /Офис/ }).click();
  await page.getByLabel("Название в панели").fill(node.display_name);
  let release!: () => void;
  const wait = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route("**/api/nodes", async (route) => {
    await wait;
    await route.fallback();
  });
  const submit = page.getByRole("button", { name: "Проверить и подключить" });
  await submit.click();
  await expect(
    page.getByRole("button", { name: "Проверяем устройство…" }),
  ).toBeDisabled();
  await page.keyboard.press("Enter");
  release();
  await expect(page.getByText("Идентичность подтверждена")).toBeVisible();
  expect(state.submits).toBe(1);
});

test("навигация и мастер помещаются в узкий экран", async ({ page }) => {
  await backend(page);
  await page.goto("/#/devices");
  await expect(page.getByRole("button", { name: /Офис/ })).toBeVisible();
  for (const width of [320, 375, 410, 540, 760, 880, 1050, 1280]) {
    await page.setViewportSize({ width, height: 820 });
    for (const selector of [
      ".mast",
      ".mast nav",
      ".device-layout",
      ".device-wizard",
    ]) {
      expect(
        await page
          .locator(selector)
          .evaluate((el) => el.scrollWidth - el.clientWidth),
        selector + " at " + width,
      ).toBeLessThanOrEqual(1);
    }
  }
});
