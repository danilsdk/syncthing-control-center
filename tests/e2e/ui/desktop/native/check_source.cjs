// Exercise the exact DOM probe from the Swift lab. No server, files or live transfer.
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { createRequire } = require("node:module");
const { resolve } = require("node:path");
const { chromium } = createRequire(resolve(__dirname, "../../../../../frontend/package.json"))("@playwright/test");
const swift = readFileSync(resolve(__dirname, "PeerLab.swift"), "utf8");
const script = swift.split('private let sourceProbe = """')[1].split('"""')[0].trim();

async function main() {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await page.setContent('<button>Проверить источник</button><section class="peer-files"></section>');
    await page.evaluate(() => {
      window.pressed = [];
      document.addEventListener("click", event => window.pressed.push(event.target.innerText));
    });
    const render = html => page.locator(".peer-files").evaluate((root, html) => { root.innerHTML = html; }, html);
    const run = mayRead => page.evaluate(script + (mayRead ? "(true)" : "(false)"));
    const presses = () => page.evaluate(() => window.pressed);
    const check = "Проверить источник";
    const send = "<button>Отправить файл на устройство</button>";
    for (const html of [
      "", "<button disabled>Проверить источник</button>",
      "<button hidden>Проверить источник</button>",
      "<button>Проверить состояние запроса</button>",
      "<button>Запросить согласие</button><button>Готово</button>",
      "<button>Разрешить одну запись</button><button>Передать эту версию</button>",
      send, send + "<button disabled>Обновить список</button>",
    ]) {
      await render(html);
      assert.equal(await run(true), "waiting");
    }
    assert.deepEqual(await presses(), []);
    await render("<button>Проверить источник</button>");
    assert.equal(await run(true), "checked");
    assert.equal(await run(false), "waiting");
    await render("<p>Нет свежего подтверждения связи.</p><button>Проверить источник</button>");
    assert.equal(await run(true), "checked");
    await render(send + "<button>Обновить список</button>");
    assert.equal(await run(false), "ready");
    assert.deepEqual(await presses(), [check, check]);
    console.log("Chromium fixture: two read-only checks, no send, authorization or retry of a write");
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
