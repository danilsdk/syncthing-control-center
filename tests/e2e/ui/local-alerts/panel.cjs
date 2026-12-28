const { createRequire } = require("node:module");
const { chromium, expect } = createRequire(
  require("node:path").resolve("frontend/package.json"),
)("@playwright/test");
const data = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
(async () => {
  const browser = await chromium.launch({ channel: "chromium" });
  try {
    const p = await browser.newPage({ viewport: { width: 390, height: 850 } });
    const origin = data.origin;
    if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("loopback");
    await p.route("**/*", (r) =>
      new URL(r.request().url()).origin === origin ? r.continue() : r.abort(),
    );
    const auth = await p.request.post(origin + "/api/auth/login", {
      data: data.user,
      headers: { Origin: origin },
    });
    expect(auth.ok()).toBe(true);
    if (data.phase === "subscribe") {
      await p.goto(origin + "/#/folders/" + data.folder);
      await p
        .getByText("Уведомления о доставке", { exact: true })
        .click({ timeout: 15000 });
      const form = p.locator("form.alert-settings");
      const local = form.getByLabel(/Показывать на этом компьютере/);
      await expect(local).not.toBeChecked();
      await form.getByLabel("Подписаться на уведомления").check();
      await local.check();
      await form.getByLabel("Порог задержки, секунды").fill("60");
      await form
        .getByRole("button", { name: "Сохранить", exact: true })
        .click();
      await expect(form.getByText("Настройки сохранены.")).toBeVisible();
      console.log("A36 desktop opt-in saved in Chromium, threshold 60 seconds");
      return;
    }
    await p.goto(origin + "/#/files/" + data.folder + "?version=" + data.id);
    const outcome = p.locator(".deadline-outcome");
    const log = p.locator(".deadline-log");
    const report = p.locator(".deadline-summary");
    await expect(outcome).toContainText("Первоначальный срок пропущен", {
      timeout: 15000,
    });
    const readiness = p.locator(".file-copy .copy-readiness");
    await expect(readiness).toContainText("Сверено копий · 2", {
      timeout: 95000,
    });
    console.log("Two fresh byte proofs and scans are now visible", data.phase);
    if (data.phase === "edit") {
      await p
        .getByRole("button", { name: "Настроить контроль", exact: true })
        .click();
      await p.getByRole("button", { name: "Через сутки" }).click();
      await p
        .getByRole("button", { name: "Сохранить контроль", exact: true })
        .click();
    }
    await expect(log.locator("summary")).toContainText("История условий · 2", {
      timeout: 20000,
    });
    await log.locator("summary").click();
    await expect(log).toContainText("Правило папки");
    await expect(log).toContainText("Вручную");
    await expect(outcome).toContainText("Первоначальный срок пропущен");
    await expect(report).toContainText("Пропущено · 1");
  } finally {
    await browser.close();
  }
})().catch((err) => {
  console.error(err.name, err.message.slice(0, 950));
  process.exitCode = 1;
});
