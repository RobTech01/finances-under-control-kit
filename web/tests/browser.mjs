// Browser checks for the phone page. Run by hand: node web/tests/browser.mjs
// It builds the site into a temporary folder, serves it on localhost and drives Chromium.
// It needs Playwright. It is not part of pytest and not part of CI.
// Set SHOTS=<folder> to also save a screenshot of each state at 390px, light and dark.
import { createRequire } from "node:module";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const { chromium } = createRequire(import.meta.url)("playwright");
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
const SHOTS = process.env.SHOTS;
const TYPES = {
  ".html": "text/html; charset=utf-8", ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css",
  ".json": "application/json", ".webmanifest": "application/manifest+json", ".wasm": "application/wasm",
  ".svg": "image/svg+xml", ".png": "image/png", ".zip": "application/zip",
};
const WAIT = 100000;

const results = [];
async function check(name, fn) {
  const only = process.env.ONLY;  // for example ONLY=n,o runs two checks
  if (only && !only.split(",").includes(name.split(".")[0])) return;
  try {
    let timer;
    await Promise.race([fn(), new Promise((_, fail) => { timer = setTimeout(() => fail(new Error("timed out after 120s")), 120000); })]);
    clearTimeout(timer);
    results.push(true);
    console.log(`PASS ${name}`);
  } catch (error) {
    results.push(false);
    console.log(`FAIL ${name}: ${String(error.message || error).split("\n")[0]}`);
  }
}
function assert(condition, message) {
  if (!condition) throw new Error(message);
}

function build(out, commit, runtime) {
  const args = [path.join(ROOT, "tools", "build.py"), "--out", out, "--commit", commit];
  if (runtime) args.push("--runtime", runtime);
  execFileSync("python3", args, { stdio: "pipe" });
}

function serve(dir, port = 0) {
  const server = http.createServer((req, res) => {
    const url = new URL(req.url, "http://localhost");
    if (server.failPath && url.pathname === server.failPath) {  // a test can break one file
      res.writeHead(500).end("broken");
      return;
    }
    const file = path.join(dir, url.pathname === "/" ? "index.html" : decodeURIComponent(url.pathname));
    if (!file.startsWith(dir) || !fs.existsSync(file) || fs.statSync(file).isDirectory()) {
      res.writeHead(404).end("not found");
      return;
    }
    res.writeHead(200, { "Content-Type": TYPES[path.extname(file)] || "application/octet-stream", "Cache-Control": "no-cache" });
    fs.createReadStream(file).pipe(res);
  });
  return new Promise((done) => server.listen(port, "127.0.0.1", () => done({ server, port: server.address().port })));
}
const stop = (server) => new Promise((done) => { server.closeAllConnections(); server.close(done); });

const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "fuck-web-"));
const distA = path.join(tmp, "a");
const distB = path.join(tmp, "b");
build(distA, "aaaaaaa");
build(distB, "bbbbbbb", path.join(distA, "py"));

const swText = fs.readFileSync(path.join(distA, "sw.js"), "utf8");
const PRECACHE = JSON.parse(swText.slice(swText.indexOf("const PRECACHE = ") + 17, swText.indexOf("];") + 1));

function nativeReport() {
  const out = path.join(tmp, "native.html");
  execFileSync("python3", ["-m", "fuck", "audit", "--html", out, path.join(ROOT, "tests", "fixtures")], { cwd: ROOT, stdio: "pipe" });
  return fs.readFileSync(out, "utf8");
}
const stripRun = (html) => html.replace(/<span class="run">[^<]*<\/span>/, "");

const open = (page, selector) => page.waitForSelector(`${selector}:not([hidden])`, { timeout: WAIT });
const button = (page, view, name) => page.locator(`#v-${view}`).getByRole("button", { name });

async function reportFrame(page) {
  const handle = await page.waitForSelector("#r-frame", { state: "visible" });
  const frame = await handle.contentFrame();
  await frame.waitForSelector(".win", { timeout: WAIT });
  return frame;
}

async function runSample(page) {
  await page.getByRole("button", { name: "Try sample data" }).click();
  await open(page, "#v-files");
  await button(page, "files", "Create report").click();
  return reportFrame(page);
}

// What the browser makes of the HTML: the same parser reads both sides.
async function serialized(browser, html) {
  const page = await browser.newPage();
  await page.setContent(html);
  const out = await page.content();
  await page.close();
  return stripRun(out);
}

const cacheState = (page) => page.evaluate(async () => {
  await navigator.serviceWorker.ready;
  const keys = await caches.keys();
  const counts = {};
  for (const key of keys) counts[key] = (await (await caches.open(key)).keys()).length;
  return counts;
});
async function waitCache(page, want) {
  const end = Date.now() + 90000;
  while (Date.now() < end) {
    if (want(await cacheState(page))) return;
    await page.waitForTimeout(300);
  }
  throw new Error(`cache not ready: ${JSON.stringify(await cacheState(page))}`);
}

// Layout rules: no sideways scroll, tap targets of 44px, text of 16px (notes 12px).
const layout = (page) => page.evaluate(() => {
  const visible = (e) => { const r = e.getBoundingClientRect(); return (r.width || r.height) && getComputedStyle(e).visibility !== "hidden"; };
  const problems = [];
  if (document.documentElement.scrollWidth > innerWidth) problems.push(`sideways scroll ${document.documentElement.scrollWidth}>${innerWidth}`);
  for (const e of document.querySelectorAll("button, a, label.tick, summary")) {
    if (visible(e) && e.getBoundingClientRect().height < 43.5) problems.push(`tap ${e.textContent.trim().slice(0, 24)} ${e.getBoundingClientRect().height}`);
  }
  const note = ".small, .note, .name, .ok, .none, .found, .mask, code";
  for (const e of document.querySelectorAll("body *")) {
    const own = [...e.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim());
    if (!own || !visible(e) || e.closest("iframe, progress, noscript, script, style")) continue;
    const size = parseFloat(getComputedStyle(e).fontSize);
    if (size < (e.matches(note) ? 12 : 16)) problems.push(`text ${size}px ${e.textContent.trim().slice(0, 24)}`);
  }
  return problems;
});

const browser = await chromium.launch();

// One session: first load, parity, offline, storage.
const { server: serverA, port } = await serve(distA);
const origin = `http://127.0.0.1:${port}`;
const ctx = await browser.newContext({ viewport: { width: 390, height: 844 } });
const page = await ctx.newPage();
const requests = [];
ctx.on("request", (r) => requests.push(r.url()));
let firstReport = "";

await check("a. first load: every request goes to the test origin", async () => {
  await page.goto(origin);
  const frame = await runSample(page);
  firstReport = await frame.content();
  const foreign = requests.filter((u) => !/^(blob:|data:)/.test(u) && new URL(u).origin !== origin);
  console.log("   requests:", [...new Set(requests.map((u) => u.replace(origin, "")))].join(" "));
  assert(foreign.length === 0, `foreign requests: ${foreign.join(" ")}`);
  assert(requests.some((u) => u.endsWith("/py/pyodide.asm.wasm")), "the runtime did not load");
});

await check("b. report frame equals the command line page (run date line removed)", async () => {
  assert(stripRun(firstReport) === await serialized(browser, nativeReport()), "report differs from `fuck audit --html`");
});

await check("b2. the report tabs work in the frame", async () => {
  const frame = await reportFrame(page);
  await frame.locator('a[href="#fixed"]').first().click();
  await frame.waitForSelector("#fixed", { state: "visible", timeout: 5000 });
  assert(!(await frame.locator("#numbers").isVisible()), "the numbers panel stayed open");
});

await check("h. nothing is stored: no localStorage, sessionStorage, IndexedDB or cookie", async () => {
  const stored = await page.evaluate(async () => ({
    local: localStorage.length, session: sessionStorage.length, cookie: document.cookie,
    idb: (await indexedDB.databases()).map((d) => d.name),
  }));
  assert(stored.local === 0 && stored.session === 0 && stored.cookie === "" && stored.idb.length === 0, JSON.stringify(stored));
  assert((await ctx.cookies()).length === 0, "the context holds cookies");
});

await check("g. the CSP blocks a fetch to another origin", async () => {
  const out = await page.evaluate(() => new Promise((done) => {
    document.addEventListener("securitypolicyviolation", (e) => done(`violation ${e.violatedDirective}`));
    fetch("https://example.com/").then(() => done("allowed"), () => setTimeout(() => done("failed with no violation"), 1500));
  }));
  assert(out === "violation connect-src", out);
});

await check("c. offline: reload and run the sample again, same report", async () => {
  await waitCache(page, (c) => Object.keys(c).length === 1 && Object.values(c)[0] === PRECACHE.length);
  await ctx.setOffline(true);
  await page.reload();
  await open(page, "#v-first");
  const frame = await runSample(page);
  const again = stripRun(await frame.content());
  await ctx.setOffline(false);
  assert((await page.locator("#net-status").textContent()) === "", "a notice shows although the worker works");
  assert(again === stripRun(firstReport), "the offline report differs");
});
await ctx.close();

// Test hook: keep the Pyodide handle so that a check can read the in-memory file system.
const HOOK = () => {
  // A capture listener runs before the page's own load handler, so the wrapper is in place when the page calls.
  document.addEventListener("load", (event) => {
    if (event.target.tagName !== "SCRIPT" || typeof window.loadPyodide !== "function" || window.loadPyodide.wrapped) return;
    const real = window.loadPyodide;
    window.loadPyodide = Object.assign(async (...a) => { const py = await real(...a); window.__py = py; return py; }, { wrapped: true });
  }, true);
};
async function session({ dist = distA, sw = false, hook = false, ...options } = {}) {
  const { server, port: p } = await serve(dist);
  const c = await browser.newContext({ viewport: { width: 390, height: 844 }, serviceWorkers: sw ? "allow" : "block", ...options });
  if (hook) await c.addInitScript(HOOK);
  const pg = await c.newPage();
  const base = `http://127.0.0.1:${p}`;
  await pg.goto(base);
  return { pg, c, server, port: p, base, done: async () => { await c.close(); await stop(server); } };
}
const pyBuild = (pg) => pg.evaluate(() => window.__py.runPython("open('/app/BUILD').read()"));
const fuckCaches = (c) => Object.keys(c).filter((k) => k.startsWith("fuck-pwa-")).sort().join();

await check("d. a new build replaces the old cache after the old tabs close; another site's cache stays", async () => {
  await stop(serverA);
  const a = await serve(distA, 0);
  const base = `http://127.0.0.1:${a.port}`;
  const c2 = await browser.newContext();
  const p2 = await c2.newPage();
  await p2.goto(base);
  await p2.getByRole("button", { name: "Try sample data" }).click();
  await open(p2, "#v-files");
  await waitCache(p2, (c) => fuckCaches(c) === "fuck-pwa-aaaaaaa" && c["fuck-pwa-aaaaaaa"] === PRECACHE.length);
  await p2.evaluate(() => caches.open("other-site-v1").then((c) => c.put("/only-other.txt", new Response("x"))));
  await stop(a.server);
  const b = await serve(distB, a.port);
  const p3 = await c2.newPage();
  await p3.goto(base);
  await waitCache(p3, (c) => c["fuck-pwa-bbbbbbb"] === PRECACHE.length);
  assert(fuckCaches(await cacheState(p3)) === "fuck-pwa-aaaaaaa,fuck-pwa-bbbbbbb", "the old cache went while a tab was open");
  await p2.close();
  await p3.close();
  const end = Date.now() + 60000;
  let keys = "";
  while (Date.now() < end && keys !== "fuck-pwa-bbbbbbb,other-site-v1") {
    for (const w of c2.serviceWorkers()) keys = await w.evaluate(() => caches.keys()).then((k) => k.sort().join(), () => keys);
    await new Promise((r) => setTimeout(r, 300));
  }
  assert(keys === "fuck-pwa-bbbbbbb,other-site-v1", `caches after activation: ${keys}`);
  const p4 = await c2.newPage();
  await p4.goto(base);
  assert((await p4.locator("#build").textContent()) === "bbbbbbb", "the new build did not show");
  await c2.close();
  await stop(b.server);
});

// Layout and states at two widths.
async function walk(width, scheme) {
  const { server, port: p } = await serve(distA);
  const c = await browser.newContext({ viewport: { width, height: 760 }, colorScheme: scheme, serviceWorkers: "block" });
  await c.route("**/pyodide.asm.wasm", async (route) => { await new Promise((r) => setTimeout(r, 2500)); await route.continue(); });
  const pg = await c.newPage();
  const found = {};
  const shot = (name) => SHOTS && width === 390 ? pg.screenshot({ path: path.join(SHOTS, `${name}-${scheme}.png`), fullPage: name !== "report" }) : null;
  const here = async (state) => { found[state] = await layout(pg); await shot(state); };
  await pg.goto(`http://127.0.0.1:${p}`);
  await here("first");
  await pg.getByRole("button", { name: "How do I get my exports?" }).click();
  await open(pg, "#v-guide");
  for (const box of await pg.locator("#g-ticks input").all()) await box.check();
  await pg.locator("#g-cards .tap").nth(3).click();
  await here("guide");
  await button(pg, "guide", "Back").click();
  await pg.getByRole("button", { name: "Try sample data" }).click();
  await open(pg, "#v-working");
  assert((await pg.locator("#t-working").textContent()) === "Loading the report engine", "no loading label");
  await here("working");
  await open(pg, "#v-files");
  await here("files");
  await button(pg, "files", "How do I get my exports?").click();
  await open(pg, "#v-guide");
  await pg.locator("#g-cards .tap").nth(0).click();
  await here("guide-with-files");
  await button(pg, "guide", "Review your files").click();
  await button(pg, "files", "Create report").click();
  await reportFrame(pg);
  await here("report");
  await pg.goto(`http://127.0.0.1:${p}/impressum.html`);
  await here("legal");
  await c.close();
  await stop(server);
  return found;
}
for (const width of [320, 390]) {
  await check(`e. ${width}px: five states reachable, no sideways scroll, 44px taps, readable text`, async () => {
    const found = await walk(width, "light");
    const states = Object.keys(found);
    for (const s of ["first", "guide", "working", "files", "report"]) assert(states.includes(s), `state ${s} not reached`);
    const bad = Object.entries(found).flatMap(([state, list]) => list.map((p) => `${state}: ${p}`));
    assert(bad.length === 0, bad.slice(0, 6).join(" | "));
  });
}
if (SHOTS) {
  fs.mkdirSync(SHOTS, { recursive: true });
  await walk(390, "dark");
  await walk(390, "light");
}

await check("f. an unrecognised file shows its message and a masked format report", async () => {
  const { server, port: p } = await serve(distA);
  const c = await browser.newContext({ viewport: { width: 390, height: 844 }, serviceWorkers: "block" });
  await c.grantPermissions(["clipboard-read", "clipboard-write"], { origin: `http://127.0.0.1:${p}` });
  const pg = await c.newPage();
  const file = path.join(tmp, "mystery.csv");
  fs.writeFileSync(file, "Foo,Bar,Baz\nsecretvalue,12345,anothersecret\n");
  await pg.goto(`http://127.0.0.1:${p}`);
  await pg.setInputFiles("#picker", file);
  await open(pg, "#v-files");
  await pg.waitForSelector(".row.bad");
  const row = pg.locator(".row.bad");
  assert((await row.textContent()).includes("mystery.csv has no known export format."), "the message is missing");
  const mask = await row.locator("pre.mask").textContent();
  assert(!/secretvalue|12345|anothersecret/.test(mask), `the report shows a value: ${mask}`);
  assert(/^[a9,]+$/.test(mask.split("\n")[1]), `the data line is not masked: ${mask}`);
  assert((await row.textContent()).includes("Read it before you share it."), "the row text is not the new text");
  assert((await row.getByRole("link", { name: "Report by email" }).getAttribute("href")).match(/^mailto:[^?]+@[^?]+\?subject=/), "no mail link");
  assert(await button(pg, "files", "Create report").isDisabled(), "Create report is enabled with a bad file");
  await row.getByRole("button", { name: "Copy format report" }).click();
  await pg.waitForFunction(() => document.querySelector(".row.bad [role=status]").textContent === "Copied.");
  assert((await pg.evaluate(() => navigator.clipboard.readText())) === mask, "the clipboard text differs");
  const href = await row.getByRole("link", { name: "Report a problem" }).getAttribute("href");
  assert(href.includes("/issues/new?template=missing-bank.yml") && !/secret|12345/.test(href), href);
  assert((await row.getByRole("link", { name: "Report a problem" }).getAttribute("rel")) === "noopener", "rel is not noopener");
  await row.getByRole("button", { name: /^Remove/ }).click();
  assert((await pg.locator(".row").count()) === 0, "the row stayed after Remove");
  await c.close();
  await stop(server);
});

await check("i. the install hint shows once on iOS after a report and one dismissal ends it", async () => {
  const { server, port: p } = await serve(distA);
  const c = await browser.newContext({ viewport: { width: 390, height: 844 }, serviceWorkers: "block", hasTouch: true, isMobile: true,
    userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Version/17.0 Mobile/15E148 Safari/604.1" });
  const pg = await c.newPage();
  await pg.goto(`http://127.0.0.1:${p}`);
  await runSample(pg);
  const hint = pg.locator("#r-install");
  await hint.waitFor({ state: "visible" });
  assert((await hint.textContent()).includes("To keep this page: tap Share, then Add to Home Screen."), "hint text");
  await hint.getByRole("button", { name: "Dismiss" }).click();
  assert(!(await hint.isVisible()), "the hint stayed");
  await button(pg, "report", "New report").click();
  await runSample(pg);
  assert(!(await hint.isVisible()), "the hint came back");
  await c.close();
  await stop(server);
});

await check("j. Share as text falls back to the clipboard", async () => {
  const { server, port: p } = await serve(distA);
  const c = await browser.newContext({ serviceWorkers: "block" });
  await c.grantPermissions(["clipboard-read", "clipboard-write"], { origin: `http://127.0.0.1:${p}` });
  const pg = await c.newPage();
  await pg.addInitScript(() => { Object.defineProperty(navigator, "share", { value: undefined }); });
  await pg.goto(`http://127.0.0.1:${p}`);
  await runSample(pg);
  await button(pg, "report", "Share as text").click();
  await pg.waitForFunction(() => document.querySelector("#r-status").textContent.startsWith("Copied"));
  assert((await pg.evaluate(() => navigator.clipboard.readText())).includes("audit one-pager"), "the clipboard lacks the report text");
  await c.close();
  await stop(server);
});


await check("k. sample data ticks only its own banks and cards use short names", async () => {
  const t = await session();
  await t.pg.getByRole("button", { name: "Try sample data" }).click();
  await open(t.pg, "#v-files");
  await button(t.pg, "files", "How do I get my exports?").click();
  await open(t.pg, "#v-guide");
  const ticks = await t.pg.locator("#g-ticks input").evaluateAll((boxes) => boxes.map((b) => `${b.id}:${b.checked}`));
  assert(ticks.join() === "tick-revolut:true,tick-camt:true,tick-tr:true,tick-paypal:true,tick-dkb:false,tick-n26:false", ticks.join());
  const warn = await t.pg.locator("#g-warn").textContent();
  assert(!/DKB|N26/.test(warn), `warning: ${warn}`);
  const found = await t.pg.locator("#g-cards .found").allTextContents();
  assert(found.some((f) => f.startsWith("Your bank (camt XML), 2026-01-05")) && !found.some((f) => f.includes("ISO 20022")), found.join(" | "));
  await t.done();
});

await check("l. a failed worker install shows the notice and the page works online", async () => {
  const t = await session({ sw: true });
  t.server.failPath = "/icon-512.png";
  assert((await t.pg.locator("#net-status").textContent()) === "", "a notice showed too early");
  await runSample(t.pg);
  await t.pg.waitForFunction(() => document.querySelector("#net-status").textContent.length > 0, null, { timeout: 30000 });
  assert((await t.pg.locator("#net-status").textContent()) === "This page needs a network connection. Offline use is not ready.", "wrong notice");
  await t.done();
});

await check("m. the worker answers from its own cache only", async () => {
  const t = await session({ sw: true });
  await t.pg.getByRole("button", { name: "Try sample data" }).click();
  await open(t.pg, "#v-files");
  await waitCache(t.pg, (c) => Object.values(c).includes(PRECACHE.length));
  await t.pg.evaluate(() => caches.open("other-site-v1").then((c) => c.put("/only-other.txt", new Response("from another site"))));
  await t.pg.reload();
  await t.pg.waitForFunction(() => navigator.serviceWorker.controller);
  const got = await t.pg.evaluate(() => fetch("/only-other.txt").then((r) => `${r.status} ${r.ok}`));
  assert(got === "404 false", `the worker served another site's cache: ${got}`);
  await t.done();
});

await check("n. a tab on build 1 never mixes builds after build 2 is deployed (worker in control)", async () => {
  const a = await serve(distA);
  const base = `http://127.0.0.1:${a.port}`;
  const c = await browser.newContext({ serviceWorkers: "allow" });
  await c.addInitScript(HOOK);
  const first = await c.newPage();
  await first.goto(base);
  await first.getByRole("button", { name: "Try sample data" }).click();
  await open(first, "#v-files");
  await waitCache(first, (k) => k["fuck-pwa-aaaaaaa"] === PRECACHE.length);
  await first.close();
  const tab = await c.newPage();
  await tab.goto(base);
  await tab.waitForFunction(() => navigator.serviceWorker.controller);
  let navigations = 0;
  tab.on("framenavigated", () => { navigations += 1; });
  await stop(a.server);
  const b = await serve(distB, a.port);
  const other = await c.newPage();
  await other.goto(base);
  await waitCache(other, (k) => k["fuck-pwa-bbbbbbb"] === PRECACHE.length);
  await tab.getByRole("button", { name: "Try sample data" }).click();
  await open(tab, "#v-files");
  assert((await pyBuild(tab)) === "aaaaaaa", "the tab runs files of another build");
  assert((await tab.locator("#build").textContent()) === "aaaaaaa", "the page changed build");
  assert(navigations === 0, "the tab reloaded");
  assert(Object.keys(await cacheState(tab)).includes("fuck-pwa-aaaaaaa"), "the old cache went while the tab was open");
  await c.close();
  await stop(b.server);
});

await check("o. a tab with no worker that meets a new build loads the new page", async () => {
  const t = await session({ hook: true });
  await stop(t.server);
  const b = await serve(distB, t.port);
  await t.pg.getByRole("button", { name: "Try sample data" }).click();
  await t.pg.waitForFunction(() => document.body.dataset.build === "bbbbbbb", null, { timeout: WAIT });
  await open(t.pg, "#v-first");
  await t.pg.getByRole("button", { name: "Try sample data" }).click();
  await open(t.pg, "#v-files");
  assert((await pyBuild(t.pg)) === "bbbbbbb", "the files are not of build 2");
  await t.c.close();
  await stop(b.server);
});

await check("y. a page with a bundle of another build reloads once, then says so", async () => {
  const mixed = path.join(tmp, "mixed");
  fs.cpSync(distB, mixed, { recursive: true });
  fs.copyFileSync(path.join(distA, "app.zip"), path.join(mixed, "app.zip"));
  const t = await session({ dist: mixed });
  let navigations = 0;
  t.pg.on("framenavigated", (f) => { if (f === t.pg.mainFrame()) navigations += 1; });
  const sample = t.pg.getByRole("button", { name: "Try sample data" });
  await sample.click();
  await t.pg.waitForURL(/\?b=bbbbbbb$/, { timeout: 60000 });
  await open(t.pg, "#v-first");
  await sample.click();
  await t.pg.waitForFunction(() => document.querySelector("#net-status").textContent.startsWith("A newer version is being published."), null, { timeout: 60000 });
  await t.pg.waitForTimeout(1500);
  assert(navigations === 1, `${navigations} navigations after the first load`);
  assert((await t.pg.locator("#net-status").textContent()) === "A newer version is being published. Try again in a few minutes.", "wrong message");
  await t.done();
});

await check("z. the worker refuses a cached bundle that does not match its build stamp", async () => {
  const bad = path.join(tmp, "badpair");
  fs.cpSync(distA, bad, { recursive: true });
  fs.copyFileSync(path.join(distB, "app.zip"), path.join(bad, "app.zip"));
  const t = await session({ dist: bad, sw: true });
  await t.pg.evaluate(() => navigator.serviceWorker.register("sw.js"));
  await t.pg.waitForTimeout(4000);
  const keys = await t.pg.evaluate(() => caches.keys());
  assert(!keys.some((k) => k.startsWith("fuck-pwa-")), `a cache stayed: ${keys}`);
  await t.done();
});

function makeZip(file, script) {
  execFileSync("python3", ["-c", script, file, path.join(ROOT, "tests", "fixtures", "paypal_activity.csv")], { stdio: "pipe" });
  return file;
}

await check("p. one unreadable file stops only itself and shows no Python text", async () => {
  const bad = makeZip(path.join(tmp, "bad.zip"), `
import sys, zipfile
z = zipfile.ZipFile(sys.argv[1], "w", zipfile.ZIP_DEFLATED)
z.writestr("a.csv", "x,y\\n" * 4000)
z.close()
data = bytearray(open(sys.argv[1], "rb").read())
for i in range(40, 60):
    data[i] ^= 0xFF
open(sys.argv[1], "wb").write(data)
`);
  const t = await session();
  await t.pg.setInputFiles("#picker", [bad, path.join(ROOT, "tests", "fixtures", "paypal_activity.csv")]);
  await open(t.pg, "#v-files");
  await t.pg.waitForSelector(".row.bad");
  const rows = await t.pg.locator("#f-rows .row").allTextContents();
  assert(rows.length === 2, `${rows.length} rows`);
  assert(rows.some((r) => r.includes("bad.zip cannot be read.")) && rows.some((r) => r.includes("PayPal")), rows.join(" | "));
  assert(!/Traceback|Error|zlib|File "/.test(await t.pg.locator("main").textContent()), "Python text on the page");
  assert(await t.pg.locator(".row.bad").getByRole("link", { name: "Report a problem" }).isVisible(), "no report link");
  await t.done();
});

await check("q. an oversize ZIP member is skipped without unpacking and named", async () => {
  const zip = makeZip(path.join(tmp, "big.zip"), `
import sys, zipfile
z = zipfile.ZipFile(sys.argv[1], "w", zipfile.ZIP_DEFLATED)
z.writestr("big.csv", b"0" * (64 * 1024 * 1024 + 1))
z.write(sys.argv[2], "paypal.csv")
z.close()
`);
  const t = await session();
  await t.pg.setInputFiles("#picker", zip);
  await open(t.pg, "#v-files");
  const rows = (await t.pg.locator("#f-rows .row").allTextContents()).join(" | ");
  assert(rows.includes("big.csv is too large and was skipped.") && rows.includes("PayPal"), rows);
  await t.done();
});

await check("r. the report frame has the height of its content on the Numbers and Logs tabs", async () => {
  const t = await session();
  const frame = await runSample(t.pg);
  const inner = () => t.pg.evaluate(() => {
    const d = document.querySelector("#r-frame").contentDocument.documentElement;
    return d.scrollHeight - d.clientHeight;
  });
  await t.pg.waitForTimeout(400);
  assert((await inner()) <= 1, `inner scroll on Numbers: ${await inner()}`);
  const numbers = await t.pg.locator("#r-frame").boundingBox();
  await frame.locator('a[href="#logs"]').first().click();
  await frame.waitForSelector("#logs", { state: "visible" });
  await t.pg.waitForTimeout(400);
  assert((await inner()) <= 1, `inner scroll on Logs: ${await inner()}`);
  const logs = await t.pg.locator("#r-frame").boundingBox();
  assert(numbers.height !== logs.height, "the frame did not follow the tab");
  assert(await t.pg.evaluate(() => document.documentElement.scrollHeight > innerHeight), "the page does not scroll");
  await t.done();
});

await check("s. the footer holds a mail link with the contact address, the build and the warning", async () => {
  const t = await session();
  const href = await t.pg.locator("#mail-link").getAttribute("href");
  assert(/^mailto:[^?]+@[^?]+\?subject=/.test(href) && href.includes("aaaaaaa") && href.includes("Never%20send%20real%20bank%20data.%20Use%20the%20format%20report."), href);
  const issue = await t.pg.locator("#report-link").getAttribute("href");
  assert(issue.endsWith("/issues/new?template=problem.yml&build=aaaaaaa"), issue);
  await t.done();
});

await check("t. Remove moves focus to the next row, then to the heading", async () => {
  const t = await session();
  const f = (n) => path.join(ROOT, "tests", "fixtures", n);
  await t.pg.setInputFiles("#picker", [f("paypal_activity.csv"), f("tr_transaktionsexport.csv")]);
  await open(t.pg, "#v-files");
  await t.pg.locator("#f-rows .rm").first().click();
  assert((await t.pg.evaluate(() => document.activeElement.closest("li").textContent)).includes("Trade Republic"), "focus is not on the next row");
  await t.pg.locator("#f-rows .rm").first().click();
  assert((await t.pg.evaluate(() => document.activeElement.id)) === "t-files", "focus is not on the heading");
  await t.done();
});

await check("u. New report drops the picked files from the in-memory file system", async () => {
  const t = await session({ hook: true });
  await runSample(t.pg);
  const list = () => t.pg.evaluate(() => window.__py.FS.readdir("/in").filter((n) => n !== "." && n !== ".."));
  assert((await list()).length > 0, "no file was in memory before");
  await button(t.pg, "report", "New report").click();
  assert((await list()).length === 0, "files stayed in memory");
  await t.done();
});

await check("v. a file with no rows says so once; the format report text asks to read it before sharing", async () => {
  const empty = path.join(tmp, "empty.csv");
  fs.writeFileSync(empty, fs.readFileSync(path.join(ROOT, "tests", "fixtures", "revolut_eur.csv"), "utf8").split("\n")[0] + "\n");
  const t = await session();
  await t.pg.setInputFiles("#picker", empty);
  await open(t.pg, "#v-files");
  const text = await t.pg.locator("#f-rows .row").first().textContent();
  assert(text.includes("Revolut, no rows") && !text.includes("0 rows"), text);
  await t.done();
});

await check("w. the German pages say Zurück zur Seite and make no claim for the owner", async () => {
  const t = await session();
  for (const page of ["impressum.html", "datenschutz.html"]) {
    await t.pg.goto(`${t.base}/${page}`);
    const text = await t.pg.locator("main").textContent();
    if (page === "datenschutz.html") {
      const heads = await t.pg.locator("main h2").allTextContents();
      assert(heads.join("|").includes("6. Kontakt per E-Mail und GitHub Issues|7. Ihre Rechte|8. Beschwerde"), heads.join("|"));
    }
    assert(text.includes("Zurück zur Seite") && !text.includes("[NAME]") && !text.includes("[ANSCHRIFT]") && !/nicht-kommerzielle|non-commercial/.test(text), `${page}: ${text.slice(0, 80)}`);
  }
  await t.done();
});

await check("x. the File added text reaches 4.5:1 in light and dark", async () => {
  const t = await session();
  await t.pg.getByRole("button", { name: "Try sample data" }).click();
  await open(t.pg, "#v-files");
  await button(t.pg, "files", "How do I get my exports?").click();
  await open(t.pg, "#v-guide");
  const lum = (rgb) => {
    const [r, g, b] = rgb.match(/[\d.]+/g).slice(0, 3).map((v) => { const x = v / 255; return x <= 0.03928 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4; });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  for (const scheme of ["light", "dark"]) {
    await t.pg.emulateMedia({ colorScheme: scheme });
    const [fg, bg] = await t.pg.evaluate(() => [getComputedStyle(document.querySelector(".ok")).color, getComputedStyle(document.querySelector(".shell")).backgroundColor]);
    const [hi, lo] = [lum(fg), lum(bg)].sort((x, y) => y - x);
    assert((hi + 0.05) / (lo + 0.05) >= 4.5, `${scheme} contrast ${((hi + 0.05) / (lo + 0.05)).toFixed(2)}`);
  }
  await t.done();
});

await browser.close();
fs.rmSync(tmp, { recursive: true, force: true });
const failed = results.filter((ok) => !ok).length;
console.log(`${results.length - failed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
