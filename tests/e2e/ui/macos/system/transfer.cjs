// Check the click handler in Chromium. A stub replaces the native handler here.
const { readFileSync } = require("node:fs");
const { createRequire } = require("node:module");
const { resolve } = require("node:path");
const assert = require("node:assert/strict");
const root = resolve(__dirname, "../../../../..");
const { chromium } = createRequire(resolve(root, "frontend/package.json"))("@playwright/test");
const swift = readFileSync(resolve(root, "deploy/macos/window/TransferSave.swift"), "utf8");
const setup = readFileSync(resolve(root, "deploy/installer/setup.html"), "utf8");
const wizard = "http://127.0.0.1:30857/setup/";
const script = swift.split('let script = """')[1].split('"""')[0].replaceAll("\\(wizard)", wizard);
const button = setup.match(/<button id="download-center" hidden>[^<]+<\/button>/)[0];

async function run() {
  const browser = await chromium.launch({ channel: "chromium" });
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(5000);
    await page.route("**/*", route => route.fulfill({
      contentType: "text/html",
      body: button + '<button id="other">Другое</button>',
    }));
    await page.addInitScript({ content: script });
    async function open(path) {
      await page.goto(path);
      await page.evaluate(() => {
        const save = document.querySelector("#download-center");
        save.hidden = false;
        window.messages = [];
        window.webkit = { messageHandlers: { sccMove: { postMessage: value => {
          window.messages.push(value);
          return new Promise(resolve => { window.complete = resolve; });
        } } } };
        window.defaultCalls = 0;
        save.onclick = () => window.defaultCalls++;
      });
    }
    const state = () => page.evaluate(() => [window.messages, window.defaultCalls]);
    const save = page.locator("#download-center");
    await open(wizard);
    await page.click("#other");
    await save.evaluate(element => element.click());
    assert.deepEqual(await state(), [[], 0]);
    await save.click();
    await save.click();
    assert.deepEqual(await state(), [["save"], 0]);
    await page.evaluate(() => window.complete("cancelled"));
    await save.press("Enter");
    assert.deepEqual(await state(), [["save", "save"], 0]);
    await page.evaluate(() => window.complete("saved"));
    await page.evaluate(() => history.replaceState(null, "", "/"));
    await save.click();
    assert.deepEqual(await state(), [["save", "save"], 0]);
    for (const foreign of ["http://127.0.0.1:30858/setup/", wizard + "?changed", wizard + "#changed"]) {
      await open(foreign);
      await save.click();
      assert.deepEqual(await state(), [[], 1]);
    }
    console.log("PASS Chromium with stub: click, Enter, repeat, script, navigation and wrong origin");
  } finally {
    await browser.close();
  }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
