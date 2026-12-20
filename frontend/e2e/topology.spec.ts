import { expect, test, type Page } from "@playwright/test";
import type { Folder, FolderParticipant, Node, Rule } from "../src/types";

const now = "2027-03-27T12:00:00Z";
const uuid = (i: number) =>
  "10000000-0000-4000-8000-" + String(i).padStart(12, "0");
const folderUrl = (i: number) => "/#/folders/" + uuid(10 + i);

async function setup(page: Page) {
  await page.clock.setFixedTime(new Date(now));
  const nodes: Node[] = ["Сервер", "Ноутбук", "Архив", "Мастерская"].map(
    (display_name, i) => ({
      id: uuid(i),
      display_name,
      enabled: true,
      allow_commands: i === 0,
      syncthing_device_id: "DEVICE-" + i,
      api_status: "ok",
      last_checked_at: now,
      last_seen_at: now,
      is_stale: false,
      created_at: now,
      updated_at: now,
    }),
  );
  const rule: Rule = {
    id: uuid(30),
    folder_id: uuid(11),
    days_of_week: [7],
    start_time: "02:10",
    end_time: "02:20",
    timezone: "Europe/Berlin",
    enabled: true,
    version: 1,
    created_at: now,
    updated_at: now,
  };
  const folders: Folder[] = nodes.map((n, i) => ({
    id: uuid(10 + i),
    node_id: n.id,
    label: "Материалы курса",
    syncthing_folder_id: "scc-defense",
    present: true,
    is_stale: false,
    actual_paused: i === 0,
    config_observed_at: now,
    runtime_observed_at: now,
    runtime_state: "idle",
    need_bytes: 0,
    pull_errors: 0,
    desired_paused: i === 1 ? true : null,
    active_rule_id: i === 1 ? rule.id : null,
  }));
  const copies: FolderParticipant[] = folders.map((f, i) => ({
    node_id: f.node_id,
    folder_id: f.id,
    device_id: nodes[i].syncthing_device_id,
    display_name: nodes[i].display_name,
    mode: i === 1 ? "receiveonly" : "sendreceive",
    present: true,
    api_status: "ok",
    actual_paused: f.actual_paused,
    is_stale: false,
    topology_observed_at: now,
    observation_age_seconds: 0,
    config_observed_at: now,
    runtime_observed_at: now,
    runtime_state: "idle",
    need_bytes: i === 1 ? 2048 : 0,
    pull_errors: 0,
    runtime_error_code: null,
    allowed_actions: i === 0 ? ["resume"] : [],
    relationship: "confirmed",
    files_available: i === 0,
  }));
  const state = {
    nodes,
    folders,
    copies,
    rule,
    target: uuid(10),
    status: 200,
    history: [] as URL[],
    writes: [] as string[],
    catalogReads: 0,
    extra: [] as FolderParticipant[],
  };
  await page.route("**/api/**", (route) => {
    const req = route.request(),
      url = new URL(req.url()),
      path = url.pathname;
    const json = (body: unknown, status = 200) =>
      route.fulfill({ json: body, status });
    const list = (items: unknown[]) =>
      json({ items, total: items.length, offset: 0, limit: 100 });
    if (req.method() !== "GET") state.writes.push(path);
    if (path === "/api/auth/me")
      return json({
        user: { id: uuid(90), login: "admin" },
        csrf_token: "fixture",
        expires_at: "2027-03-27T20:00:00Z",
      });
    if (path === "/api/nodes") return list(nodes);
    if (path === "/api/rules") return list([rule]);
    if (path === "/api/demo-files/target")
      return state.target ? json({ folder_id: state.target }) : json({}, 404);
    if (path === "/api/demo-files") {
      state.catalogReads++;
      return json({ folder_id: state.target, items: [] });
    }
    if (path === "/api/executions" || path === "/api/events") {
      state.history.push(url);
      return list([]);
    }
    const folder = folders.find(
      (f) => path === "/api/nodes/" + f.node_id + "/folders",
    );
    if (folder) return list([folder]);
    const i = folders.findIndex(
      (f) => path === `/api/topology/nodes/${f.node_id}/folders/${f.id}`,
    );
    if (i < 0) return json({}, 404);
    if (state.status !== 200)
      return json({ error: { code: "service_unavailable" } }, state.status);
    return json({
      node_id: folders[i].node_id,
      folder_id: folders[i].id,
      syncthing_folder_id: folders[i].syncthing_folder_id,
      label: folders[i].label,
      participants: [
        { ...copies[i], relationship: "anchor" },
        copies[i ^ 1],
        ...state.extra,
      ],
    });
  });
  return state;
}
const table = (page: Page) =>
  page.getByRole("table", { name: "Копии на устройствах" });
const row = (page: Page, name: string) =>
  table(page).getByRole("row").filter({ hasText: name });
const files = (page: Page) => page.getByRole("link", { name: "Открыть файлы" });
const resume = (page: Page) =>
  page.getByRole("button", { name: "Возобновить", exact: true });

test("две независимые группы с одним Folder ID и история нужной копии", async ({
  page,
}) => {
  const state = await setup(page);
  await page.goto(folderUrl(0));
  await expect(table(page).locator("tbody tr")).toHaveCount(2);
  await expect(row(page, "Сервер")).toContainText("0 байт");
  const laptop = row(page, "Ноутбук");
  await expect(laptop).toContainText("Только получение");
  await expect(laptop).toContainText(/2\s048 байт/);
  // 28 марта такого окна в Берлине нет.
  await expect(laptop).toContainText(/4\s+апр/);
  await expect(laptop).toContainText("Europe/Berlin");
  await expect(
    laptop.getByRole("link", { name: "Ноутбук", exact: true }),
  ).toHaveAttribute("href", folderUrl(1).slice(1));
  await expect(files(page)).toBeVisible();
  await expect(resume(page)).toBeEnabled();
  await laptop.getByRole("link", { name: /История/ }).click();
  await expect.poll(() => state.history.length).toBeGreaterThan(0);
  expect(state.history.at(-1)?.searchParams.get("node_id")).toBe(uuid(1));
  expect(state.history.at(-1)?.searchParams.get("folder_id")).toBe(uuid(11));
  await page.getByRole("link", { name: "События Syncthing" }).click();
  await expect.poll(() => state.history.at(-1)?.pathname).toBe("/api/events");
  expect(state.history.at(-1)?.searchParams.get("node_id")).toBe(uuid(1));
  expect(state.history.at(-1)?.searchParams.get("folder_id")).toBe(uuid(11));
  await page.goto(folderUrl(2));
  await expect(table(page)).toContainText("Мастерская");
  await expect(table(page)).not.toContainText("Сервер");
  await expect(table(page)).not.toContainText("Ноутбук");
  await expect(files(page)).toHaveCount(0);
  await expect(resume(page)).toHaveCount(0);
  expect(state.writes).toEqual([]);
});

test("нет связи, папка исчезла, неизвестная очередь и незарегистрированный сосед", async ({
  page,
}) => {
  const state = await setup(page);
  Object.assign(state.copies[1], {
    relationship: "incomplete",
    api_status: "unreachable",
    is_stale: true,
    actual_paused: true,
    config_observed_at: "2027-03-20T01:02:03Z",
    runtime_state: null,
    pull_errors: null,
    need_bytes: null,
  });
  state.extra.push({
    ...state.copies[1],
    node_id: null,
    folder_id: null,
    device_id: "UNREGISTERED-PEER",
    display_name: null,
    api_status: null,
    mode: null,
    actual_paused: null,
    present: null,
    config_observed_at: null,
    topology_observed_at: null,
    runtime_observed_at: null,
  });
  await page.goto(folderUrl(0));
  const laptop = row(page, "Ноутбук");
  await expect(laptop).toContainText("Недоступен");
  await expect(laptop).toContainText("01:02:03 UTC");
  await expect(laptop).toContainText("Пауза была включена");
  await expect(laptop).toContainText("Неизвестна");
  await expect(laptop).not.toContainText("0 байт");
  await expect(row(page, "UNREGISTERED-PEER").getByRole("link")).toHaveCount(0);
  state.folders[1].present = false;
  state.copies[1].present = false;
  await page.getByRole("button", { name: "Обновить", exact: true }).click();
  await expect(laptop).toContainText("Папка отсутствует");
  await expect(
    laptop.getByRole("link", { name: "Ноутбук", exact: true }),
  ).toHaveCount(0);
  await expect(laptop.getByRole("link", { name: /История/ })).toBeVisible();
  await page.goto(folderUrl(1));
  await expect(row(page, "Ноутбук")).toContainText("Папка отсутствует");
  await expect(files(page)).toHaveCount(0);
  await expect(resume(page)).toHaveCount(0);
});

test("ошибка чтения заменяет ноль, спорная связь не открывает другую папку", async ({
  page,
}) => {
  const state = await setup(page);
  Object.assign(state.copies[0], {
    runtime_error_code: "timeout",
    need_bytes: null,
    pull_errors: null,
    runtime_state: null,
    allowed_actions: [],
    files_available: false,
  });
  state.copies[1].relationship = "ambiguous";
  await page.goto(folderUrl(0));
  await expect(row(page, "Сервер")).toContainText("Истекло время ожидания");
  await expect(row(page, "Сервер")).toContainText("Неизвестна");
  await expect(row(page, "Сервер")).not.toContainText("0 байт");
  await expect(row(page, "Ноутбук")).toContainText("Неоднозначная связь");
  await expect(
    row(page, "Ноутбук").getByRole("link", { name: "Ноутбук", exact: true }),
  ).toHaveCount(0);
  await expect(files(page)).toHaveCount(0);
  await expect(resume(page)).toHaveCount(0);
  await expect(page.locator(".facts")).not.toContainText("idle");
});

test("нет профиля файлов, нет прав на команды, смена цели", async ({
  page,
}) => {
  const state = await setup(page);
  state.target = "";
  delete state.nodes[0].allow_commands;
  await page.goto(folderUrl(0));
  await expect(table(page)).toBeVisible();
  await expect(files(page)).toHaveCount(0);
  await expect(page.locator('nav a[href="#/files"]')).toHaveCount(0);
  await expect(resume(page)).toHaveCount(0);
  state.target = uuid(10);
  await page.reload();
  await expect(files(page)).toBeVisible();
  state.target = uuid(12);
  await files(page).click();
  await expect(page.getByText("Файлы этой копии недоступны")).toBeVisible();
  await expect(page.locator('input[type="file"]')).toHaveCount(0);
  expect(state.catalogReads).toBe(0);
});

test("ошибка топологии, повторная загрузка, потеря сеанса", async ({
  page,
}) => {
  const state = await setup(page);
  state.status = 503;
  await page.goto(folderUrl(0));
  await expect(page.getByRole("alert")).toBeVisible();
  await expect(resume(page)).toHaveCount(0);
  state.status = 200;
  await page.getByRole("button", { name: "Перечитать данные" }).click();
  await expect(table(page)).toBeVisible();
  state.status = 401;
  await page.getByRole("button", { name: "Обновить", exact: true }).click();
  await expect(page.getByLabel("Логин")).toBeVisible();
  await expect(table(page)).toHaveCount(0);
});

test("строки, длинные имена и Device ID помещаются на узком экране", async ({
  page,
}) => {
  const state = await setup(page);
  state.copies[1].display_name = "ОченьДлинноеИмя".repeat(4);
  state.extra.push({
    ...state.copies[1],
    device_id: "A".repeat(63),
    node_id: null,
    folder_id: null,
    display_name: null,
    relationship: "incomplete",
    is_stale: true,
  });
  await page.goto(folderUrl(0));
  for (const width of [1366, 1024, 810, 390, 320]) {
    await page.setViewportSize({ width, height: 900 });
    await expect(table(page)).toBeVisible();
    expect(
      await table(page).evaluate((t) =>
        [...t.querySelectorAll("tbody td, tbody th")].every(
          (c) =>
            c.scrollWidth <= c.clientWidth + 1 &&
            c.getBoundingClientRect().right <= innerWidth,
        ),
      ),
    ).toBe(true);
  }
});

test("подтверждённая копия открывается по своему UUID, файлы остаются у исходной", async ({
  page,
}) => {
  const state = await setup(page);
  await page.goto(folderUrl(0));
  await row(page, "Ноутбук")
    .getByRole("link", { name: "Ноутбук", exact: true })
    .click();
  await expect(page).toHaveURL(new RegExp("/folders/" + uuid(11) + "$"));
  await expect(row(page, "Ноутбук")).toContainText("Выбранная копия");
  await expect(files(page)).toHaveCount(0);
  await expect(resume(page)).toHaveCount(0);
  await row(page, "Сервер")
    .getByRole("link", { name: "Сервер", exact: true })
    .click();
  await files(page).click();
  await expect(
    page.getByRole("button", { name: "Выбрать файл" }),
  ).toBeEnabled();
  expect(state.catalogReads).toBeGreaterThan(0);
  expect(state.writes).toEqual([]);
});

test("запоздалая проверка цели не меняет каталог при повторе чтения", async ({
  page,
}) => {
  const state = await setup(page);
  const target = "**/api/demo-files/target";
  const previous = Promise.withResolvers<void>();
  await page.route(
    target,
    async (route) => {
      await previous.promise;
      await route.fulfill({ json: { folder_id: uuid(12) } });
    },
    { times: 1 },
  );
  await page.route("**/api/demo-files", (route) =>
    route.fulfill({
      status: 503,
      json: { error: { code: "service_unavailable" } },
    }),
  );

  // Hold the menu probe while the folder link verifies its own target.
  const started = page.waitForRequest(target);
  await page.goto(folderUrl(2));
  await started;
  const path = "/#/files?folder_id=" + uuid(10);
  await page.goto(path);
  const retry = page.getByRole("button", { name: "Перечитать данные" });
  const alert = page.getByRole("alert");
  await expect(alert).toContainText("Сервер временно недоступен");
  await page.unroute("**/api/demo-files");

  const late = page.waitForResponse(target);
  previous.resolve();
  await (await late).finished();
  state.target = uuid(12);
  await retry.click();
  await expect(alert).toContainText("Изменилась папка файлов");
  await expect(page).toHaveURL(path);
  const picker = page.getByRole("button", { name: "Выбрать файл" });
  await expect(picker).toBeDisabled();

  state.target = uuid(10);
  await retry.click();
  await expect(picker).toBeEnabled();
  expect(state.catalogReads).toBe(2);
});
