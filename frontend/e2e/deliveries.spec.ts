import { expect, test, type Page } from "@playwright/test";
import { createHash } from "node:crypto";
import type { GatewayCatalog, StoredFile, UploadPart } from "../src/provider";
import type { FolderParticipant } from "../src/types";

const source = "6a0adab9-176d-43e8-9115-f4bd5496e133";
const other = "717abd1d-2219-4ac2-8b5a-00427aedede2";
const fileId = "0123456789abcdef";
const chunk = 512 * 1024;
const path = `/api/files/${source}`;
const csrf = "test-csrf-token";

function stored(id: string, name: string, bytes: Buffer): StoredFile {
  return {
    id, name, filename: name, size: bytes.length, type: "text/plain",
    modified: "2026-12-21T12:05:00Z",
    sha256: createHash("sha256").update(bytes).digest("hex"),
  };
}

function copy(overrides: Partial<FolderParticipant>): FolderParticipant {
  return {
    relationship: "anchor", device_id: "device-a", folder_id: source, node_id: "vps",
    display_name: "Тестовый VPS", mode: "sendreceive", present: true,
    api_status: "ok", topology_observed_at: "2026-12-21T12:05:00Z",
    observation_age_seconds: 1, is_stale: false, actual_paused: false,
    config_observed_at: null, runtime_observed_at: null, runtime_state: null,
    need_bytes: null, pull_errors: null, runtime_error_code: null,
    allowed_actions: [], files_available: true, ...overrides,
  };
}

async function setup(page: Page) {
  const catalog: GatewayCatalog = {
    topology: {
      folder_id: source, node_id: "vps", syncthing_folder_id: "team", label: "Общая",
      participants: [
        copy({}),
        copy({ relationship: "confirmed", device_id: "device-b", folder_id: other,
          node_id: "laptop", display_name: "Ноутбук", files_available: false }),
      ],
    },
    configured_peer_ids: ["device-b"],
    items: [],
  };
  const gateway = {
    catalog,
    parts: [] as UploadPart[],
    offsets: [] as number[],
    deletes: [] as string[],
    failFirstPart: false,
    changeAfterFirstPart: false,
    replaceAfterFirstRead: false,
    files: new Map<string, Buffer>(),
  };
  const uploads = new Map<string, Buffer>();
  const nodes = [
    { id: "vps", display_name: "Тестовый VPS", enabled: true },
    { id: "laptop", display_name: "Ноутбук", enabled: true },
  ];
  await page.route("**/api/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const json = (body: unknown, status = 200) => route.fulfill({ json: body, status });
    const error = (code: string, status: number) => json({ error: { code } }, status);
    if (url.pathname === "/api/auth/me")
      return json({ user: { id: "operator", login: "admin" }, csrf_token: csrf,
        expires_at: new Date(Date.now() + 3_600_000).toISOString() });
    if (url.pathname === "/api/nodes") return json({ items: nodes, total: nodes.length });
    if (url.pathname.endsWith("/folders")) {
      const node = url.pathname.split("/")[3];
      return json({ total: 1, items: [{ id: node === "vps" ? source : other, node_id: node,
        label: "Общая", present: true, syncthing_folder_id: "team" }] });
    }
    if (url.pathname.includes("/topology/")) {
      if (url.pathname.endsWith(source)) return json(catalog.topology);
      return error("folder_unavailable", 404);
    }
    if (url.pathname === "/api/demo-files/target") return error("folder_unavailable", 404);
    if (url.pathname === `/api/files/${other}`) return error("file_target_unavailable", 404);
    if (url.pathname === path) return json(catalog);
    if (url.pathname === `${path}/uploads`) {
      expect(request.headers()["x-csrf-token"]).toBe(csrf);
      const part = request.postDataJSON() as UploadPart;
      gateway.parts.push(part);
      const previous = uploads.get(part.id) ?? Buffer.alloc(0);
      expect(part.offset).toBe(previous.length);
      const bytes = Buffer.concat([previous, Buffer.from(part.data, "base64")]);
      uploads.set(part.id, bytes);
      if (gateway.changeAfterFirstPart) {
        gateway.changeAfterFirstPart = false;
        catalog.configured_peer_ids.push("new-device");
      }
      if (gateway.failFirstPart) {
        gateway.failFirstPart = false;
        return route.abort();
      }
      const file = bytes.length === part.size ? stored(part.id, part.name, bytes) : null;
      if (file) {
        expect(file.sha256).toBe(part.sha256);
        gateway.files.set(file.id, bytes);
        catalog.items.push(file);
      }
      return json({ next_offset: bytes.length, saved: file });
    }
    if (url.pathname.startsWith(`${path}/uploads/`)) {
      const id = url.pathname.split("/").at(-1)!;
      const present = uploads.get(id);
      if (request.method() === "DELETE") {
        expect(request.headers()["x-csrf-token"]).toBe(csrf);
        gateway.deletes.push(id);
        uploads.delete(id);
        return route.fulfill({ status: 204 });
      }
      if (!present) return error("upload_missing", 404);
      return json({ next_offset: present.length, saved: catalog.items.find((file) => file.id === id) ?? null });
    }
    if (url.pathname.startsWith(`${path}/`)) {
      const id = url.pathname.split("/").at(-1)!;
      const offset = Number(url.searchParams.get("offset"));
      gateway.offsets.push(offset);
      if (gateway.replaceAfterFirstRead && offset === chunk) {
        const existing = catalog.items.find((file) => file.id === id)!;
        const replacement = Buffer.alloc(existing.size, "Z");
        catalog.items = [stored(id, existing.name, replacement)];
        gateway.files.set(id, replacement);
      }
      const item = catalog.items.find((file) => file.id === id);
      if (!item || item.sha256 !== url.searchParams.get("sha256")) return error("file_changed", 409);
      const bytes = gateway.files.get(id)!;
      return json({ data: bytes.subarray(offset, offset + chunk).toString("base64") });
    }
    return json({ items: [], total: 0 });
  });
  return gateway;
}

test("Две одноимённые копии открывают разные UUID, неполный состав блокирует запись", async ({ page }) => {
  const gateway = await setup(page);
  gateway.catalog.configured_peer_ids.push("device-unknown");
  await page.goto(`/#/folders/${other}`);
  await page.getByRole("link", { name: "Каталог копии на VPS" }).click();
  await expect(page.getByText("Для этой копии файловый шлюз недоступен.")).toBeVisible();
  await expect(page.getByLabel("Файлы для загрузки")).toHaveCount(0);
  await page.goto(`/#/folders/${source}`);
  await page.getByRole("link", { name: "Каталог копии на VPS" }).click();
  await expect(page.getByText("Тестовый VPS", { exact: true })).toBeVisible();
  await expect(page.getByText("Копия на VPS", { exact: true })).toBeVisible();
  await expect(page.getByText("device-unknown", { exact: false })).toBeVisible();
  await expect(page.getByText("Загрузка заблокирована.", { exact: false })).toBeVisible();
  await expect(page.getByRole("button", { name: "Выбрать файлы" })).toBeDisabled();
  expect(gateway.parts).toHaveLength(0);
});

for (const width of [390, 1280]) {
  test(`Очередь на ширине ${width} восстанавливает позицию и сохраняет версию при обновлении`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const gateway = await setup(page);
    gateway.failFirstPart = true;
    await page.goto(`/#/files/${source}`);
    await page.getByLabel("Подтверждаю показанный состав обмена").check();
    await page.getByLabel("Файлы для загрузки").setInputFiles([
      { name: "длинный.txt", mimeType: "text/plain", buffer: Buffer.alloc(chunk + 14, "A") },
      { name: "заметка.txt", mimeType: "text/plain", buffer: Buffer.from("проверка очереди") },
    ]);
    await page.getByRole("button", { name: "Загрузить очередь" }).click();
    await expect(page.getByText("Передача остановлена", { exact: false })).toBeVisible();
    await page.getByRole("button", { name: "Продолжить" }).click();
    await expect(page.getByText("Записано на VPS", { exact: false })).toHaveCount(2);
    expect(gateway.parts.map((part) => part.offset)).toEqual([0, chunk, 0]);
    expect(gateway.parts[0].id).toBe(gateway.parts[1].id);
    expect(gateway.parts[1].id).not.toBe(gateway.parts[2].id);
    await page.getByLabel("Поиск по имени").fill("ЗАМЕТКА");
    await expect(page.getByRole("button", { name: /длинный.txt/ })).toHaveCount(0);
    await page.getByRole("button", { name: /заметка.txt/ }).click();
    await expect(page.getByRole("link", { name: "Скачать" })).toBeVisible();
    await expect(page.getByText("Нет наблюдений по получателям.")).toBeVisible();
    await page.reload();
    await expect(page.locator(".file-preview")).toHaveText("проверка очереди");
    await expect(page.getByRole("link", { name: "Скачать" })).toHaveAttribute("download", "заметка.txt");
  });
}

test("Состав перепроверяется перед публикацией, прерванную загрузку можно отменить", async ({ page }) => {
  const gateway = await setup(page);
  gateway.changeAfterFirstPart = true;
  await page.goto(`/#/files/${source}`);
  await page.getByLabel("Подтверждаю показанный состав обмена").check();
  await page.getByLabel("Файлы для загрузки").setInputFiles(
    { name: "отмена.txt", mimeType: "text/plain", buffer: Buffer.alloc(chunk + 1, "A") },
  );
  await page.getByRole("button", { name: "Загрузить очередь" }).click();
  await expect(page.getByText("Состав обмена изменился", { exact: false })).toBeVisible();
  expect(gateway.parts).toHaveLength(1);
  await page.getByRole("button", { name: "Отменить" }).click();
  await expect(page.getByText("Отменено", { exact: false })).toBeVisible();
  expect(gateway.deletes).toEqual([gateway.parts[0].id]);
  expect(gateway.catalog.items).toHaveLength(0);
});

test("Замена файла того же размера не подменяет версию между частями и после обновления", async ({ page }) => {
  const gateway = await setup(page);
  const bytes = Buffer.alloc(chunk + 10, "A");
  const original = stored(fileId, "версия.txt", bytes);
  gateway.catalog.items = [original];
  gateway.files.set(fileId, bytes);
  gateway.replaceAfterFirstRead = true;
  await page.goto(`/#/files/${source}`);
  await page.getByRole("button", { name: /версия.txt/ }).click();
  await expect(page.getByRole("alert")).toContainText("Файл изменился.");
  await expect(page.getByRole("link", { name: "Скачать" })).toHaveCount(0);
  expect(gateway.offsets.at(-2)).toBe(0);
  expect(gateway.offsets.at(-1)).toBe(chunk);
  const reads = gateway.offsets.length;
  await page.reload();
  await expect(page.getByText("Эта версия недоступна")).toBeVisible();
  await expect(page.getByRole("link", { name: "Скачать" })).toHaveCount(0);
  expect(gateway.offsets).toHaveLength(reads);
  gateway.replaceAfterFirstRead = false;
  await page.getByRole("button", { name: /версия.txt/ }).click();
  await expect(page.getByRole("link", { name: "Скачать" })).toBeVisible();
  expect(new URLSearchParams(new URL(page.url()).hash.split("?")[1]).get("sha256")).toBe(gateway.catalog.items[0].sha256);
});
