import { createHash } from "node:crypto";
import { expect, test, type Page } from "@playwright/test";
import type { DeliveryVersion, DeviceAgent, Folder, StorageChange, StorageSettings } from "../src/types";

const folder: Folder = {
  id: "80a7a5e8-f0a5-4037-a1b0-cf99c5a5a171", node_id: "vps",
  syncthing_folder_id: "shared", label: "Обмен", present: true, actual_paused: false,
  config_observed_at: null, runtime_state: null, runtime_observed_at: null,
  need_bytes: null, pull_errors: null, desired_paused: null, active_rule_id: null, is_stale: false,
};
const origin = "https://127.0.0.1:9449";
const path = `/api/direct-files/${folder.id}`;
const bytes = Buffer.from("B17 published bytes");
const sha256 = createHash("sha256").update(bytes).digest("hex");
const first = "281c089c-8f32-4bd0-9e03-8c3ad29cf534";
const second = "59ea5d88-4288-4620-93cd-31b7b568962c";

async function backend(page: Page, desktop = false, observer = false) {
  if (desktop) await page.route("**/_desktop/preferences", route => route.fulfill({ json: {} }));
  const timestamp = new Date().toISOString();
  const expires = new Date(Date.now() + 600_000).toISOString();
  const source: DeviceAgent = {
    agent_id: "agent-a", device_id: "device-a", display_name: "Локальный Mac",
    status: "online", fingerprint: null, expires_at: expires, folders: [
      { folder_id: "shared", allow_files: true, allow_pause: false },
    ], observation: { folders: [{ folder_id: "shared", can_verify_files: true, can_transfer_files: true }] },
    observation_fresh: true, last_contact_at: timestamp, last_observed_at: timestamp, error: null,
  };
  const server: StorageSettings = {
    mode: "server_copy", revision: 0, server_copy_configured: true,
    must_detach_server_copy: true, source_agent_id: null, members: [],
  };
  const state = {
    storage: server,
    changes: [] as StorageChange[],
    versions: [] as DeliveryVersion[],
    peers: [] as DeviceAgent[],
    serverRequests: 0, wrongDevice: true, put: 0, tickets: 0, source,
  };
  function version(id: string, extra?: Partial<DeliveryVersion>): DeliveryVersion {
    return {
      id, filename: id === first ? "original.txt" : "updated.txt", size: bytes.length, sha256,
      previous_id: null, ended_at: null, source: "web", discovered_at: timestamp,
      deadline_at: null, deadline_missed: false, required_evidence: "device_bytes", evidence_supported: true,
      recipients: [{
        device_id: source.device_id, required: true, state: "available", observed_at: timestamp,
        confirmed_at: null, evidence: null,
        content_check: { result: "match", current: true, checked_at: timestamp, verified_at: timestamp },
      }], ...extra,
    };
  }
  await page.route(`${origin}/scc-file/v1`, async (route) => {
    const req = route.request();
    const method = req.method();
    const headers = {
      "Access-Control-Allow-Origin": "http://127.0.0.1:4173",
      "Access-Control-Allow-Headers": "authorization",
      "Access-Control-Allow-Methods": "HEAD, GET, PUT, OPTIONS",
      "Access-Control-Expose-Headers": "X-SCC-Device",
      "X-SCC-Device": state.wrongDevice ? "different-device" : source.device_id,
    };
    if (method === "HEAD" || method === "OPTIONS") {
      expect(req.headers().authorization).toBeUndefined();
      return route.fulfill({ status: 200, headers });
    }
    expect(req.headers().authorization).toBe("Bearer direct-ticket");
    expect(req.headers().cookie).toBeUndefined();
    expect(req.headers()["x-csrf-token"]).toBeUndefined();
    if (method === "PUT") {
      state.put++;
      expect(req.postDataBuffer()).toEqual(bytes);
      if (state.put === 1) return route.abort();
      state.versions = [
        version(second, { previous_id: first }),
        version(first, { ended_at: timestamp }),
      ];
      return route.fulfill({ status: 204, headers });
    }
    return route.fulfill({ status: 200, headers, body: bytes });
  });

  await page.route("**/api/**", async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const respond = (json: unknown, status = 200) => route.fulfill({ json, status });
    const list = (items: unknown[]) => respond({ items, total: items.length, limit: 100, offset: 0 });
    if (url.pathname === "/api/auth/me") return route.fulfill({
      headers: desktop ? { "X-SCC-Local-Center": "1", "X-SCC-Desktop": "1" } : {},
      json: {
        user: { id: "admin", login: "admin", role: observer ? "operator" : "administrator" },
        csrf_token: "scc-csrf", expires_at: expires,
      },
    });
    if (url.pathname === "/api/nodes") return list([{
      id: "vps", display_name: "Тестовый VPS", enabled: true, syncthing_device_id: "server",
    }]);
    if (url.pathname === "/api/nodes/vps/folders") return list([folder]);
    if (url.pathname === "/api/demo-files/target") return respond({}, 404);
    if (url.pathname === "/api/agents") return list([
      source, ...state.peers,
      { ...source, agent_id: "other-folder", display_name: "Чужая папка",
        folders: [{ folder_id: "other", allow_files: true, allow_pause: false }] },
    ]);
    if (url.pathname === path + "/storage" && req.method() === "GET") return respond(state.storage);
    if (url.pathname === path + "/storage" && req.method() === "PUT") {
      expect(req.headers()["x-csrf-token"]).toBe("scc-csrf");
      const change = req.postDataJSON() as StorageChange;
      expect(change.expected_revision).toBe(state.storage.revision);
      state.changes.push(change);
      state.storage = { ...server, ...change, revision: state.storage.revision + 1 };
      return respond(state.storage);
    }
    if (url.pathname === path + "/history") return list(state.versions);
    if (url.pathname === "/api/deliveries/" + folder.id)
      return state.storage.revision < 2 ? list([]) : respond({ error: { code: "delivery_unavailable" } }, 404);
    if (url.pathname === "/api/files/" + folder.id) {
      state.serverRequests++;
      return respond({ items: [], configured_peer_ids: [], topology: {
        label: folder.label, folder_id: folder.id, node_id: folder.node_id,
        syncthing_folder_id: folder.syncthing_folder_id, participants: [],
      } });
    }
    if (url.pathname === path + "/uploads" || url.pathname === path + `/versions/${second}/download/${source.device_id}`) {
      expect(req.headers()["x-csrf-token"]).toBe("scc-csrf");
      const upload = url.pathname.endsWith("/uploads");
      if (upload) {
        expect(req.postDataJSON()).toEqual({ name: "updated.txt", size: bytes.length, sha256 });
        state.tickets++;
      }
      return respond({
        device_id: source.device_id, browser_origin: origin, method: upload ? "PUT" : "GET",
        version_id: second, expires_at: expires, ticket: "direct-ticket",
      });
    }
    return list([]);
  });
  return { state, version };
}

for (const width of [390, 1280]) {
  test(`Режимы хранения и подтверждения версий на ширине ${width}`, async ({ page, context }) => {
    test.setTimeout(60_000);
    await page.setViewportSize({ width, height: 900 });
    await context.grantPermissions(["local-network-access"], { origin: "http://127.0.0.1:4173" });
    const { state, version } = await backend(page);
    await page.goto(`/#/folders/${folder.id}`);

    await page.getByRole("link", { name: "Каталог копии на VPS" }).click();
    await expect(page.getByRole("heading", { name: /Файлы на VPS/ })).toBeVisible();
    await page.getByRole("link", { name: "Обмен" }).click();
    await page.getByRole("button", { name: "Настроить хранение" }).click();
    await page.getByLabel("Режим хранения").selectOption("device_only");
    await expect(page.getByText(/удалите папку из конфигурации Syncthing на VPS/)).toBeVisible();
    await expect(page.getByText("Чужая папка", { exact: false })).toHaveCount(0);
    await page.getByRole("checkbox", { name: /Локальный Mac/ }).check();
    await page.getByLabel("Адрес службы для браузера · Локальный Mac").fill(origin);
    await page.getByRole("button", { name: "Проверить доступ из браузера" }).click();
    await expect(page.getByText(/Браузер не видит службу/)).toBeVisible();
    await expect(page.getByRole("button", { name: "Сохранить настройки хранения" })).toBeDisabled();
    state.wrongDevice = false;
    await page.getByRole("button", { name: "Проверить доступ из браузера" }).click();
    await expect(page.getByRole("option", { name: "Локальный Mac" })).toBeAttached();
    await page.getByLabel("Источник загрузки").selectOption("agent-a");
    await page.getByRole("checkbox", { name: "Подтверждаю место хранения и показанный состав обмена" }).check();
    await page.getByRole("button", { name: "Сохранить настройки хранения" }).click();
    await expect(page.getByRole("link", { name: "Файлы на устройствах" })).toBeVisible();
    expect(state.changes[0]).toEqual({
      mode: "device_only", expected_revision: 0, confirm: true, source_agent_id: "agent-a",
      members: [{ agent_id: "agent-a", browser_origin: origin }],
    });
    state.versions = [version(first)];
    const serverRequests = state.serverRequests;
    await page.getByRole("link", { name: "Файлы на устройствах" }).click();
    await expect(page.getByText(/На телефоне без локальной службы/)).toBeVisible();
    await page.getByRole("button", { name: /original.txt/ }).click();
    await expect(page.getByText("SHA-256 совпал · актуально", { exact: true })).toBeVisible();
    await expect(page.getByText("Наблюдение Syncthing для этой версии отсутствует.", { exact: true })).toBeVisible();

    await page.getByRole("button", { name: "Проверить связь с источником" }).click();
    await expect(page.getByRole("button", { name: "Выбрать файл для прямой загрузки" })).toBeEnabled();
    await page.getByLabel("Файл для прямой загрузки").setInputFiles({ name: "updated.txt", mimeType: "text/plain", buffer: bytes });
    await page.getByRole("button", { name: "Повторить отправку" }).click();
    await expect(page.getByRole("heading", { name: "updated.txt", exact: true })).toBeVisible();
    expect(state.put).toBe(2);
    expect(state.tickets).toBe(1);
    expect(state.serverRequests).toBe(serverRequests);

    await page.getByLabel("Скачать с устройства").selectOption(state.source.device_id);
    const downloaded = page.waitForEvent("download");
    await page.getByRole("button", { name: "Скачать напрямую" }).click();
    expect((await downloaded).suggestedFilename()).toBe("updated.txt");

    await page.getByRole("button", { name: "Предыдущая версия" }).click();
    await expect(page.getByRole("heading", { name: "original.txt", exact: true })).toBeVisible();
    await expect(page.getByText("Содержимое архивной версии недоступно.")).toBeVisible();
    await expect(page.getByText("SHA-256 совпал ранее · историческая сверка")).toBeVisible();
    await expect(page.getByText("SHA-256 совпал · актуально", { exact: true })).toHaveCount(0);

    const receipt = state.versions[0].recipients[0];
    receipt.state = "offline";
    receipt.content_check!.current = false;
    state.source.status = "offline";
    state.source.observation_fresh = false;
    await page.reload();
    await page.getByRole("button", { name: /updated.txt/ }).click();
    await expect(page.getByText("SHA-256 совпал ранее · историческая сверка")).toBeVisible();
    await expect(page.getByRole("button", { name: "Скачать напрямую" })).toHaveCount(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width + 1);

    await page.getByRole("link", { name: "Обмен" }).click();
    await page.getByRole("button", { name: "Настроить хранение" }).click();
    await page.getByLabel("Режим хранения").selectOption("server_copy");
    await page.getByRole("checkbox", { name: "Подтверждаю место хранения и показанный состав обмена" }).check();
    await page.getByRole("button", { name: "Сохранить настройки хранения" }).click();
    await expect(page.getByRole("link", { name: "Каталог копии на VPS" })).toBeVisible();
    expect(state.changes[1]).toEqual({
      mode: "server_copy", expected_revision: 1, confirm: true, source_agent_id: null, members: [],
    });
    await page.goto(`/#/files/${folder.id}?version=${first}&archive=1`);
    await expect(page.getByText("История VPS сейчас недоступна.")).toBeVisible();
    await expect(page.getByText("Содержимое архивной версии недоступно.")).toBeVisible();
    await expect(page.getByText("SHA-256 совпал ранее · историческая сверка")).toBeVisible();
  });
}

test("В приложении достаточно выбрать компьютер без адреса службы", async ({ page }) => {
  const { state } = await backend(page, true);
  state.storage = { ...state.storage, mode: "server_copy", server_copy_configured: false, must_detach_server_copy: false };
  await page.setViewportSize({ width: 390, height: 900 });
  await page.goto(`/#/folders/${folder.id}`);
  await page.getByRole("button", { name: "Настроить хранение" }).click();
  await page.getByRole("checkbox", { name: /Локальный Mac/ }).check();
  await expect(page.getByText("Участники сверки пока не выбраны.")).toBeVisible();
  await expect(page.locator(".storage-panel")).not.toContainText("VPS");
  await expect(page.getByRole("textbox", { name: /Адрес службы/ })).toHaveCount(0);
  await expect(page.getByText(/адреса браузера|проверьте доступ из браузера/i)).toHaveCount(0);
  await expect(page.getByText(/Источник для сверки · Локальный Mac/)).toBeVisible();
  await page.getByRole("checkbox", { name: /Подтверждаю место/ }).check();
  await page.getByRole("button", { name: "Сохранить настройки хранения" }).click();
  await expect(page.getByRole("button", { name: "Сохранить настройки хранения" })).toHaveCount(0);
  expect(state.changes).toEqual([{
    mode: "device_only", expected_revision: 0, confirm: true, source_agent_id: "agent-a",
    members: [{ agent_id: "agent-a", browser_origin: null }],
  }]);
  await page.getByRole("link", { name: /Имя и значок/ }).click();
  await expect(page.getByText(/Настройки действуют в этом браузере/)).toHaveCount(0);
  await expect(page.getByText(/Оформление меняется только в этой панели/)).toBeVisible();
});

test("Настроенную веб-передачу приложение не перезаписывает", async ({ page }) => {
  const { state } = await backend(page, true);
  state.storage = { ...state.storage, mode: "device_only", source_agent_id: "agent-a",
    members: [{ agent_id: "agent-a", browser_origin: origin }] };
  await page.goto(`/#/folders/${folder.id}`);
  await expect(page.getByText(/уже настроена передача через веб-панель/)).toBeVisible();
  await expect(page.getByRole("button", { name: "Настроить хранение" })).toHaveCount(0);
  expect(state.changes).toEqual([]);
});

test("В приложении устаревшие сведения о службе не дают подтвердить обмен", async ({ page }) => {
  const { state } = await backend(page, true);
  state.source.observation_fresh = false;
  await page.goto(`/#/folders/${folder.id}`);
  await page.getByRole("button", { name: "Настроить хранение" }).click();
  await page.getByLabel("Режим хранения").selectOption("device_only");
  await page.getByRole("checkbox", { name: /Локальный Mac/ }).check();
  await expect(page.getByRole("checkbox", { name: /Подтверждаю место/ })).toBeDisabled();
  await expect(page.getByRole("button", { name: "Сохранить настройки хранения" })).toBeDisabled();
  expect(state.changes).toEqual([]);
});

test("Наблюдатель с прямой ссылкой не меняет хранение", async ({ page }) => {
  const { state } = await backend(page, true, true);
  await page.goto(`/#/folders/${folder.id}`);
  await expect(page.getByRole("button", { name: "Выйти", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Настроить хранение" })).toHaveCount(0);
  expect(state.changes).toEqual([]);
});

test("Доступный участник не подменяет источник с устаревшей сверкой", async ({ page }) => {
  const { state } = await backend(page, true);
  state.peers.push({ ...state.source, agent_id: "agent-b", device_id: "device-b", display_name: "Другой ПК" });
  state.source.observation_fresh = false;
  state.storage = { ...state.storage, mode: "device_only", source_agent_id: "agent-a",
    server_copy_configured: false, must_detach_server_copy: false,
    members: ["agent-a", "agent-b"].map(agent_id => ({ agent_id, browser_origin: null })) };
  await page.goto(`/#/folders/${folder.id}`);
  await page.getByRole("button", { name: "Настроить хранение" }).click();
  await expect(page.getByRole("checkbox", { name: /Другой ПК/ })).toBeChecked();
  await expect(page.getByText(/Ждём свежих сведений от выбранного источника/)).toBeVisible();
  await expect(page.getByRole("checkbox", { name: /Подтверждаю место/ })).toBeDisabled();
  await expect(page.getByRole("button", { name: "Сохранить настройки хранения" })).toBeDisabled();
  expect(state.changes).toEqual([]);
});
