const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");
const base = process.env.COURSE_API_URL || "http://127.0.0.1:8766";
const output = process.env.BROWSER_EVIDENCE || path.resolve(__dirname, "../work/release-browser");
fs.mkdirSync(output, { recursive: true });

(async () => {
  const browser = await chromium.launch({
    channel: process.env.BROWSER_CHANNEL || (process.platform === "win32" ? "msedge" : undefined),
    headless: true,
  });
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  try {
    await page.goto(base);
    const generation = (await (await page.request.get(`${base}/api/backups/status`)).json()).generation;
    const headers = { "X-Library-Generation": generation };
    const demoResponse = await page.request.post(`${base}/api/demo`, { headers });
    assert.equal(demoResponse.status(), 201);
    const demo = await demoResponse.json();
    await assert.doesNotReject(async () => {
      const deadline = Date.now() + 120000;
      while (Date.now() < deadline) {
        const documents = await (await page.request.get(`${base}/api/courses/${demo.id}/documents`)).json();
        if (documents.items.some(d => d.status === "READY" && d.text_status === "COMPLETE")) return;
        await new Promise(resolve => setTimeout(resolve, 200));
      }
      throw new Error("Demo PDF extraction did not complete.");
    });
    const courses = await (await page.request.get(`${base}/api/courses`)).json();
    let other = courses.items.find(c => c.name === "浏览器隔离验收");
    if (!other) {
      const created = await page.request.post(`${base}/api/courses`, {
        headers, data: { name: "浏览器隔离验收" },
      });
      assert.equal(created.status(), 201);
      other = await created.json();
    }
    await page.reload();
    await page.locator(".course-item").filter({ hasText: "操作系统 · 示例" }).click();
    await page.locator("#tab-retrieval").click();
    await page.locator("#retrieval-question").fill("进程是什么？");
    const counts = {};
    for (const mode of ["vector", "bm25", "rrf", "hybrid"]) {
      await page.locator("#retrieval-mode").selectOption(mode);
      const responsePromise = page.waitForResponse(response =>
        response.url().includes(`/api/rag/courses/${demo.id}/search`) &&
        response.request().method() === "POST", { timeout: 180000 });
      await page.locator("#retrieval-submit").click();
      const response = await responsePromise;
      assert.equal(response.status(), 200, await response.text());
      await page.waitForFunction(() => !document.querySelector("#retrieval-submit").disabled);
      await page.locator(".retrieval-hit").first().waitFor({ timeout: 180000 });
      counts[mode] = await page.locator(".retrieval-hit").count();
      assert.ok(counts[mode] > 0);
      await page.locator(".retrieval-details summary").first().click();
      assert.match(await page.locator(".retrieval-details").first().innerText(), /向量排名/);
    }
    for (const width of [1440, 768, 390]) {
      await page.setViewportSize({ width, height: width === 390 ? 844 : 1000 });
      await page.evaluate(() => window.scrollTo({ top: 0, behavior: "instant" }));
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      for (const button of await page.locator("#retrieval-view button").all()) {
        assert.ok(await button.evaluate(node => node.scrollWidth <= node.clientWidth + 1));
      }
      await page.screenshot({ path: path.join(output, `retrieval-${width}.png`), fullPage: true });
      if (width === 1440) {
        await page.screenshot({ path: path.join(output, "retrieval-desktop-viewport.png") });
      }
    }
    await page.locator("[data-retrieval-source]").first().click();
    await page.locator("#page-image").waitFor({ state: "visible", timeout: 60000 });
    await page.locator("#page-image").evaluate(image => image.decode());
    assert.equal(await page.locator("#page-number").inputValue(), "2");
    await page.screenshot({ path: path.join(output, "citation-mobile.png"), fullPage: true });
    await page.locator("#preview-panel").screenshot({ path: path.join(output, "citation-panel.png") });

    await page.locator(".course-item").filter({ hasText: other.name }).click();
    await page.locator("#tab-retrieval").click();
    assert.equal(await page.locator(".retrieval-hit").count(), 0);
    assert.equal(await page.locator("#retrieval-question").inputValue(), "");
    assert.deepEqual(errors, []);
    fs.writeFileSync(path.join(output, "report.json"), JSON.stringify({
      status: "PASS", modes: counts, widths: [1440, 768, 390],
      citationPhysicalPage: 2, courseSwitchClearsEvidence: true, errors,
    }, null, 2));
  } catch (error) {
    await page.screenshot({ path: path.join(output, "failure.png"), fullPage: true });
    throw error;
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
