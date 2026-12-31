const assert = require("node:assert/strict");
const { resolve } = require("node:path");
const { pathToFileURL } = require("node:url");
const { chromium } = require("node:module").createRequire(resolve(__dirname, "../../../../frontend/package.json"))("@playwright/test");
(async () => {
  const b = await chromium.launch({channel: "chromium"});
  try {
    const input = resolve(process.argv[2]);
    const url = pathToFileURL(input).href;
    const ctx = await b.newContext({offline: true});
    const p = await ctx.newPage(), requests = [], errors = [];
    p.on("request", r => { if (!r.url().startsWith("file:")) requests.push(r.url()) });
    p.on("pageerror", e => errors.push(e.name));
    await p.goto(url);
    const data = JSON.parse(await p.locator("#evidence").textContent());
    const evidence = JSON.parse(require("node:fs").readFileSync(resolve(__dirname, "evidence.json"), "utf8"));
    assert.deepEqual(data.runs, evidence.runs.reverse());
    for (const width of [1250,390]) {
      await p.setViewportSize({width,height:width===390?850:940});
      await p.reload();

      let total = 0;
      for (const platform of ["windows-x64","macos-arm64"]) {
        await p.selectOption("#platform",platform);
        const kits = data.runs.filter(r => r.target === platform);
        assert.equal(await p.locator("#run option").count(),kits.length);
        assert.ok(kits.length > 0);
        for (const r of kits) {
          await p.selectOption("#run", r.id);
          assert.equal(await p.locator("#source").getAttribute("href"), r.source);
          assert.ok((await p.locator("#facts").textContent()).includes(r.sha256));
          for (const role of ["center","device"]) {
            await p.selectOption("#role", role);
            await p.selectOption("#status","all");
            const got = await p.locator("#cases tr").evaluateAll(trs => trs.map(tr => [
              tr.firstChild.textContent,tr.querySelector("span").className]));
            assert.deepEqual(got, data.cases[role].map(([key,title]) => [title,r.results[role][key] || "untested"]));
            total += got.length;
            assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth),width);
            await p.selectOption("#status","known");
            assert.equal(await p.locator("#cases tr").count(),got.filter(row=>row[1]!=="untested").length);
          }
        }
      }
      assert.equal(total, data.runs.length * 48);
      console.log("PASS offline report",width,total);
      await p.locator("summary").click();
      assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth),width);
      for (const status of ["fail","pass","partial","untested"]) {
        await p.selectOption("#status",status);
        assert.equal(await p.locator("#cases tr").count(),await p.locator("#cases span."+status).count());
      }
    }
    assert.deepEqual(errors,[]);
    assert.deepEqual(requests,[]);
    console.log("PASS filters, details, no remote requests");
  } finally { await b.close(); }
})().catch(err=>{console.error(err.message.slice(0,200));process.exitCode=1;});
