import { expect, test, type Page } from "@playwright/test";
import type { LocalInvitation, Node, DeviceAgent } from "../src/types";

const code = "AAAA-BBBB-CCCC-DDDD";
const proof = "1234 CDEF 5678 9012";
const date = "2026-12-01T10:00:00Z";
const node: Node = {
  id: "node-1", display_name: "Рабочий Mac", enabled: true, is_stale: false,
  syncthing_device_id: "DEVICE", api_status: "ok", last_checked_at: date,
  last_seen_at: date, created_at: date, updated_at: date,
};
const agent: DeviceAgent = {
  agent_id: "agent-1", node_id: "node-1", device_id: "DEVICE", display_name: "Второй",
  status: "online", fingerprint: null, expires_at: date, last_contact_at: date,
  last_observed_at: date, observation_fresh: true, error: null, observation: { folders: [] },
  folders: [{ folder_id: "reports", allow_files: false, allow_pause: false }],
};
const idle: LocalInvitation = { codes: [], expires: 0, proof: null, approved: false, unavailable: false };

async function backend(page: Page) {
  const state = {
    info: idle, failed: false, nodes: [node], agents: [] as DeviceAgent[],
    actions: [] as string[], selected: "",
  };
  await page.addInitScript(() => sessionStorage.setItem("scc-setup", "private-test-session"));
  await page.route("**/setup/lan/**", async route => {
    const req = route.request();
    expect(req.headers()["x-scc-setup"]).toBe("private-test-session");
    expect(req.url()).not.toContain("private-test-session");
    const action = new URL(req.url()).pathname.split("/").pop()!;
    if (action === "status") {
      if (state.failed) return route.abort("connectionreset");
      return route.fulfill({ json: state.info });
    }
    expect(req.headers()["x-csrf-token"]).toBe("csrf");
    state.actions.push(action);
    if (action === "invite") state.info = { ...idle, expires: 300, codes: [code] };
    if (action === "cancel") state.info = idle;
    if (action === "approve") {
      expect(req.postDataJSON()).toEqual({ proof });
      state.info = { ...state.info, approved: true };
    }
    return route.fulfill({ status: 204 });
  });
  await page.route("**/api/**", async route => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    expect(req.headers()["x-scc-setup"]).toBeUndefined();
    const list = (items: unknown[]) => route.fulfill({ json: { items, total: items.length, offset: 0, limit: 100 } });
    if (path === "/api/auth/me") return route.fulfill({ json: {
      user: { login: "owner", id: "owner" }, csrf_token: "csrf", expires_at: "2099-12-12T10:00:00Z",
    } });
    if (path === "/api/nodes") return list(state.nodes);
    if (path === "/api/agents") return list(state.agents);
    if (path === "/api/agents/agent-1/confirm") {
      expect(req.headers()["x-csrf-token"]).toBe("csrf");
      const data = req.postDataJSON();
      expect(data.fingerprint).toBe("0123456789abcdef");
      state.selected = data.node_id;
      state.agents = [{ ...agent, node_id: state.selected }];
      return route.fulfill({ json: state.agents[0] });
    }
    if (path === "/api/agents/agent-1/revoke") {
      expect(req.headers()["x-csrf-token"]).toBe("csrf");
      state.agents = [{ ...agent, status: "revoked" }];
      return route.fulfill({ json: state.agents[0] });
    }
    if (path === "/api/nodes/node-1/folders") return list([{
      node_id: node.id, id: "folder-1", syncthing_folder_id: "reports", label: "Отчёты",
      present: true, is_stale: false, actual_paused: false, runtime_state: "idle",
    }]);
    return list([]);
  });
  return state;
}

for (const width of [390, 1366]) {
  test("Код, отказ, доверие и единая карточка известного компьютера при ширине " + width, async ({ page }) => {
    const state = await backend(page);
    await page.setViewportSize({ width, height: 844 });
    await page.goto("/#/devices");
    const add = page.getByRole("button", { name: "Добавить компьютер" });
    await add.click();
    await expect(page.getByText(code)).toBeVisible();
    await expect(page.getByText(/python -m|ID регистрации/)).toHaveCount(0);
    await page.getByRole("button", { name: "Отозвать приглашение" }).click();
    await expect(page.getByText(/больше не действует/)).toBeVisible();
    await add.click();
    await expect(page.getByText(code)).toBeVisible();
    state.info = { ...idle, expires: 60, proof };
    await expect(page.locator(".local-code")).toHaveText(proof);
    await page.getByRole("button", { name: /Код совпадает/ }).click();
    await expect(page.getByText(/Ожидаем подтверждения на втором/)).toBeVisible();
    state.agents = [agent];
    state.info = idle;
    const card = page.locator(".device-row").filter({ hasText: node.display_name });
    await expect(card).toHaveCount(1);
    await expect(card.getByText("Статус получен")).toBeVisible({ timeout: 10000 });
    await expect(card.getByRole("link", { name: /Отчёты/ })).toHaveCount(1);
    await expect(card.getByText("Отключена", { exact: true })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await card.getByRole("button", { name: "Отозвать доступ службы" }).click();
    await expect(card.getByText(/Файлы останутся на дисках/)).toBeVisible();
    await card.getByRole("button", { name: "Подтвердить отзыв" }).click();
    await expect(card.getByText(/Доступ службы отозван/)).toBeVisible();
    expect(state.actions).toEqual(["invite", "cancel", "invite", "approve"]);
  });
}

test("При потере связи или истечении срока код скрыт, приглашение не создаётся повторно", async ({ page }) => {
  const state = await backend(page);
  state.info = { ...idle, expires: 10, proof };
  await page.goto("/#/devices");
  await expect(page.locator(".local-code")).toHaveText(proof);
  state.failed = true;
  await expect(page.getByText(/Приглашения недоступны/)).toBeVisible();
  await expect(page.locator(".local-code")).toHaveCount(0);
  await expect(page.getByRole("button", { name: /Код совпадает/ })).toHaveCount(0);
  state.failed = false;
  state.info = idle;
  await page.getByRole("button", { name: "Проверить ещё раз" }).click();
  await expect(page.getByText(/срок истёк/)).toBeVisible();
  expect(state.actions).toEqual([]);
});

test("Неоднозначная связь требует выбора узла с тем же Device ID", async ({ page }) => {
  const state = await backend(page);
  state.agents = [{ ...agent, node_id: undefined, requires_node_selection: true, fingerprint: "0123456789abcdef" }];
  state.nodes.push({ ...node, id: "node-2", display_name: "Второй Mac" },
    { ...node, id: "node-3", display_name: "Чужой ПК", syncthing_device_id: "OTHER" });
  await page.goto("/#/devices");
  const choose = page.getByRole("combobox", { name: "Устройство в панели" });
  const bind = page.getByRole("button", { name: "Связать с устройством" });
  await expect(bind).toBeDisabled();
  await expect(choose.getByRole("option", { name: /Чужой/ })).toHaveCount(0);
  await choose.selectOption("node-2");
  await bind.click();
  const linked = page.locator(".device-row").filter({ hasText: "Второй Mac" });
  await expect(linked.getByText("Статус получен")).toBeVisible();
  await expect(choose).toHaveCount(0);
  expect(state.selected).toBe("node-2");
});
