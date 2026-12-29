import { expect, test, type Page } from "@playwright/test";

const folder = "439225b0-888f-43ee-8c28-7a541169b40a";
const now = "2026-03-29T05:10:00.000Z";
const title = "Пример.pdf";
const location = "/#/files/" + folder + "?version=original";

async function desktop(page: Page) {
  const state = {
    peer: "online", transfer: false, mismatch: false, stale: false, supported: true,
    changed: false, owner: true, conflict: false, writes: [] as string[], outside: [] as string[],
  };
  await page.clock.setFixedTime(new Date(now));
  await page.route("**/*", route => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    if (url.origin !== "http://127.0.0.1:4173") {
      state.outside.push(url.origin);
      return route.abort();
    }
    if (request.method() !== "GET") state.writes.push(path);
    if (path === "/_desktop/preferences") return route.fulfill({ json: { theme: "dark" } });
    if (!path.startsWith("/api/")) return route.continue();
    const reply = (json: unknown) => route.fulfill({json});
    const list = (items: unknown[]) => reply({ items, total: items.length, offset: 0, limit: 100 });
    if (path === "/api/auth/me") return route.fulfill({
      headers: { "X-SCC-Desktop": "1", "X-SCC-Local-Center": "1" },
      json: { user: { id: "demo", login: "demo", role: state.owner ? "administrator" : "operator" },
        csrf_token: "fixture", expires_at: "2026-03-30T00:00:00Z" },
    });
    if (path === "/api/nodes") return list([{id: "n", display_name: "Дом", enabled: true}]);
    if (path === "/api/nodes/n/folders") return list([{ id: folder, node_id: "n",
      label: "Проекты", syncthing_folder_id: "shared", present: true, is_stale: state.stale }]);
    if (path === "/api/demo-files/target") return route.fulfill({status: 404, json: {}});
    const agents = ["Дом", "Ноутбук"].map((display_name, i) => ({
      display_name, agent_id: "a" + i, device_id: "d" + i, status: i ? state.peer : "online",
      observation_fresh: true, last_observed_at: now, folders: [{ folder_id: "shared", allow_files: true }],
      observation: { folders: [{folder_id: "shared", can_verify_files: true, can_transfer_files: state.transfer}] },
    }));
    if (path === "/api/agents") return list(agents);
    if (path.endsWith("/storage")) return reply({
      revision: 1, mode: "device_only", source_agent_id: "a0",
      members: agents.map(agent => ({ agent_id: agent.agent_id, browser_origin: "https://fixture.invalid" })),
    });
    if (path.endsWith("/control")) return reply({
      storage_revision: 1, revision: 0, minutes: null, required_device_ids: [],
    });
    if (path.endsWith("/inventory")) return reply({
      devices: agents.map(({agent_id}) => ({ agent_id, observed_at: now, status: "complete", pending: [] })),
      conflicts: state.conflict ? [title] : [],
    });
    if (path.endsWith("/history")) {
      const version = {
        id: "original", filename: title, size: 12, sha256: "1".repeat(64), source: "web",
        discovered_at: now, ended_at: null, required_evidence: "device_bytes", evidence_supported: state.supported,
        recipients: agents.map(({device_id}, i) => ({
          device_id, state: "available", observed_at: now, required: i === 1,
          content_check: { result: i && state.mismatch ? "mismatch" : "match", current: true,
            checked_at: now, verified_at: now },
        })),
      };
      return list(state.changed ? [
        { ...version, id: "second", previous_id: "original", sha256: "2".repeat(64), source: "local",
          recipients: version.recipients.map(r => ({ ...r, content_check: null })) },
        { ...version, ended_at: now },
      ] : [version]);
    }
    return list([]);
  });
  return state;
}

for (const width of [390, 1366]) {
  test("Права, свежесть независимой копии и смена версии одинакового размера · " + width, async ({page}) => {
    await page.setViewportSize({width, height: 844});
    const state = await desktop(page);
    await page.goto(location);
    const scope = page.locator(".desktop-files.file-scope");
    const checks = page.getByRole("region", {name: "Сверка этой версии"});
    const peer = checks.getByRole("listitem").filter({hasText: "Ноутбук"});
    await expect(scope).toContainText("Право передачи не подтверждено");
    await scope.locator("summary").click();
    await expect(scope).toContainText("15 МиБ");
    await expect(checks).toContainText("Сверено копий · 2");
    await expect(peer).toContainText("Содержимое совпало");
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    state.peer = "offline";
    state.transfer = true;
    await page.reload();
    await expect(scope).toContainText("доверие для операции не подтверждено");
    await expect(peer).toContainText("Ждём устройство");
    await expect(peer).toContainText("Последнее совпадение");
    await expect(checks).toContainText("Сверено копий · 1");
    await expect(page.locator("input[type=file], a[download]")).toHaveCount(0);
    state.peer = "online";
    state.mismatch = state.conflict = true;
    await page.reload();
    await expect(peer).toContainText("Обнаружено различие");
    await expect(checks).toContainText("Сверено копий · 0");
    state.mismatch = state.conflict = false;
    state.supported = false;
    await page.reload();
    await expect(peer).toContainText("Сверка недоступна");
    await expect(checks).toContainText("Сверено копий · 0");
    state.supported = true;
    state.changed = true;
    await page.reload();
    await expect(page.locator(".file-copy")).toContainText("Содержимое архивной версии недоступно");
    await page.locator(".file-row").filter({hasText: title}).click();
    await expect(checks).toContainText("Обнаружено в папке");
    await expect(peer).toContainText("Ждём сверку");
    await expect(checks).not.toContainText("Последнее совпадение");
    expect(state.writes).toEqual([]);
    expect(state.outside).toEqual([]);
  });
}

test("Устаревшая папка, отзыв регистрации и вход наблюдателя", async ({page}) => {
  const state = await desktop(page);
  state.stale = true;
  await page.goto(location);
  const checks = page.getByRole("region", {name: "Сверка этой версии"});
  await expect(checks).toContainText("Сверено копий · 0");
  state.stale = false;
  state.peer = "revoked";
  await page.reload();
  await expect(page.locator(".desktop-files.file-scope")).toContainText("Доступ отозван");
  await expect(checks).toContainText("Сверено копий · 1");
  state.owner = false;
  await page.reload();
  await expect(page.getByText("Нет доступа к этому разделу")).toBeVisible();
  await expect(page.locator(".desktop-files, input[type=file], a[download]")).toHaveCount(0);
  await page.getByRole("link", {name: "К доступным папкам"}).click();
  await expect(page.getByText("Доступные папки").first()).toBeVisible();
  await expect(page.locator(".desktop-files, input[type=file], a[download]")).toHaveCount(0);
  expect(state.writes).toEqual([]);
});
