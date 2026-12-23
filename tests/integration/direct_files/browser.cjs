const { createRequire } = require("node:module");
const { readFileSync } = require("node:fs");
const { resolve } = require("node:path");

const { chromium } = createRequire(resolve("frontend/package.json"))("playwright");
const input = JSON.parse(readFileSync(0, "utf8"));

(async () => {
  const browser = await chromium.launch({
    args: [`--ignore-certificate-errors-spki-list=${input.testCertificate}`],
  });
  try {
    const context = await browser.newContext();
    await context.grantPermissions(["local-network-access"], { origin: input.panel });
    const page = await context.newPage();
    page.on("requestfailed", (request) => console.error(request.failure()?.errorText));
    page.on("console", (message) => {
      if (message.type() === "error") console.error(message.text());
    });
    await page.route(input.panel + "/", (route) =>
      route.fulfill({ contentType: "text/html", body: "<title>A19 isolated browser</title>" }),
    );
    await page.goto(input.panel);
    const result = await page.evaluate(async ({ ticket, payload }) => {
      const url = ticket.browser_origin + "/scc-file/v1";
      const options = { credentials: "omit", redirect: "error", cache: "no-store" };
      const probe = await fetch(url, { ...options, method: "HEAD" });
      if (!probe.ok || probe.headers.get("X-SCC-Device") !== ticket.device_id) {
        throw new Error("The browser could not reach the approved device");
      }

      const response = await fetch(url, {
        ...options,
        method: ticket.method,
        headers: { Authorization: "Bearer " + ticket.ticket },
        body: ticket.method === "PUT" ? new TextEncoder().encode(payload) : undefined,
      });
      return { status: response.status, text: await response.text() };
    }, input);
    console.log(JSON.stringify(result));
  } finally {
    await browser.close();
  }
})().catch((error) => {
  console.error(error.message);
  process.exitCode = 1;
});
