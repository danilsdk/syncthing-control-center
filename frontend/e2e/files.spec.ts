import { expect, test } from "@playwright/test";
import { createHash } from "node:crypto";

test("Файлы из панели доступны после входа и перечитываются с сервера", async ({
  page,
}) => {
  let loggedIn = false;
  let stored:
    | {
        id: string;
        name: string;
        size: number;
        type: string;
        modified: string;
        filename: string;
      }
    | undefined;
  let bytes = Buffer.alloc(0);
  const offsets = new Set<number>();

  const session = {
    user: { id: "operator", login: "admin" },
    csrf_token: "unit-test",
    expires_at: new Date(Date.now() + 3_600_000).toISOString(),
  };
  await page.route("**/api/**", async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname;
    const json = (body: unknown, status = 200) =>
      route.fulfill({ json: body, status });
    if (path === "/api/auth/login") loggedIn = true;
    if (!loggedIn)
      return json({ error: { code: "authentication_required" } }, 401);
    if (path.startsWith("/api/auth/")) return json(session);
    if (path === "/api/nodes")
      return json({ total: 1, items: [{ id: "node", display_name: "VPS" }] });
    if (path.endsWith("/folders"))
      return json({
        total: 1,
        items: [
          {
            id: "demo",
            node_id: "node",
            label: "Тестовая папка",
            present: true,
            syncthing_folder_id: "scc-defense",
          },
        ],
      });
    if (path === "/api/demo-files") {
      if (req.method() === "GET")
        return json({ folder_id: "demo", items: stored ? [stored] : [] });
      expect(req.headers()["x-csrf-token"]).toBe(session.csrf_token);
      const part = req.postDataJSON();
      expect(part.offset).toBe(bytes.length);
      bytes = Buffer.concat([bytes, Buffer.from(part.data, "base64")]);
      if (bytes.length === part.size) {
        expect(createHash("sha256").update(bytes).digest("hex")).toBe(
          part.sha256,
        );
        stored = {
          id: part.id,
          name: part.name,
          size: part.size,
          type: "text/plain",
          modified: new Date().toISOString(),
          filename: "example-" + part.id + ".txt",
        };
      }
      return json({ saved: stored ?? null });
    }
    if (path.endsWith("/sync"))
      return json({
        paused: true,
        indexed: false,
        peers: [
          { name: "MacBook", state: "paused" },
          { name: "iPhone", state: "offline" },
        ],
      });
    if (path.startsWith("/api/demo-files/")) {
      const offset = Number(url.searchParams.get("offset"));
      offsets.add(offset);
      const slice = Buffer.from(bytes.subarray(offset, offset + 524288));

      return json({ data: slice.toString("base64") });
    }
    return json({ items: [], total: 0 });
  });
  await page.goto("/#/files");
  await page.getByLabel("Логин").fill("admin");
  await page.locator("input[name=password]").fill("fake");
  await page.getByRole("button", { name: "Войти" }).click();
  await expect(
    page.getByText("Здесь появятся загруженные файлы."),
  ).toBeVisible();
  const picker = page.locator('input[type="file"]');
  await picker.setInputFiles({
    name: "bad.svg",
    mimeType: "image/svg+xml",
    buffer: Buffer.from("<svg/>"),
  });
  await expect(page.getByRole("alert")).toContainText("Выберите фото");
  expect(bytes.length).toBe(0);
  const buffer = Buffer.alloc(530000, 65);
  await picker.setInputFiles({
    name: "пример.txt",
    mimeType: "text/plain",
    buffer,
  });
  await expect(
    page.getByText("Копия на сервере совпадает с оригиналом"),
  ).toBeVisible();
  expect([...offsets]).toEqual([0, 524288]);
  await expect(page.getByText("Нет связи")).toBeVisible();
  await expect(page.getByText("Копия подтверждена")).toHaveCount(0);
  for (const width of [320, 390, 540, 768, 900, 1030, 1280]) {
    await page.setViewportSize({ width, height: 800 });
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBeLessThanOrEqual(width);
  }

  await page.getByRole("heading", { name: "Файлы" }).waitFor();
  await page.reload();
  await expect(page.getByText("Файл прочитан с сервера")).toBeVisible();
  await expect(page.getByRole("link", { name: "Скачать" })).toHaveAttribute(
    "download",
    "пример.txt",
  );
});
