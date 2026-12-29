import { expect, test, type Page } from "@playwright/test";
import type { DirectControlRule, StorageChange } from "../src/types";

const ids = ["80a7a5e8-f0a5-4037-a1b0-cf99c5a5a171", "80a7a5e8-f0a5-4037-a1b0-cf99c5a5b282"];
const names = ["Ноутбук", "Домашний Mac"];
const now = "2026-03-29T00:45:00.000Z";
const deadline = "2026-03-29T01:45:00.000Z";
const devices = names.map((display_name, i) => ({
  agent_id: "agent-" + i, device_id: "device-" + i, display_name, status: "online",
  last_observed_at: now, observation_fresh: true,
  folders: [{ folder_id: "shared", allow_files: true }],
  observation: { folders: [{ folder_id: "shared", can_verify_files: true, can_transfer_files: false }] },
}));

async function backend(page: Page) {
  await page.clock.setFixedTime(new Date(now));
  const state = {
    online: true, conflict: false, replaced: false, missing: false, edits: 0, reject: false,
    rule: { revision: 0, storage_revision: 1, minutes: null, required_device_ids: [] } as DirectControlRule,
    change: undefined as StorageChange | undefined,
    ledger: "" as "" | "edited" | "legacy" | "empty" | "invalid",
  };
  await page.route("**/api/**", async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    const respond = (json: unknown, status = 200) => route.fulfill({ json, status });
    const list = (items: unknown[]) => respond({ items, total: items.length, limit: 100, offset: 0 });
    if (path === "/api/auth/me") return respond({
      user: { id: "admin", login: "admin", role: "administrator" },
      csrf_token: "scc-csrf", expires_at: "2026-03-29T04:00:00Z",
    });
    if (path === "/api/nodes") return list(names.map((display_name, index) =>
      ({ display_name, id: "node-" + index, enabled: true, syncthing_device_id: "machine-" + index })));
    if (path.endsWith("/folders")) {
      const index = path.includes("node-1") ? 1 : 0;
      return list([{ id: ids[index], node_id: "node-" + index, syncthing_folder_id: "shared",
        label: "Обмен", present: true, actual_paused: false, is_stale: false }]);
    }
    if (path === "/api/demo-files/target") return respond({}, 404);
    if (path === "/api/agents") return list(devices.map((agent, index) =>
      !state.online && index ? { ...agent, status: "offline" } : agent));
    if (!path.startsWith("/api/direct-files/")) return list([]);
    const index = path.includes(ids[1]) ? 1 : 0;
    if (path.endsWith("/storage")) {
      if (req.method() === "PUT") state.change = req.postDataJSON();
      return respond({
        mode: "device_only", revision: state.change ? 2 : 1, server_copy_configured: false,
        must_detach_server_copy: false, source_agent_id: devices[0].agent_id,
        members: devices.map(({ agent_id }) => ({ agent_id, browser_origin: null })),
      });
    }
    if (path.endsWith("/control")) {
      if (req.method() === "PUT") {
        expect(index).toBe(1);
        expect(req.headers()["x-csrf-token"]).toBe("scc-csrf");
        state.edits++;
        if (state.reject) return respond({ error: { code: "delivery_rule_changed" } }, 409);
        state.rule = { ...req.postDataJSON(), revision: state.rule.revision + 1 };
      }
      return respond(state.rule);
    }
    if (path.endsWith("/inventory")) return state.missing ? respond({}, 503) : respond({
      devices: devices.map(({ agent_id }) => ({ agent_id, status: "complete", observed_at: now, pending: [] })),
      conflicts: state.conflict ? ["photo.jpg"] : [],
    });
    if (path.endsWith("/history")) {
      const version = {
        id: "original-" + index, source: index ? "local" : "web",
        filename: index ? "photo.jpg" : "web.txt", sha256: "1".repeat(64), size: 12, previous_id: null,
        discovered_at: "2026-03-28T22:45:00Z", ended_at: null,
        deadline_at: "2026-03-28T23:45:00Z", deadline_missed: true,
        required_evidence: "device_bytes", evidence_supported: true,
        recipients: devices.map(({ device_id }, i) => ({
          device_id, state: "available", observed_at: now, required: i === 1,
          confirmed_at: null, evidence: null,
          content_check: { result: "match", current: true, checked_at: now, verified_at: now },
        })),
      };
      if (state.ledger) {
        const legacy = state.ledger === "legacy";
        const initial = {
          revision: 1, origin: legacy ? "legacy" : "rule",
          recorded_at: legacy ? null : version.discovered_at, rule_revision: legacy ? null : 3,
          author_id: legacy ? null : "admin", deadline_at: version.deadline_at,
          required_evidence: "device_bytes", required_device_ids: ["device-1"],
        };
        const revised = { ...initial, revision: 2, recorded_at: now, origin: "manual", author_id: ids[1],
          deadline_at: deadline, required_device_ids: ["device-0"], rule_revision: null };
        const audit = {
          ...version, deadline_missed: false, deadline_at: deadline, history_complete: !legacy,
          recipients: version.recipients.map((item, i) => ({ ...item, required: i === 0 })),
          original_result: { deadline_at: initial.deadline_at, revision: 1, status: legacy ? "unknown" : "missed" },
          policy_revisions: [initial, revised],
        };
        const summary = state.ledger === "empty" ?
          { due: 0, met: 0, missed: 0, unknown: 0, on_time_ratio: null } :
          { due: 5, met: 2, missed: 2, unknown: 1, on_time_ratio: state.ledger === "invalid" ? 1 : 0.4 };
        const items = state.ledger === "empty" ? [] : [audit];
        return respond({ items, limit: 100, offset: 0, total: items.length ? 6 : 0, summary });
      }
      return list(state.replaced ? [
        { ...version, id: "replacement", sha256: "2".repeat(64), previous_id: version.id,
          recipients: version.recipients.map((item) => ({ ...item, content_check: null })) },
        { ...version, ended_at: now },
      ] : [version]);
    }
    return list([]);
  });
  return state;
}

test.use({ timezoneId: "Europe/Berlin" });

for (const width of [390, 1366]) {
  test("Копии, сверка и местное время при переводе часов · " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const state = await backend(page);
    await page.goto("/#/overview");
    const overview = page.locator(".copy-overview");
    await expect(overview.getByText(/Запись из панели/)).toBeVisible();
    await overview.getByLabel("Папка и компьютер").selectOption(ids[1]);
    await expect(overview.getByText(/Из папки/)).toBeVisible();
    await expect(overview.getByText("Сверено копий · 2")).toBeVisible();
    await expect(overview.getByText(/Срок пропущен/)).toBeVisible();
    await expect(overview.getByText(/есть независимая копия/)).toBeVisible();
    await expect(overview.getByText("web.txt")).toHaveCount(0);
    await overview.getByRole("link", { name: "photo.jpg" }).click();
    await expect(page).toHaveURL(new RegExp(ids[1] + "[?]version=original-1"));
    await expect(page.getByText(/Веб-загрузка отключена/)).toBeVisible();
    await expect(page.getByText("Срок пропущен.")).toBeVisible();
    await expect(page.getByLabel("Скачать с устройства")).toHaveCount(0);
    const rule = page.locator(".copy-rule");
    await rule.locator("summary").click();
    await rule.getByRole("checkbox", { name: /Домашний Mac/ }).check();
    await expect(rule.getByText(/Europe\/Berlin.*03:45/)).toBeVisible();
    await rule.getByRole("button", { name: "Сохранить для новых файлов" }).click();
    await expect(rule.getByText(/Правило сохранено/)).toBeVisible();
    expect(state.rule).toEqual({ revision: 1, storage_revision: 1, minutes: 60, required_device_ids: ["device-1"] });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    state.online = false;
    await page.reload();
    const detail = page.locator(".file-copy .copy-readiness");
    await expect(detail.getByText(/Домашний Mac · нет связи/)).toBeVisible();
    await expect(detail.getByText(/Осталась одна/)).toBeVisible();
    await rule.locator("summary").click();
    await expect(rule.getByRole("checkbox", { name: /Домашний Mac/ })).toBeChecked();
    state.reject = true;
    await rule.getByRole("button", { name: "Сутки" }).click();
    await rule.getByRole("button", { name: "Сохранить для новых файлов" }).click();
    await expect(rule.getByText(/Правило уже изменилось/)).toBeVisible();
    expect(state.edits).toBe(2);
    state.online = true;
    state.missing = true;
    await page.reload();
    await expect(detail.getByText(/недостаточно/)).toBeVisible();
    await expect(detail.getByText("Сверено копий · 0")).toBeVisible();
    state.missing = false;
    state.conflict = true;
    await page.reload();
    await expect(detail.getByText(/копии различаются/)).toBeVisible();
    await expect(detail.getByText(/есть независимая копия/)).toHaveCount(0);
    state.conflict = false;
    await page.clock.setFixedTime(new Date(deadline));
    await page.reload();
    await expect(detail.getByText(/нет свежих данных службы/)).toBeVisible();
    state.replaced = true;
    await page.reload();
    await expect(page.getByText("Содержимое архивной версии недоступно.")).toBeVisible();
    await page.getByRole("button", { name: /photo.jpg/ }).click();
    await expect(detail.getByText("Сверено копий · 0")).toBeVisible();
    await expect(page).toHaveURL(/version=replacement/);
  });
}

test("Настроить контроль без веб-адреса", async ({ page }) => {
  const state = await backend(page);
  await page.goto("/#/folders/" + ids[0]);
  await page.getByRole("button", { name: "Настроить хранение" }).click();
  await expect(page.getByText(/Контроль без веб-загрузки/)).toBeVisible();
  await page.getByRole("checkbox", { name: /Подтверждаю место хранения/ }).check();
  await page.getByRole("button", { name: "Сохранить настройки хранения" }).click();
  await expect.poll(() => state.change?.source_agent_id).toBe(devices[0].agent_id);
  expect(state.change?.members).toEqual(devices.map(({ agent_id }) => ({ agent_id, browser_origin: null })));
});

for (const width of [390, 1366]) {
  test("Перенос срока сохраняет исходный пропуск и автора · " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const state = await backend(page);
    state.ledger = "edited";
    await page.goto("/#/files/" + ids[1] + "?version=original-1");
    const report = page.getByRole("region", { name: "Сводка по первоначальным срокам" });
    await expect(report).toContainText("Вовремя · 2 из 5");
    await expect(report).toContainText(/40\s*%/);
    await expect(report).toContainText("Пропущено · 2 / Нет данных · 1");
    await expect(page.locator(".deadline-outcome")).toContainText("Первоначальный срок пропущен");
    await expect(page.locator(".deadline-outcome time")).toContainText("00:45");
    await expect(page.locator(".delivery-meta time")).toContainText("03:45");
    await expect(page.locator(".file-copy .copy-readiness")).toContainText("Сверено копий · 2");
    const log = page.locator(".deadline-log");
    await log.locator("summary").click();
    await expect(log.locator("li").first()).toContainText("Вручную");
    await expect(log.locator("li").first()).toContainText("Ноутбук");
    await expect(log.locator("li").first()).toContainText(ids[1]);
    await expect(log.locator("li").last()).toContainText("Правило папки №3");
    await expect(log.locator("li").last()).toContainText("admin (вы)");
    await expect(log.locator("li").last()).toContainText("Домашний Mac");
    for (const component of [report, log]) {
      expect(await component.evaluate((el) => el.scrollWidth <= el.clientWidth &&
        document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    }
    state.ledger = "legacy";
    await page.reload();
    await expect(page.getByText(/История неполная/)).toBeVisible();
    await expect(page.locator(".deadline-outcome")).toContainText("Исходный результат неизвестен");
    state.ledger = "invalid";
    await page.reload();
    await expect(report).toContainText("Не удалось проверить сводку");
    await expect(report).not.toContainText("%");
    state.ledger = "empty";
    await page.reload();
    await expect(report).toContainText("Пока нет заданий с наступившим сроком");
    await expect(report).not.toContainText("%");
  });
}
