import { expect, test, type Page } from "@playwright/test";

const folder = "439225b0-888f-43ee-8c28-7a541169b40a";
const now = "2026-03-29T05:10:00.000Z";
const title = "Пример.pdf";
const location = "/#/files/" + folder + "?version=original";

async function desktop(page: Page) {
  const state = {
    peer: "online", transfer: false, mismatch: false, stale: false, supported: true,
    changed: false, owner: true, conflict: false, writes: [] as string[], outside: [] as string[],
    selection: "normal", saved: false, loseReply: false, reads: 0, progress: "observed",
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
    if (path === "/_desktop/peer/status") return route.fulfill({ json: null });
    if (path === "/_desktop/import/status") state.reads++;
    else if (request.method() !== "GET") state.writes.push(path);
    if (path.startsWith("/_desktop/import/")) {
      expect(request.method()).toBe("POST");
      expect(request.headers()["x-csrf-token"]).toBe("fixture");
      expect(request.headers()["x-scc-setup"]).toBe("desktop-v1");
      const body = request.postDataJSON();
      const target = {copy: folder, directory: "Проекты", local_device: "d0", peer_device: "d1", ignore_rules: true};
      const file = {...target, id: "a".repeat(32), filename: title, size: 12, sha256: "1".repeat(64)};
      const receipt = {...file, state: "published", verified: false, observation: "pending"};
      if (path.endsWith("/status")) {
        expect(body).toEqual({copy: folder});
        const progress = state.changed ? {local: "changed", observation: "unavailable", independent: false} :
          { local: "current", observation: state.progress, independent: state.progress === "observed",
            ...(state.progress === "observed" ? {version: "original"} : {}) };
        return route.fulfill({ json: {...target, state: "available", last: state.saved ? receipt : null,
          progress: state.saved ? progress : null} });
      }
      if (path.endsWith("/pick")) {
        expect(body).toEqual({copy: folder});
        if (state.selection === "conflict") return route.fulfill({status: 409, json: {detail: "file_exists"}});
        if (state.selection === "cancel") return route.fulfill({json: {state: "cancelled"}});
        return route.fulfill({json: {...file, state: "selected", expires_in: 120,
          peer_device: state.selection === "wrong" ? "another" : file.peer_device}});
      }
      if (path.endsWith("/cancel")) {
        expect(body).toEqual({copy: folder, id: file.id});
        return route.fulfill({json: {state: "cancelled"}});
      }
      expect(path).toBe("/_desktop/import/publish");
      expect(body).toEqual({copy: folder, id: file.id, confirm_write: true});
      state.saved = true;
      if (state.loseReply) return route.abort();
      return route.fulfill({json: receipt});
    }
    if (path === "/_desktop/preferences") return route.fulfill({ json: { theme: "dark" } });
    if (!path.startsWith("/api/")) return route.continue();
    const reply = (json: unknown) => route.fulfill({json});
    const list = (items: unknown[]) => reply({ items, total: items.length, offset: 0, limit: 100 });
    if (path === "/api/auth/me") return route.fulfill({
      headers: { "X-SCC-Desktop": "1", "X-SCC-Local-Center": "1" },
      json: { user: { id: "demo", login: "demo", ...(state.owner ? {} : {role: "operator"}) },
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
  expect(state.reads).toBe(0);
});

for (const width of [390, 1366]) {
  test("Локальная запись с отдельным согласием, отменой и возвратом · " + width, async ({page}) => {
    await page.setViewportSize({width, height: 844});
    const state = await desktop(page);
    state.loseReply = width === 390;
    await page.goto(location);
    const section = page.getByRole("region", {name: "Добавление на этом компьютере"});
    const add = section.getByRole("button", {name: "Добавить файл"});
    const publish = section.getByRole("button", {name: "Подтвердить запись"});
    await expect(section).toContainText("Проекты");
    await expect(section).toContainText("Ноутбук");
    state.selection = "cancel";
    await add.click();
    await expect(section).toContainText("Выбор отменён");
    state.selection = "conflict";
    await add.click();
    await expect(section).toContainText("Такое имя уже занято");
    state.selection = "normal";
    await add.click();
    await expect(publish).toBeDisabled();
    await expect(section).toContainText("15 МиБ");
    await expect(section).toContainText(".stignore");
    await section.getByRole("button", {name: "Отменить"}).click();
    await expect(section).toContainText("Добавление отменено");
    await add.click();
    await expect(publish).toBeDisabled();
    await section.getByRole("checkbox").check();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await publish.click();
    await expect(section).toContainText("Добавлено здесь · " + title);
    await page.reload();
    await expect(section).toContainText("Добавлено здесь · " + title);
    await expect(section.getByRole("button", {name: "Открыть проверку копий"})).toBeVisible();
    await expect(section).toContainText("Содержимое совпало на обоих устройствах");
    state.peer = "offline";
    await page.reload();
    await expect(section).toContainText("Ждём устройство · Ноутбук");
    await expect(section).not.toContainText("Содержимое совпало");
    state.peer = "online";
    state.progress = "unavailable";
    await page.reload();
    await expect(section).toContainText("Сверка недоступна");
    await expect(section.getByRole("button", {name: "Открыть проверку копий"})).toHaveCount(0);
    state.progress = "observed";
    state.changed = true;
    await page.reload();
    await expect(section).toContainText("После добавления файл изменился");
    await expect(section.getByRole("button", {name: "Открыть проверку копий"})).toHaveCount(0);
    expect(state.writes.filter(p => p.endsWith("/publish"))).toHaveLength(1);
    expect(state.outside).toEqual([]);
  });
}

test("Подмена участника при выборе не даёт разрешения на запись", async ({page}) => {
  const state = await desktop(page);
  state.selection = "wrong";
  await page.goto(location);
  const section = page.locator(".local-import");
  await section.getByRole("button", {name: "Добавить файл"}).click();
  await expect(section).toContainText("Добавление недоступно");
  await expect(section.getByRole("checkbox")).toHaveCount(0);
  expect(state.writes).toEqual(["/_desktop/import/pick"]);
});

test("После отмены доступ проверяется только у выбранного компьютера без повторной команды", async ({ page }) => {
  await page.setViewportSize({width: 390, height: 844});
  const state = await desktop(page);
  const target = "b9de661d-620c-44ac-9946-77284c11f261";
  const agent = "a22ad90e-6034-4a05-ac97-d1528332e155";
  const read: string[] = [];
  let response = "offline";
  await page.route("**/setup/share/status", route => {
    expect(route.request().method()).toBe("GET");
    return route.fulfill({ json: {
      phase: "cancelled", source_node_id: folder, target_node_id: target,
      operation: "aa320bb1-fea0-4bdb-bd1f-5cd443d52b55", agent_id: agent,
      peer: "Ноутбук", peer_id: "DEVICE1", syncthing_folder_id: "shared",
      path: "/demo", label: "Проекты", others: [], mode: "sendreceive",
      confirmation: null, target: "empty", source: "configured",
      steps: ["add_member"], peer_steps: ["create_folder"], outcomes: [], expires: 0,
    }});
  });
  await page.route("**/api/agents/" + agent, route => {
    read.push(route.request().method());
    expect(route.request().headers()["x-scc-setup"]).toBeUndefined();
    if (response === "offline") return route.abort();
    return route.fulfill({json: {
      agent_id: agent, node_id: response === "other" ? folder : target, status: "revoked",
    }});
  });
  await page.goto("/#/folders");
  await page.getByRole("button", {name: "Поделиться папкой"}).click();
  const dialog = page.locator("dialog.share-dialog");
  const check = dialog.getByRole("button", {name: "Проверить доступ"});
  await expect(dialog).toContainText("Запрос отменён");
  await expect(dialog).toContainText("Не удалось проверить доступ");
  const initial = read.length;
  response = "other";
  await check.click();
  await expect.poll(() => read.length).toBe(initial + 1);
  await expect(check).toBeVisible();
  await expect(dialog).not.toContainText("Доступ второго компьютера отозван");
  response = "revoked";
  await check.click();
  await expect(dialog).toContainText("Доступ второго компьютера отозван");
  await expect(check).toHaveCount(0);
  await expect(dialog.getByRole("button", {name: "Подтвердить обмен"})).toHaveCount(0);
  expect(read).toEqual(Array(initial + 2).fill("GET"));
  expect(state.writes).toEqual([]);
  expect(state.outside).toEqual([]);
});

for (const width of [390, 1366]) {
  test("Разовый запрос, обрыв ответа и возврат без повторной записи · " + width, async ({page}) => {
    await page.setViewportSize({width, height: 860});
    const state = await desktop(page);
    const operation = "bb876dd3-900e-457e-83a8-423000acd112";
    const file = { filename: "Отчёт за год.pdf", sha256: "d".repeat(64), size: 207 };
    const id = "b".repeat(32);
    let status: Record<string, unknown> | null = null;
    const actions: string[] = [];
    let cancelled = true;
    let conflict = true;
    let foreign = true;
    await page.route("**/_desktop/peer/*", route => {
      const request = route.request();
      const action = new URL(request.url()).pathname.split("/").pop()!;
      const body = request.postDataJSON();
      expect(request.method()).toBe("POST");
      expect(request.headers()["x-csrf-token"]).toBe("fixture");
      expect(request.headers()["x-scc-setup"]).toBe("desktop-v1");
      if (action === "status") {
        expect(body).toEqual({copy: folder});
        return route.fulfill({ json: status });
      }
      if (action === "list") {
        expect(body).toEqual({copy: folder});
        const peer_device = foreign ? "other" : "d1";
        foreign = false;
        return route.fulfill({json: {copy: folder, operation, directory: "Обмен",
          peer_device, local_device: "d0", read: false, write: false, verified: false,
          phase: "available", observed_at: now, scan_at: now, files: [file]}});
      }
      actions.push(action);
      if (action === "fetch" || action === "send") {
        if (action === "fetch") {
          expect(body).toEqual({operation, filename: file.filename, sha256: file.sha256});
          if (cancelled) {
            cancelled = false;
            return route.fulfill({json: null});
          }
          if (conflict) {
            conflict = false;
            return route.fulfill({status: 409, json: {detail: "file_exists"}});
          }
        } else expect(body).toEqual({operation});
        status = {copy: folder, operation, id, ...file, verified: false, device: "d1",
          directory: action === "send" ? "Обмен" : "Отдельные копии", phase: "prepared", direction: action};
        return route.fulfill({json: status});
      }
      expect(body).toEqual({id});
      if (action === "cancel") {
        status = null;
        return route.fulfill({json: null});
      }
      expect(action).toBe("confirm");
      status = {...status, phase: "waiting"};
      return route.abort();
    });
    await page.goto(location);
    const box = page.getByRole("region", {name: "Разовая передача"});
    const click = (name: string) => box.getByRole("button", {name, exact:true}).click();
    await click("Проверить источник");
    await expect(box).toContainText("Нет доступа к источнику");
    await expect(box.getByRole("combobox")).toHaveCount(0);
    await click("Проверить источник");
    await expect(box.getByRole("combobox")).toContainText(file.filename);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await click("Получить копию в другую папку");
    await expect(box).toContainText("Выбор отменён");
    await click("Получить копию в другую папку");
    await expect(box).toContainText("Такое имя уже занято");
    await click("Проверить источник");
    await click("Отправить файл на устройство");
    await expect(box).toContainText("Запись на «Ноутбук»");
    await click("Отменить передачу");
    await click("Проверить источник");
    await click("Получить копию в другую папку");
    await expect(box).toContainText("Отдельные копии");
    await click("Запросить согласие");
    await expect(box).toContainText("Ответ не подтверждён");
    await expect(box.getByRole("button", {name: "Запросить согласие"})).toHaveCount(0);
    await click("Проверить состояние запроса");
    await expect(box).toContainText("Ждём решения");
    await page.reload();
    await expect(box).toContainText("Ждём решения");
    status = Object.assign({}, status, {phase: "saved"});
    await expect(box).toContainText("Копия сохранена");
    await click("Готово");
    await expect(box.getByRole("button", {name:"Проверить источник"})).toBeVisible();
    expect(actions).toEqual(["fetch","fetch","send","cancel","fetch","confirm","cancel"]);
    expect(state.outside).toEqual([]);
  });
}
